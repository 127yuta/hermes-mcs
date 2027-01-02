"""A short local-model window must not repeatedly spend the first page of an assessment."""
from contextlib import closing
import json
import sqlite3
import time

import pytest

import semantic_drain
import semantic_jev as jev
import semantic_policy
import semantic_runtime as runtime
import semantic_store
from semantic_testkit import BODY, _FakeJev, _cfg, _ledger, _seeded
from test_local_jev import _automatic_generation, _local_judge_llm, _reseed_post


def _run_one(ledger, cfg, answer, external=None, *, errors=None):
    with ledger.db:
        ledger.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
    return semantic_drain.run_due(ledger, cfg, {"errors": [] if errors is None else errors}, time.monotonic() + 300,
                                  jev_client=external, llm_fn=answer, max_jobs=1, lane="backlog")


@pytest.mark.parametrize("case", ["unavailable", "recovered", "second_stop", "reserved", "damaged",
                                  "invalidated", "wrong_model", "new_policy", "other_source",
                                  "reservation_race", "bad_answer", "rollback"])
def test_reply_count_preserves_a_partial_local_page(tmp_path, monkeypatch, case):
    body = BODY
    cfg = _cfg("assist", budget=0, max_questions_per_request=2, summary_mode="off")
    questions = semantic_store.primary_questions(semantic_policy.runtime_config(cfg)[0])
    asked = []
    external = _FakeJev()

    def answer(prompt, **kwargs):
        if "Answer every question independently" in prompt:
            batch = json.loads(prompt.rsplit("\nquestions:\n", 1)[1])
            if set(batch) <= questions.keys():
                asked.extend(batch)
        return _local_judge_llm(prompt, **kwargs)

    def one_page(cutoff, attempt_s=0):
        if asked:
            raise runtime.RuntimeBudgetShort("jev_next_call")

    with closing(_ledger(tmp_path)) as ledger, monkeypatch.context() as patch:
        _reseed_post(ledger, body, initial=True)
        patch.setattr(runtime, "_jev_cutoff", one_page)
        assert _run_one(ledger, cfg, answer, external)["done"] == 0
        [prior] = ledger.artifacts(semantic_policy.KIND_ASSESS)
        assert len(asked) == 2 and json.loads(prior["meta"])["technical_status"] == "pending"
        job = runtime.JobToken.from_row(ledger.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone())
        if case == "reserved":
            runtime.usage_reserver(ledger, job, kind="semantic_usage",
                                   model=jev.default_model(), project_id=1, message_id=1)({}, 5)
        if case == "bad_answer":
            with ledger.db:
                ledger.db.execute("UPDATE artifacts SET content=json_set(content,?,2) WHERE artifact_id=?",
                                  (f"$.verdicts.{asked[0]}.noul", prior["artifact_id"]))
        if case in ("damaged", "invalidated", "wrong_model"):
            key, value = {"damaged": ("jev_input", "0" * 64), "invalidated": ("invalidated", 1),
                          "wrong_model": ("judge_model", "different")}[case]
            with ledger.db:
                ledger.db.execute("UPDATE artifacts SET meta=json_set(meta,?,?) WHERE artifact_id=?",
                                  ("$." + key, value, prior["artifact_id"]))
        _reseed_post(ledger, body + ("追記。" if case == "other_source" else ""))
        current = runtime.JobToken.from_row(ledger.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone())
        assert current.job_id == job.job_id and current.generation != job.generation
    if case == "new_policy":
        cfg["semantic"]["match_threshold"] = 0.86
    if case != "unavailable":
        cfg["semantic"]["daily_request_budget"] = 50
    if case == "second_stop":
        with closing(_ledger(tmp_path)) as ledger, monkeypatch.context() as patch:
            patch.setattr(runtime, "_jev_cutoff", one_page)
            assert _run_one(ledger, cfg, answer, external)["done"] == 0
            assert len(asked) == 2
    with closing(_ledger(tmp_path)) as ledger:
        if case == "reservation_race":
            from semantic_job_run import JobRun

            record = JobRun.record_bundle

            def reserve_then_record(run):
                runtime.usage_reserver(ledger, run.token, kind="semantic_usage",
                                       model=jev.default_model(), project_id=1, message_id=1)({}, 5)
                record(run)

            monkeypatch.setattr(JobRun, "record_bundle", reserve_then_record)
        if case == "rollback":
            ledger.db.execute("CREATE TEMP TRIGGER reject_bundle BEFORE INSERT ON artifacts "
                              "WHEN NEW.kind='semantic_bundle' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
            errors = []
            assert _run_one(ledger, cfg, answer, external, errors=errors)["done"] == 0
            assert len(errors) == 1 and errors[0].endswith("IntegrityError")
            assert len(ledger.artifacts(semantic_policy.KIND_BUNDLE)) == 1
            assert len(ledger.artifacts(semantic_policy.KIND_ASSESS)) == 1 and len(asked) == 2
            ledger.db.execute("DROP TRIGGER reject_bundle")
        result = _run_one(ledger, cfg, answer, external)
        if case == "other_source":
            assert result["done"] == 1 and external.requests_made > 0 and len(asked) == 2
            return
        assert not external.requests_made
        assert len(ledger.artifacts("semantic_usage")) == int(case in ("reserved", "reservation_race"))
        if case not in ("unavailable", "recovered", "second_stop", "rollback"):
            assert result["done"] == result["failed"] == 0 and result["deferred"] == 1
            assert len(asked) == 2 and len(ledger.artifacts(semantic_policy.KIND_BUNDLE)) == 1
            return
        assert result["done"] == 1
        assert sorted(asked) == sorted(questions)
        assert dict(prior) == dict(ledger.artifacts(semantic_policy.KIND_ASSESS)[0])
        assert _run_one(ledger, cfg, answer, external)["done"] == 0
        assert not external.requests_made and len(asked) == len(questions)


@pytest.mark.parametrize("case", ["return", "repeat", "completed", "damaged", "reserved", "conflict",
                                  "return_invalidated", "return_conflict"])
def test_reply_count_return_uses_latest_local_progress(tmp_path, monkeypatch, case):
    cfg = _cfg("assist", budget=0, max_questions_per_request=2, summary_mode="off")
    questions = semantic_store.primary_questions(semantic_policy.runtime_config(cfg)[0])
    asked = []
    external = _FakeJev()

    def answer(prompt, **kwargs):
        if "Answer every question independently" in prompt:
            batch = json.loads(prompt.rsplit("\nquestions:\n", 1)[1])
            if set(batch) <= questions.keys():
                asked.extend(batch)
        return _local_judge_llm(prompt, **kwargs)

    for index in range(4 if case == "repeat" else 2):
        with closing(_ledger(tmp_path)) as ledger, monkeypatch.context() as patch:
            if not index:
                _reseed_post(ledger, BODY, initial=True)
            else:
                cfg["semantic"]["daily_request_budget"] = 50
                _reseed_post(ledger, BODY, reply_count=index % 2)
            if index and case == "completed":
                assert _run_one(ledger, cfg, answer, external)["done"] == 1
                break

            def one_page(cutoff, attempt_s=0, *, limit=2 * (index + 1)):
                if len(asked) >= limit:
                    raise runtime.RuntimeBudgetShort("jev_next_call")

            patch.setattr(runtime, "_jev_cutoff", one_page)
            assert _run_one(ledger, cfg, answer, external)["done"] == 0
            assert len(set(asked)) == len(asked) == 2 * (index + 1)

    with closing(_ledger(tmp_path)) as ledger:
        if case == "reserved":
            job = runtime.JobToken.from_row(ledger.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone())
            runtime.usage_reserver(ledger, job, kind="semantic_usage",
                                   model=jev.default_model(), project_id=1, message_id=1)({}, 5)
        if case in ("damaged", "conflict"):
            page = ledger.artifacts(semantic_policy.KIND_ASSESS)[-1]
            with ledger.db:
                if case == "damaged":
                    ledger.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.invalidated',1) WHERE artifact_id=?",
                                      (page["artifact_id"],))
                else:
                    data = json.loads(page["content"])
                    del data["verdicts"][asked[0]]
                    ledger.db.execute("UPDATE artifacts SET content=? WHERE kind=? AND json_extract(meta,'$.fingerprint')=?",
                                      (json.dumps(data), semantic_policy.KIND_ASSESS, json.loads(page["meta"])["fingerprint"]))
        _reseed_post(ledger, BODY, reply_count=0)
        if case.startswith("return_"):
            from semantic_job_run import JobRun

            record = JobRun.record_bundle

            def race(run):
                with ledger.db:
                    if case == "return_invalidated":
                        first = ledger.artifacts(semantic_policy.KIND_BUNDLE)[0]
                        ledger.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.invalidated',1) WHERE artifact_id=?",
                                          (first["artifact_id"],))
                    else:
                        first = ledger.artifacts(semantic_policy.KIND_ASSESS)[0]
                        data = json.loads(first["content"])
                        data["verdicts"][asked[0]] = {"noul": 1, "verdict": jev.verdict_for(1, 0.85, 0.15)}
                        ledger.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                                          (json.dumps(data), first["artifact_id"]))
                record(run)

            monkeypatch.setattr(JobRun, "record_bundle", race)
        result = _run_one(ledger, cfg, answer, external)
        assert not external.requests_made and len(ledger.artifacts("semantic_usage")) == int(case == "reserved")
        if case in ("damaged", "reserved", "conflict", "return_invalidated", "return_conflict"):
            assert len(asked) == 4 and not result["done"] and not result["failed"]
            assert len(ledger.artifacts(semantic_policy.KIND_BUNDLE)) == 2
            return
        assert sorted(asked) == sorted(questions), (len(asked), len(questions))
        assert result["done"] == 1 and _run_one(ledger, cfg, answer, external)["done"] == 0
        assert not external.requests_made and len(asked) == len(questions)


