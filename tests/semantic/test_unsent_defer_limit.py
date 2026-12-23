"""A member-bound cloud hold that consumes no attempt is counted per input and
ends the job failed at a fixed limit, instead of re-selecting it without end.

Synthetic fixtures and temp DB only; the processor is stubbed at its result
contract, selection and the fenced transitions stay real."""
import json
import time

import pytest

import semantic_drain
import semantic_drain_accounting
import semantic_runtime as runtime
import semantic_unsent_defers
from semantic_testkit import _ledger, _message
from test_free_defer_backoff import (
    _cloud_drain, _cloud_lane, _job, _processor, _row, _run, jobs_db as jobs_db,
)


def _seeded_job(tmp_path):
    db = _ledger(tmp_path)
    db.save_messages([_message()])
    db.semantic_seed(1, [1], {"source": "history_import"})
    return db


def _row_of(db):
    return db.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone()


def _apply(db, status, hold):
    out = {"done": 0, "deferred": 0, "failed": 0}
    semantic_drain_accounting._apply_job_status(
        db, runtime.JobToken.from_row(_row_of(db)), 6, status, False, out, unsent_hold=hold)
    return out


def _count(row):
    return semantic_unsent_defers.current_count(runtime.parse_payload(row))


def test_repeated_unsent_holds_fail_the_job_at_the_limit(tmp_path):
    db = _seeded_job(tmp_path)
    try:
        for n in range(1, semantic_unsent_defers.LIMIT):
            out = _apply(db, "deferred", True)
            row = _row_of(db)
            assert out["deferred"] == 1 and row["state"] == "pending" and row["attempts"] == 0
            assert _count(row) == n
        out = _apply(db, "deferred", True)
        row = _row_of(db)
        # before the change the job stayed pending forever with attempts 0
        assert out["failed"] == 1
        assert (row["state"], row["reason_code"]) == ("failed", semantic_unsent_defers.REASON)
        assert _count(row) == semantic_unsent_defers.LIMIT
    finally:
        db.close()


@pytest.mark.parametrize("status", ["deferred", "deferred_short", "retry"])
def test_another_outcome_ends_the_run(tmp_path, status):
    db = _seeded_job(tmp_path)
    try:
        for _ in range(3):
            _apply(db, "deferred", True)
        assert _count(_row_of(db)) == 3
        _apply(db, status, False)
        row = _row_of(db)
        assert semantic_unsent_defers.PAYLOAD_KEY not in runtime.parse_payload(row)
        _apply(db, "deferred", True)
        assert _count(_row_of(db)) == 1
    finally:
        db.close()


@pytest.mark.parametrize("replaced", [False, True])
def test_an_exception_interrupts_the_series_only_on_the_job_that_failed(jobs_db, monkeypatch, replaced):
    held = _job(jobs_db, 100)
    _processor(monkeypatch, code="cloud_unit_unresolved", extra=SETTLED)
    _run(jobs_db)
    assert _drain_count(jobs_db, held) == 1
    with jobs_db.db:
        jobs_db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE job_id=?", (held,))

    def interrupted(*args, **kwargs):
        if replaced:
            with jobs_db.db:
                jobs_db.db.execute("UPDATE fetch_jobs SET attempts=attempts+1 WHERE job_id=?", (held,))
        raise ValueError("synthetic")

    monkeypatch.setattr(semantic_drain, "_process_job", interrupted)
    result = _run(jobs_db)
    row = _row(jobs_db, held)
    assert row["attempts"] == 1 and row["state"] == "pending"
    assert result["job_metrics"][0]["status"] == "error"
    assert (result["failed"], result["deferred"]) == ((0, 1) if replaced else (1, 0))
    assert _drain_count(jobs_db, held) == (1 if replaced else 0)
    if not replaced:
        with jobs_db.db:
            jobs_db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE job_id=?", (held,))
        _processor(monkeypatch, code="cloud_unit_unresolved", extra=SETTLED)
        _run(jobs_db)
        assert _drain_count(jobs_db, held) == 1


