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
from semantic_testkit import _FakeJev, _cfg, _ledger, _seeded
from test_local_jev import _local_judge_llm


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