@pytest.mark.parametrize("case", ["bundle", "assessed", "marked", "new_key", "reserved",
                                  "bad_input", "wrong_owner", "bad_model"])
def test_legacy_implicit_local_resumes_only_under_the_same_local_policy(tmp_path, monkeypatch, case):
    import semantic_job_processor

    cfg = _cfg("assist", loop_mode="off")
    with closing(_seeded(tmp_path)) as ledger, monkeypatch.context() as patch:
        _automatic_generation(ledger, cfg, monkeypatch, key=False)
        # The previous default wrote the same, unmarked records as a fixed
        # local judge. Interrupt it either before a question or before summary.
        legacy = {"semantic": {**cfg["semantic"], "judge": "local"}}

        def interrupt(*args, **kwargs):
            raise runtime.RuntimeBudgetShort("before_summary")

        patch.setattr(semantic_job_processor, "summarize_targets", interrupt)
        assert _run_one(ledger, legacy, interrupt if case == "bundle" else _local_judge_llm)["done"] == 0
        [bundle] = ledger.artifacts(semantic_policy.KIND_BUNDLE)
        assert "fallback_from_policy" not in json.loads(bundle["meta"])
        assert bool(ledger.artifacts(semantic_policy.KIND_ASSESS)) == (case != "bundle")
        if case == "reserved":
            job = ledger.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone()
            runtime.usage_reserver(ledger, runtime.JobToken.from_row(job), kind="semantic_usage",
                                   model=jev.default_model(), project_id=1, message_id=1)({}, 5)
        with ledger.db:
            if case == "bad_input":
                ledger.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.jev_input',?) WHERE kind='semantic_assess'",
                                  ("0" * 64,))
            if case == "wrong_owner":
                ledger.db.execute("UPDATE artifacts SET content=json_set(content,'$.project_id',2) WHERE kind='semantic_bundle'")
            if case == "marked":
                ledger.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.fallback_from_policy',?) "
                                  "WHERE kind='semantic_assess'", ("0" * 64,))
    if case == "bad_model":
        cfg["local_llm"] = {"model": "synthetic-local-b"}
    external = _FakeJev() if case == "new_key" else None
    monkeypatch.setattr(semantic_policy, "runtime_key_present", lambda *a: external is not None)
    seen = []
    questions = semantic_store.primary_questions(semantic_policy.runtime_config(cfg)[0])

    def answer(prompt, **kwargs):
        batch = json.loads(prompt.rsplit("\nquestions:\n", 1)[1]) if "Answer every question independently" in prompt else {}
        seen.append(bool(questions.keys() & batch.keys()))
        return _local_judge_llm(prompt, **kwargs)

    with closing(_ledger(tmp_path)) as ledger:
        result = _run_one(ledger, cfg, answer, external)
        assert not external or external.requests_made == 0
        assert len(ledger.artifacts("semantic_usage")) == int(case == "reserved")
        if case not in ("bundle", "assessed"):
            assert not seen and result["done"] == result["failed"] == 0
            return
        assert result["done"] == 1 and seen and any(seen) == (case == "bundle")
        assert [dict(r) for r in ledger.artifacts(semantic_policy.KIND_BUNDLE)] == [dict(bundle)]
        assert all("fallback_from_policy" not in json.loads(row["meta"])
                   for row in ledger.artifacts(semantic_policy.KIND_ASSESS))