def test_a_rejected_congestion_defer_never_spends_a_free_retry(tmp_path):
    db = _seeded_job(tmp_path)
    try:
        _apply(db, "deferred", True)
        token = runtime.JobToken.from_row(_row_of(db))
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET attempts=attempts+1 WHERE job_id=?", (token.job_id,))
        out = {"done": 0, "deferred": 0, "failed": 0}
        semantic_drain_accounting._apply_job_status(db, token, 6, "retry", False, out, congestion=True)
        assert _count(_row_of(db)) == 1
        assert semantic_drain_accounting._congestion_exemptions(db, token) == 0
        current = runtime.JobToken.from_row(_row_of(db))
        semantic_drain_accounting._apply_job_status(db, current, 6, "retry", False, out, congestion=True)
        assert _count(_row_of(db)) == 0
        assert semantic_drain_accounting._congestion_exemptions(db, current) == 1
    finally:
        db.close()


def test_an_unrelated_defer_leaves_the_payload_untouched(tmp_path):
    db = _seeded_job(tmp_path)
    try:
        before = _row_of(db)["payload"]
        _apply(db, "deferred", False)
        assert _row_of(db)["payload"] == before
    finally:
        db.close()


def test_revival_starts_a_new_series(tmp_path):
    db = _seeded_job(tmp_path)
    try:
        for _ in range(semantic_unsent_defers.LIMIT):
            _apply(db, "deferred", True)
        assert _row_of(db)["state"] == "failed"
        revived = semantic_drain.revive_failed(db, time.time() + semantic_drain.REVIVE_COOLDOWN_S + 1)
        assert revived["revived"] == 1
        row = _row_of(db)
        assert row["state"] == "pending" and _count(row) == 0
        assert semantic_unsent_defers.health_detail(db.db, lambda read: read(None))["unsent_defer_max"] == 0
        _apply(db, "deferred", True)
        assert _count(_row_of(db)) == 1 and _row_of(db)["state"] == "pending"
    finally:
        db.close()


def test_a_new_reply_resets_the_displayed_count_before_the_next_run(tmp_path):
    db = _seeded_job(tmp_path)
    try:
        _apply(db, "deferred", True)
        db.save_messages([_message(2, parent=1)], project_id=1)
        db.semantic_seed(1, [1, 2], {"source": "history_import"})
        detail = semantic_unsent_defers.health_detail(db.db, lambda read: read(None))
        assert detail["unsent_defer_pending"] == detail["unsent_defer_max"] == 0
        assert _count(_row_of(db)) == 0
    finally:
        db.close()


def test_the_payload_update_is_fenced_by_the_job_token(tmp_path):
    db = _seeded_job(tmp_path)
    try:
        token = runtime.JobToken.from_row(_row_of(db))
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET attempts=attempts+1")
        out = {"done": 0, "deferred": 0, "failed": 0}
        semantic_drain_accounting._apply_job_status(db, token, 6, "deferred", False, out,
                                                    unsent_hold=True)
        assert semantic_unsent_defers.PAYLOAD_KEY not in runtime.parse_payload(_row_of(db))
        with pytest.raises(ValueError):
            runtime.transition(db, runtime.JobToken.from_row(_row_of(db)), "done",
                               payload=json.dumps({}))
    finally:
        db.close()


def _drain_count(db, job_id):
    # The drain keys the run with its own effective execution generation; the
    # key itself is covered by test_a_new_execution_generation_starts_a_new_run.
    entry = runtime.parse_payload(_row(db, job_id)).get(semantic_unsent_defers.PAYLOAD_KEY)
    return entry["count"] if isinstance(entry, dict) else 0


SETTLED = {"unsent_settled": True}


