"""Notification-free reprocess jobs stay selectable but come after every
other due semantic job (owner decision 2026-11-13), in every lane.

Synthetic fixtures and temp DB only."""
import json
import time

import pytest

import semantic_due_selection
from inference_version import CURRENT_VERSION, VERSION_KEY
from semantic_testkit import _ledger, _message, _patient

REPROCESS = {"reprocess_only": True, "notification_free": True}


@pytest.fixture
def jobs_db(tmp_path):
    db = _ledger(tmp_path)
    _patient(db)
    _patient(db, pid=2)
    # patient 2 is the more recently active one
    older, newer = _message(1), _message(2, pid=2)
    older.posted_at, newer.posted_at = '2026-01-01T00:00:00+09:00', '2026-10-01T00:00:00+09:00'
    db.save_messages([older], project_id=1)
    db.save_messages([newer], project_id=2)
    yield db
    db.close()


def _job(db, mid, pid=1, age=10, attempts=0, **flags):
    now = time.time() - age
    payload = {VERSION_KEY: CURRENT_VERSION, "targets": [mid],
               "generation": f"g{mid}", **flags}
    with db.db:
        return db.db.execute(
            "INSERT INTO fetch_jobs(kind,project_id,message_id,parent_id,"
            "payload,state,attempts,next_try,created_at,updated_at)"
            " VALUES('semantic',?,?,NULL,?,'pending',?,?,?,?)",
            (pid, mid, json.dumps(payload, sort_keys=True), attempts, now, now, now)).lastrowid


def _order(db, lane='backlog', prioritize=False, yield_to_extraction=False):
    due = semantic_due_selection._select_due_class(
        db, lane, ('semantic',), False, 8, {}, False, prioritize_patients=prioritize,
        yield_to_extraction=yield_to_extraction)[0]
    return [row['job_id'] for row in due]


@pytest.mark.parametrize('prioritize', [False, True])
def test_reprocess_follows_other_backlog_work(jobs_db, prioritize):
    # lowest job_id on the most active patient: first under the old order
    reprocess = _job(jobs_db, 100, pid=2, **REPROCESS)
    history = _job(jobs_db, 101, notification_free=True)
    arrival = _job(jobs_db, 102, eligible=True)
    order = _order(jobs_db, prioritize=prioritize)
    assert set(order) == {reprocess, history, arrival}
    assert order[-1] == reprocess


def test_unattempted_reprocess_precedes_already_served_reprocess(jobs_db):
    served_summary_only = _job(jobs_db, 100, attempts=1, **REPROCESS)
    fresh_facts_needed = _job(jobs_db, 101, attempts=0, **REPROCESS)
    assert _order(jobs_db) == [fresh_facts_needed, served_summary_only]


def test_unreadable_payload_is_not_buried_behind_reprocess(jobs_db):
    reprocess = _job(jobs_db, 100, **REPROCESS)
    with jobs_db.db:
        bad = jobs_db.db.execute(
            "INSERT INTO fetch_jobs(kind,project_id,message_id,parent_id,payload,state,"
            "attempts,next_try,created_at,updated_at) VALUES('semantic',1,150,NULL,"
            "'not json','pending',0,0,0,0)").lastrowid
    assert _order(jobs_db) == [bad, reprocess]


def test_archive_turn_does_not_serve_reprocess_first(jobs_db):
    with jobs_db.db:
        jobs_db.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=2")
    archived_reprocess = _job(jobs_db, 100, pid=2, **REPROCESS)
    active_history = _job(jobs_db, 101, notification_free=True)
    # the archive turn alternates; neither turn puts the reprocess row first
    for _ in range(2):
        due = semantic_due_selection._select_due(jobs_db, 'backlog', ('semantic',), False, 1, {})[0]
        assert due[0]['job_id'] == active_history
    with jobs_db.db:
        jobs_db.db.execute("UPDATE fetch_jobs SET state='done' WHERE job_id=?", (active_history,))
    due = semantic_due_selection._select_due(jobs_db, 'backlog', ('semantic',), False, 1, {})[0]
    assert due[0]['job_id'] == archived_reprocess


def test_realtime_serves_newer_reprocess_seed_after_arrival(jobs_db):
    # an old arrival job keeps eligible=True after a reprocess merge
    arrival = _job(jobs_db, 100, age=20, eligible=True)
    reprocess = _job(jobs_db, 101, age=5, eligible=True, **REPROCESS)
    assert _order(jobs_db, lane='realtime') == [arrival, reprocess]