@pytest.mark.parametrize("interruption", ["deadline", "busy"])
def test_short_local_windows_resume_primary_questions_without_new_attempts(tmp_path, monkeypatch, interruption):
    external = _FakeJev()
    calls = []
    cfg = _cfg("assist", budget=0, max_questions_per_request=2, loop_mode="off")
    questions = semantic_store.primary_questions(semantic_policy.runtime_config(cfg)[0])

    def answer(prompt, **kwargs):
        if "Answer every question independently" in prompt:
            batch = json.loads(prompt.rsplit("\nquestions:\n", 1)[1])
            if set(batch) <= questions.keys():
                state = json.loads(prompt.split("\nstate:\n", 1)[1].split("\nquestions:\n", 1)[0])
                calls.append((state["target"]["id"], tuple(batch)))
        return _local_judge_llm(prompt, **kwargs)

    def run(ledger):
        with ledger.db:
            ledger.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
        return semantic_drain.run_due(ledger, cfg, {"errors": []}, time.monotonic() + 300,
                                      jev_client=external, llm_fn=answer, max_jobs=1, lane="backlog")

    for index in range(3):
        def limit(cutoff, attempt_s=0, *, allowed=index + 1):
            if len(calls) >= allowed:
                if interruption == "busy":
                    raise runtime.LLMNotSent("llm_turn_busy")
                raise runtime.RuntimeBudgetShort("jev_next_call")

        with closing(_seeded(tmp_path) if index == 0 else _ledger(tmp_path)) as ledger, \
                monkeypatch.context() as patch:
            patch.setattr(runtime, "_jev_cutoff", limit)
            result = run(ledger)
            assert len(calls) == index + 1 and result["done"] == 0
            job = ledger.db.execute("SELECT state,attempts FROM fetch_jobs WHERE kind='semantic'").fetchone()
            assert tuple(job) == ("pending", 0) and result["progressed"] == 1
            rows = ledger.artifacts(semantic_policy.KIND_ASSESS)
            assert len(rows) == index + 1
            row = rows[-1]
            meta, content = json.loads(row["meta"]), json.loads(row["content"])
            assert meta["technical_status"] == "pending" and meta["fallback_from_policy"]
            assert len(content["verdicts"]) == (index + 1) * 2
            assert not ledger.artifacts(semantic_policy.KIND_AUDIT)
        cfg["semantic"]["daily_request_budget"] = 50

    with closing(_ledger(tmp_path)) as ledger:
        assert run(ledger)["done"] == 1
        asked = [qid for target, batch in calls if target == calls[0][0] for qid in batch]
        assert sorted(asked) == sorted(questions)
        assert external.requests_made == 0 and not ledger.artifacts("semantic_usage")