@pytest.mark.parametrize("code,extra,counted", [
    # proven to wait on an input change: a settled repeat or a parked hand-over
    ("cloud_unit_unresolved", SETTLED, True),
    ("cloud_fallback_unavailable", {**SETTLED, "unsent_parked": True}, True),
    ("cloud_superseded_local", SETTLED, True),
    # a budget-blocked next send (cloud_send_blocked) is not a settled refusal
    ("cloud_unit_unresolved", {"unsent_settled": False}, False),
    # a lasting send stop waits the hour, but a new month or a setting may lift it
    ("cloud_unit_unresolved", {**SETTLED, "unsent_stopped": True}, False),
    ("cloud_unit_unresolved", {}, False),
    # a send only the backlog worker may make waits for time, not an input change
    ("cloud_unit_unresolved", {**SETTLED, "unsent_worker_wait": True}, False),
    # time-outs and capacity clear by themselves
    ("cloud_guard", SETTLED, False),
    ("cloud_capacity", SETTLED, False),
    ("audit_empty_unverified", SETTLED, False),
])
def test_drain_counts_only_holds_that_wait_on_an_input_change(jobs_db, monkeypatch, code, extra,
                                                              counted):
    held = _job(jobs_db, 100)
    _processor(monkeypatch, code=code, extra=extra)
    _run(jobs_db)
    assert _drain_count(jobs_db, held) == (1 if counted else 0)


@pytest.mark.parametrize("not_sent", ["llm_unreachable", "llm_turn_busy"])
def test_drain_does_not_count_an_unavailable_local_model(jobs_db, monkeypatch, not_sent):
    held = _job(jobs_db, 100)
    _processor(monkeypatch, code="cloud_unit_unresolved", not_sent=not_sent, extra=SETTLED)
    _run(jobs_db)
    assert _drain_count(jobs_db, held) == 0


def test_refused_empty_summary_repair_is_counted_by_its_target_code(jobs_db, monkeypatch):
    """The first cause stays audit_empty_unverified; the target's own cloud hold counts."""
    held = _job(jobs_db, 100)
    _processor(monkeypatch, code="audit_empty_unverified", held_codes="cloud_unit_unresolved",
               extra=SETTLED)
    for n in range(1, semantic_unsent_defers.LIMIT):
        _run(jobs_db)
        row = _row(jobs_db, held)
        # before the change the count stayed 0 and the job waited without end
        assert row["state"] == "pending" and _drain_count(jobs_db, held) == n
        with jobs_db.db:
            jobs_db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE job_id=?", (held,))
    _run(jobs_db)
    row = _row(jobs_db, held)
    assert (row["state"], row["reason_code"]) == ("failed", semantic_unsent_defers.REASON)


def test_a_transient_hold_of_another_target_breaks_the_run(jobs_db, monkeypatch):
    """An empty-summary repair refused as a settled repeat counts alone; in a
    pass where another target waits on cloud capacity it does not, and the run
    ends (cloud_capacity carries no unsent mark, so unsent_settled stays True)."""
    held = _job(jobs_db, 100, targets=[100, 101])
    codes = {"held_target_codes": {100: "cloud_unit_unresolved"}}

    def process(db, scfg, job, jev_client, llm_fn, deadline, **kw):
        semantic_drain._why(kw["diagnostics"], "audit_empty_unverified")
        kw["diagnostics"].update(SETTLED, **codes)
        return "deferred"

    monkeypatch.setattr(semantic_drain, "_process_job", process)
    for n in (1, 2):
        _run(jobs_db)
        assert _drain_count(jobs_db, held) == n
        with jobs_db.db:
            jobs_db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE job_id=?", (held,))
    codes["held_target_codes"] = {100: "cloud_unit_unresolved", 101: "cloud_capacity"}
    _run(jobs_db)
    # before the change the mixed pass counted as the 3rd hold
    assert _drain_count(jobs_db, held) == 0
    assert _row(jobs_db, held)["state"] == "pending"


@pytest.mark.parametrize("wait", ["cloud_capacity", "cloud_guard"])
def test_a_temporary_wait_breaks_the_run_even_if_another_member_finished(jobs_db, monkeypatch, wait):
    """A partial assessment does not issue held_target_codes for the whole thread."""
    from semantic_testkit import _llm
    jobs_db.save_messages([_message(1), _message(2, parent=1), _message(3, parent=1)], project_id=1)
    jobs_db.semantic_seed(1, [1, 2, 3], {"source": "synthetic"})
    actions = iter(["cloud_unit_unresolved", wait, "ok"])

    def answer(root, prompt):
        action = next(actions)
        if action == "ok":
            return _llm(prompt)
        error = runtime.LLMNotSent(action)
        if action == "cloud_unit_unresolved":
            error.settled_repeat = True
        raise error

    _cloud_lane(monkeypatch, answer)
    result = _cloud_drain(jobs_db, 1)
    assert next(actions, None) is None
    assert result["deferred"] == 1 and result["failed"] == 0
    assert semantic_unsent_defers.PAYLOAD_KEY not in runtime.parse_payload(_row_of(jobs_db))