HISTORY = {"notification_free": True,
           "origin": {"source": "initial_history", "notification_free": True}}


def _first_day_queue(db):
    """Initial-history and reprocess jobs ahead of a notifiable arrival and plain backfill."""
    history = _job(db, 100, **HISTORY)
    reprocess = _job(db, 101, **REPROCESS)
    arrival = _job(db, 102, eligible=True)
    backfill = _job(db, 103)
    with db.db:
        bad = db.db.execute(
            "INSERT INTO fetch_jobs(kind,project_id,message_id,parent_id,payload,state,"
            "attempts,next_try,created_at,updated_at) VALUES('semantic',1,150,NULL,"
            "'not json','pending',0,0,0,0)").lastrowid
    return history, reprocess, arrival, backfill, bad


@pytest.mark.parametrize('prioritize', [False, True])
def test_notification_free_jobs_wait_while_extraction_can_select(jobs_db, prioritize):
    """C-8 option A: while the lane's extraction can still select work, notification-free
    semantic jobs (initial history and reprocess rows alike) leave the local slot to it;
    the notifiable arrival, plain backfill and an unreadable payload keep their places."""
    history, reprocess, arrival, backfill, bad = _first_day_queue(jobs_db)
    legacy = _order(jobs_db, prioritize=prioritize)
    assert set(legacy) == {history, reprocess, arrival, backfill, bad}
    assert legacy[-1] == reprocess
    waiting = _order(jobs_db, prioritize=prioritize, yield_to_extraction=True)
    assert waiting == [job for job in legacy if job not in (history, reprocess)]


def test_without_waiting_extraction_history_keeps_its_place(jobs_db):
    """A drained extraction queue (production after day one) keeps the existing order:
    initial history ahead of later plain backfill, reprocess still last."""
    history, reprocess, arrival, backfill, bad = _first_day_queue(jobs_db)
    order = _order(jobs_db, yield_to_extraction=False)
    assert order.index(history) < order.index(backfill)
    assert order[-1] == reprocess


def test_one_slot_resident_pass_skips_history_only_while_extraction_waits(jobs_db):
    """The resident drains one job after each extraction: a history job first in line no
    longer takes that slot while extraction waits, and does again once it is drained.
    The resident lane returns extra candidates and run_due serves only the head of them,
    so the head is what decides who takes the one slot."""
    history = _job(jobs_db, 100, **HISTORY)
    # A reprocess row never takes the slot ahead of the waiting history job (owner 2026-11-13),
    # including one re-seeded over an earlier arrival job that kept its eligible ordering flag.
    _job(jobs_db, 104, **REPROCESS)
    _job(jobs_db, 105, eligible=True, **REPROCESS)

    def first(waiting):
        due = semantic_due_selection._select_due(
            jobs_db, 'backlog', ('semantic',), False, 1, {}, prioritize_patients=True,
            yield_to_extraction=waiting)[0]
        return [row['job_id'] for row in due]

    assert first(True) == []
    assert first(False)[:1] == [history]
    arrival = _job(jobs_db, 101, eligible=True)
    assert first(True)[:1] == [arrival]


@pytest.mark.parametrize('waiting', [True, False])
def test_resident_drain_hands_the_extraction_wait_to_selection(jobs_db, monkeypatch, waiting):
    """The resident's one-job backlog drain (run_due) passes the wait down to selection."""
    import semantic_drain
    import semantic_runtime as runtime
    from semantic_testkit import _FakeJev, _cfg
    history = _job(jobs_db, 100, **HISTORY)
    arrival = _job(jobs_db, 101, eligible=True)
    served = []

    def process(db, scfg, job, jev_client, llm_fn, deadline, **kw):
        served.append(job['job_id'])
        assert runtime.transition(db, runtime.JobToken.from_row(job), 'done')
        return 'done'

    monkeypatch.setattr(semantic_drain, '_process_job', process)
    semantic_drain.run_due(jobs_db, _cfg('shadow'), {"errors": []}, time.monotonic() + 300,
                           jev_client=_FakeJev(), llm_fn=lambda prompt: '{}', lane='backlog',
                           max_jobs=1, prioritize_patients=True, yield_to_extraction=waiting)
    assert served == ([arrival] if waiting else [history])