@pytest.mark.parametrize("change", [
    "UPDATE patients SET fetch_state='forbidden',fetch_reason=NULL WHERE project_id=1",
    "UPDATE fetch_jobs SET state='done' WHERE kind='semantic'",
    "UPDATE messages SET body_text='合成の変更',content_hash='other' WHERE project_id=1",
])
def test_automatic_checkpoint_checks_owner_and_source_after_an_answer(tmp_path, monkeypatch, change):
    external = _FakeJev()
    with closing(_seeded(tmp_path)) as ledger:
        db_path = ledger.db.execute("PRAGMA database_list").fetchone()[2]
        evaluated = []
        real = jev.evaluate_once_more

        def change_before_save(*args, **kwargs):
            assert not ledger.db.in_transaction
            result = real(*args, **kwargs)
            with closing(sqlite3.connect(db_path)) as other, other:
                assert other.execute(change).rowcount
            evaluated.append(1)
            return result

        monkeypatch.setattr(jev, "evaluate_once_more", change_before_save)
        cfg = _cfg("assist", budget=0, max_questions_per_request=2, loop_mode="off")
        result = semantic_drain.run_due(ledger, cfg, {"errors": []}, time.monotonic() + 300,
                                        jev_client=external, llm_fn=_local_judge_llm, max_jobs=1)
        assert evaluated == [1] and not result["done"] and not external.requests_made
        assert not ledger.artifacts(semantic_policy.KIND_ASSESS)