@pytest.mark.parametrize("status", ["deferred", "failed"])
def test_a_fenced_failure_is_not_reported_as_a_failed_job(tmp_path, status):
    db = _seeded_job(tmp_path)
    try:
        for _ in range(semantic_unsent_defers.LIMIT - 1):
            _apply(db, "deferred", True)
        token = runtime.JobToken.from_row(_row_of(db))
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET attempts=attempts+1")
        out = {"done": 0, "deferred": 0, "failed": 0}
        semantic_drain_accounting._apply_job_status(db, token, 6, status, False, out, unsent_hold=True)
        assert out["deferred"] == 1 and out["failed"] == 0
        assert _row_of(db)["state"] == "pending"
        assert _count(_row_of(db)) == semantic_unsent_defers.LIMIT - 1
    finally:
        db.close()


def test_a_new_execution_generation_starts_a_new_run(tmp_path):
    """A job without a stored execution generation still restarts its count on a model change."""
    db = _seeded_job(tmp_path)
    try:
        assert "execution_generation" not in runtime.parse_payload(_row_of(db))
        for _ in range(semantic_unsent_defers.LIMIT - 1):
            out = {"done": 0, "deferred": 0, "failed": 0}
            semantic_drain_accounting._apply_job_status(
                db, runtime.JobToken.from_row(_row_of(db)), 6, "deferred", False, out,
                unsent_hold=True, execution="synthetic-model-a")
        assert semantic_unsent_defers.current_count(
            runtime.parse_payload(_row_of(db)), "synthetic-model-a") == semantic_unsent_defers.LIMIT - 1
        out = {"done": 0, "deferred": 0, "failed": 0}
        semantic_drain_accounting._apply_job_status(
            db, runtime.JobToken.from_row(_row_of(db)), 6, "deferred", False, out,
            unsent_hold=True, execution="synthetic-model-b")
        row = _row_of(db)
        # before the change the series key ignored the model and this was the 12th hold
        assert row["state"] == "pending" and out["failed"] == 0
        assert semantic_unsent_defers.current_count(runtime.parse_payload(row), "synthetic-model-b") == 1
    finally:
        db.close()


def test_health_detail_counts_pending_jobs_with_a_run(tmp_path):
    db = _seeded_job(tmp_path)
    try:
        for _ in range(4):
            _apply(db, "deferred", True)
        detail = semantic_unsent_defers.health_detail(db.db, lambda read: read(None))
        assert detail == {"unsent_defer_pending": 1, "unsent_defer_max": 4,
                          "unsent_defer_limit": semantic_unsent_defers.LIMIT,
                          "handover_refused_pending": 0}

        def failing(_read):
            raise RuntimeError("observation_limit")
        assert semantic_unsent_defers.health_detail(db.db, failing)["unsent_defer_pending"] is None
    finally:
        db.close()


def test_a_retry_that_clears_the_run_keeps_its_run_metric_bound(tmp_path):
    db = _seeded_job(tmp_path)
    try:
        _apply(db, "deferred", True)
        row = _row_of(db)
        token = runtime.JobToken.from_row(row)
        metric = semantic_drain_accounting._job_metric(
            dict(row), token, "backlog", "retry", 0.0, 0.0, 0.0, 0.0, 0, {}, None,
            diagnostics={"code": "llm_unreachable", "summary_validation_error": None,
                         "loops_rejected": 0})
        _apply(db, "retry", False)
        after = runtime.parse_payload(_row_of(db))
        assert semantic_unsent_defers.PAYLOAD_KEY not in after
        # before the change the metric kept the digest of the payload with the
        # run, so the failure it records no longer matched the stored job
        assert metric["payload_digest"] == semantic_unsent_defers.binding_digest(after)
    finally:
        db.close()
