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
from test_free_defer_backoff import _job, _processor, _row, _run, jobs_db as jobs_db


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
        _apply(db, "deferred", True)
        assert _count(_row_of(db)) == 1 and _row_of(db)["state"] == "pending"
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


@pytest.mark.parametrize("code,counted", [
    ("cloud_unit_unresolved", True), ("cloud_fallback_unavailable", True),
    ("cloud_superseded_local", True), ("audit_empty_unverified", False),
])
def test_drain_counts_only_member_bound_cloud_holds(jobs_db, monkeypatch, code, counted):
    held = _job(jobs_db, 100)
    _processor(monkeypatch, code=code)
    _run(jobs_db)
    assert _count(_row(jobs_db, held)) == (1 if counted else 0)


@pytest.mark.parametrize("not_sent", ["llm_unreachable", "llm_turn_busy"])
def test_drain_does_not_count_an_unavailable_local_model(jobs_db, monkeypatch, not_sent):
    held = _job(jobs_db, 100)
    _processor(monkeypatch, code="cloud_unit_unresolved", not_sent=not_sent)
    _run(jobs_db)
    assert _count(_row(jobs_db, held)) == 0


def test_health_detail_counts_pending_jobs_with_a_run(tmp_path):
    db = _seeded_job(tmp_path)
    try:
        for _ in range(4):
            _apply(db, "deferred", True)
        detail = semantic_unsent_defers.health_detail(db.db, lambda read: read(None))
        assert detail == {"unsent_defer_pending": 1, "unsent_defer_max": 4,
                          "unsent_defer_limit": semantic_unsent_defers.LIMIT}

        def failing(_read):
            raise RuntimeError("observation_limit")
        assert semantic_unsent_defers.health_detail(db.db, failing)["unsent_defer_pending"] is None
    finally:
        db.close()
