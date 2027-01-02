"""A check queued again after an answerless skip moves to the local judge; every other record keeps its hold."""
from contextlib import closing
import json
import time

import pytest

import cloud_policy
import external_transfer
from extract_testkit import _hash, _ledger, _message, _v2_artifact
import semantic_drain
import semantic_jev as jev
import semantic_policy
import semantic_qc
import semantic_runtime as runtime
from semantic_store import jev_usage_today
from semantic_testkit import _FakeJev, _ReservingJev, _cfg, _patient
from test_local_jev import _local_judge_llm


class _Jev(_FakeJev):
    """Record which post each external request was about, and fail from the given request on."""

    def __init__(self, error=None, *, fails_from=1):
        super().__init__()
        self.targets, self.refusal, self.fails_from = [], error, fails_from

    def evaluate(self, state, questions, deadline):
        self.targets.append(state["target"]["id"])
        self.error = self.refusal if len(self.targets) >= self.fails_from else None
        return super().evaluate(state, questions, deadline)


def _drain(ledger, external, llm=_local_judge_llm, *, budget=50, mode="assist", **settings):
    cfg = _cfg(mode, extract_qc="annotate", summary_mode="off", loop_mode="off", budget=budget, **settings)
    if mode is None:
        del cfg["semantic"]["mode"]  # the default installation: Jev while its key is present
    return semantic_drain.run_due(ledger, cfg, {"errors": []}, time.monotonic() + 300,
                                  jev_client=external, llm_fn=llm)


def _jobs(ledger, state):
    return [row["message_id"] for row in ledger.db.execute(
        "SELECT message_id FROM fetch_jobs WHERE kind='extract_qc' AND state=? ORDER BY message_id", (state,))]


def _usage(ledger):
    return [tuple(row) for row in ledger.db.execute(
        "SELECT artifact_id,message_id,content,meta FROM artifacts WHERE kind='semantic_usage' ORDER BY artifact_id")]


def _skip(ledger, mid):
    return ledger.db.execute("SELECT * FROM artifacts WHERE kind='extract_qc_skipped' AND message_id=? "
                             "ORDER BY artifact_id DESC", (mid,)).fetchone()


def _requeued(ledger, *, reserving=True, answered_pages=0, **settings):
    """Jev fails both posts, then refuses payment for one: the other is queued again, unsent.

    Returns the queued post. The refused one is ``3 - queued``.
    """
    _patient(ledger)
    ledger.save_messages([_message(mid, body=f"合成の観察記録{mid}。") for mid in (1, 2)])
    for mid in (1, 2):
        _v2_artifact(ledger, mid, _hash(ledger, mid))
    wrap = _ReservingJev if reserving else (lambda client: client)
    for error in (jev.JevError("transport", "http_503", retryable=True, status=503),
                  jev.JevError("payment_required", "http_402", status=402)):
        external = _Jev(error, fails_from=answered_pages + 1)
        result = _drain(ledger, wrap(external), **settings)
        answered_pages = 0
    [queued] = _jobs(ledger, "pending")
    assert result["jev_blocked"] == "payment_required" and external.targets == [f"m{3 - queued}"]
    assert _jobs(ledger, "done") == [3 - queued]
    assert json.loads(_skip(ledger, queued)["content"])["reason"] == "service_unavailable"
    assert not ledger.artifacts("extract_qc")
    return queued


def _records(ledger):
    return [tuple(row) for row in ledger.db.execute(
        "SELECT artifact_id,kind,message_id,model,content,meta FROM artifacts WHERE kind='semantic_usage' "
        "OR kind LIKE 'extract_qc%' ORDER BY artifact_id")]


def _held(ledger, mid, **settings):
    """One pass without Jev leaves the queued check, every stored record and both judges untouched."""
    before, external, local = _records(ledger), _Jev(), []
    result = _drain(ledger, external, lambda *a, **k: local.append(1), budget=0, **settings)
    assert not local and not external.targets and not result["done"]
    assert _records(ledger) == before and _jobs(ledger, "pending") == [mid]
    return result["defer_reasons"]


def test_check_queued_again_after_an_answerless_skip_is_judged_locally(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        mid = _requeued(ledger)
        usage, local = _usage(ledger), []
        assert jev_usage_today(ledger) == 3

        def answer(prompt, **kwargs):
            local.append(1)
            return _local_judge_llm(prompt, **kwargs)

        external = _Jev()
        result = _drain(ledger, external, answer, budget=0)
        assert result["done"] == 1 and local and not external.targets
        [qc] = ledger.artifacts("extract_qc")
        assert qc["message_id"] == mid and qc["model"].startswith("local-jev/")
        assert json.loads(qc["meta"])["qc"] == "done" and json.loads(qc["meta"])["fallback_from_policy"]
        assert not _jobs(ledger, "pending")
        # The earlier sends stay counted: nothing is released or rewritten.
        assert _usage(ledger) == usage and jev_usage_today(ledger) == 3

        # A recovered Jev checks only the post it last refused.
        del local[:]
        recovered = _Jev()
        result = _drain(ledger, _ReservingJev(recovered), answer)
        assert result["done"] == 1 and set(recovered.targets) == {f"m{3 - mid}"} and not local
        assert {row["message_id"]: row["model"].startswith("local-jev/")
                for row in ledger.artifacts("extract_qc")} == {mid: True, 3 - mid: False}
        assert [row for row in _usage(ledger) if row[1] == mid] == [row for row in usage if row[1] == mid]


def test_check_queued_again_is_judged_locally_after_the_key_is_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(external_transfer, "status", lambda root=None: {"state": "not_required", "auto_enable": True})
    monkeypatch.setattr(semantic_policy, "runtime_key_present", lambda *a: True)
    with closing(_ledger(tmp_path)) as ledger:
        _requeued(ledger, mode=None)
        usage, local = _usage(ledger), []

        def answer(prompt, **kwargs):
            local.append(1)
            return _local_judge_llm(prompt, **kwargs)

        monkeypatch.setattr(semantic_policy, "runtime_key_present", lambda *a: False)
        result = _drain(ledger, None, answer, mode=None)
        # The local judge is now the automatic one: the refused post is queued again and judged too.
        assert result["done"] == 2 and local and _usage(ledger) == usage
        assert sorted((row["message_id"], row["model"].startswith("local-jev/"))
                      for row in ledger.artifacts("extract_qc")) == [(1, True), (2, True)]
        assert not _jobs(ledger, "pending")


def test_check_left_waiting_is_judged_locally_on_the_patrol_after_300_seconds(tmp_path, monkeypatch):
    with closing(_ledger(tmp_path)) as ledger:
        _requeued(ledger)
        now, local = time.time(), []
        monkeypatch.setattr(time, "time", lambda: now)
        # The hold this replaces deferred the job like this on every pass.
        job = ledger.db.execute("SELECT * FROM fetch_jobs WHERE kind='extract_qc' AND state='pending'").fetchone()
        assert runtime.transition(ledger, runtime.JobToken.from_row(job), "defer", retry_in=300)

        def answer(prompt, **kwargs):
            local.append(1)
            return _local_judge_llm(prompt, **kwargs)

        monkeypatch.setattr(time, "time", lambda: now + 299)
        assert not _drain(ledger, _Jev(), answer, budget=0)["done"] and not local
        monkeypatch.setattr(time, "time", lambda: now + 301)
        assert _drain(ledger, _Jev(), answer, budget=0)["done"] == 1 and local
        assert not _jobs(ledger, "pending")


def test_local_check_started_after_a_skip_stays_local_when_jev_recovers(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        mid = _requeued(ledger, max_questions_per_request=1)
        usage, pages = _usage(ledger), []

        def interrupted(prompt, **kwargs):
            pages.append(list(json.loads(prompt.rsplit("\nquestions:\n", 1)[1])))
            if len(pages) > 1:
                raise TimeoutError
            return _local_judge_llm(prompt, **kwargs)

        result = _drain(ledger, _Jev(), interrupted, budget=0, max_questions_per_request=1)
        assert not result["done"] and len(pages) >= 2 and _jobs(ledger, "pending") == [mid]
        [wait] = ledger.artifacts(semantic_qc.QC_WAIT_KIND)
        assert list(json.loads(wait["content"])["answers"]) == pages[0]
        assert json.loads(wait["meta"])["fallback_from_policy"]
        with ledger.db:
            ledger.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='extract_qc'")

        resumed, recovered = [], _Jev()

        def answer(prompt, **kwargs):
            resumed.append(list(json.loads(prompt.rsplit("\nquestions:\n", 1)[1])))
            return _local_judge_llm(prompt, **kwargs)

        _drain(ledger, _ReservingJev(recovered), answer, max_questions_per_request=1)
        # Jev is back for the other post; this one finishes where its local judge stopped.
        assert f"m{mid}" not in recovered.targets and resumed and pages[0] not in resumed
        [qc] = [row for row in ledger.artifacts("extract_qc") if row["message_id"] == mid]
        assert qc["model"].startswith("local-jev/") and not ledger.artifacts(semantic_qc.QC_WAIT_KIND)
        assert [row for row in _usage(ledger) if row[1] == mid] == [row for row in usage if row[1] == mid]


def _later_reservation(ledger, mid):
    row = ledger.db.execute("SELECT content,meta,model FROM artifacts WHERE kind='semantic_usage' "
                            "AND message_id=?", (mid,)).fetchone()
    ledger.artifact_add("semantic_usage", row["content"], project_id=1, message_id=mid,
                        model=row["model"], meta=json.loads(row["meta"]))


def _edit_usage(ledger, mid, change):
    row = ledger.db.execute("SELECT artifact_id,content,meta FROM artifacts WHERE kind='semantic_usage' "
                            "AND message_id=?", (mid,)).fetchone()
    content, meta = json.loads(row["content"]), json.loads(row["meta"])
    change(content, meta)
    ledger.db.execute("UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?",
                      (json.dumps(content), json.dumps(meta), row["artifact_id"]))


def _edit_skip(ledger, mid, change):
    row = _skip(ledger, mid)
    content, meta = json.loads(row["content"]), json.loads(row["meta"])
    change(content, meta)
    ledger.db.execute("UPDATE artifacts SET content=?,meta=? WHERE artifact_id=?",
                      (json.dumps(content), json.dumps(meta), row["artifact_id"]))


def _external_wait(ledger, mid):
    job = ledger.db.execute("SELECT * FROM fetch_jobs WHERE kind='extract_qc' AND message_id=?", (mid,)).fetchone()
    prepared = semantic_qc._qc_input(ledger.db, job, time.time())
    qid = next(key for key, question in prepared.questions.items() if question["type"] == "noul")
    ledger.artifact_add(semantic_qc.QC_WAIT_KIND, json.dumps({"answers": {qid: {"type": "noul", "noul": 0.1}}}),
                        project_id=1, message_id=mid, model=jev.default_model(),
                        meta={semantic_drain.VERSION_KEY: semantic_drain.CURRENT_VERSION, **prepared.binding})


_UNPROVEN = {
    "send reserved after the skip": _later_reservation,
    "send record of no extraction": lambda ledger, mid: _edit_usage(
        ledger, mid, lambda content, meta: meta.pop("generation")),
    "send record of no job": lambda ledger, mid: _edit_usage(
        ledger, mid, lambda content, meta: (content.pop("job_id"), meta.pop("job_id", None))),
    "send record already changed": lambda ledger, mid: _edit_usage(
        ledger, mid, lambda content, meta: content.update(reserved=False)),
    "integer used as a reservation flag": lambda ledger, mid: _edit_usage(
        ledger, mid, lambda content, meta: content.update(reserved=1)),
    "reservation count missing": lambda ledger, mid: _edit_usage(
        ledger, mid, lambda content, meta: meta.pop("jev_requests")),
    "reservation without a matching metadata owner": lambda ledger, mid: _edit_usage(
        ledger, mid, lambda content, meta: meta.pop("job_id")),
    "unreadable send record": lambda ledger, mid: ledger.db.execute(
        "UPDATE artifacts SET meta='{' WHERE kind='semantic_usage' AND message_id=?", (mid,)),
    "send record that is not an object": lambda ledger, mid: ledger.db.execute(
        "UPDATE artifacts SET meta='[]' WHERE kind='semantic_usage' AND message_id=?", (mid,)),
    "skip of another extraction": lambda ledger, mid: _edit_skip(
        ledger, mid, lambda content, meta: meta.update(source_artifact_id=meta["source_artifact_id"] + 100)),
    "skip for an unknown reason": lambda ledger, mid: _edit_skip(
        ledger, mid, lambda content, meta: content.update(reason="synthetic_unknown")),
    "skip with an extra field": lambda ledger, mid: _edit_skip(
        ledger, mid, lambda content, meta: content.update(note="synthetic")),
    "external answers stored after the skip": _external_wait,
    "job already attempted": lambda ledger, mid: ledger.db.execute(
        "UPDATE fetch_jobs SET attempts=1 WHERE kind='extract_qc' AND message_id=?", (mid,)),
}
_STOPPED = {
    "patient no longer readable": lambda ledger, mid: ledger.db.execute(
        "UPDATE patients SET fetch_state='forbidden',fetch_reason=NULL WHERE project_id=1"),
    "standing stop": lambda ledger, mid: cloud_policy.stop(ledger),
}


@pytest.mark.parametrize("case", list(_UNPROVEN))
def test_requeued_check_stays_held_without_full_proof(tmp_path, case):
    with closing(_ledger(tmp_path)) as ledger:
        mid = _requeued(ledger)
        with ledger.db:
            _UNPROVEN[case](ledger, mid)
        # The judge is never chosen: nothing later in the job has to catch it.
        assert _held(ledger, mid) == {"jev_skip_unverified": 1}


@pytest.mark.parametrize("case", list(_STOPPED))
def test_requeued_check_stays_held_while_its_work_is_stopped(tmp_path, case):
    with closing(_ledger(tmp_path)) as ledger:
        mid = _requeued(ledger)
        with ledger.db:
            _STOPPED[case](ledger, mid)
        _held(ledger, mid)


def test_send_reported_only_after_the_job_keeps_the_hold(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        # A client without send-time hooks leaves one total per job: no proof of when it was sent.
        mid = _requeued(ledger, reserving=False)
        assert _held(ledger, mid) == {"jev_skip_unverified": 1}


def test_skip_that_kept_external_answers_keeps_the_hold(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        mid = _requeued(ledger, answered_pages=1, max_questions_per_request=1)
        assert json.loads(_skip(ledger, mid)["content"])["partial_answers"]
        assert _held(ledger, mid, max_questions_per_request=1) == {"jev_skip_unverified": 1}


@pytest.mark.parametrize("settings", [{"judge": "jev"}, {"mode": "off"}])
def test_explicit_judge_and_off_never_move_the_check_to_the_local_judge(tmp_path, settings):
    with closing(_ledger(tmp_path)) as ledger:
        mid = _requeued(ledger)
        usage, external, local = _usage(ledger), _Jev(), []
        _drain(ledger, external, lambda *a, **k: local.append(1), budget=0, **settings)
        assert not local and not external.targets and not ledger.artifacts("extract_qc")
        assert _usage(ledger) == usage
        assert json.loads(_skip(ledger, mid)["content"]).keys() == {"status", "reason"}
