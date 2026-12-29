"""Synthetic WAL regressions for the daily unassigned-task notification poll."""
from contextlib import closing, nullcontext
from datetime import datetime
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_duties as duties
import homecare_notifications as notices
import homecare_records as records
import homecare_store as store
import homecare_tasks as tasks
import local_chat_homecare as local
from homecare_notification_testkit import REGISTRY, _saved, _setup_tenant


DAY = "2026-12-30"
NEXT_DAY = "2026-12-31"
NOW = datetime.fromisoformat(f"{DAY}T23:59:51+09:00").timestamp()


@pytest.fixture
def team(db, monkeypatch):
    # Create at the due minute, before the timer can find any overdue task.
    monkeypatch.setattr(tasks, "_site_observation", lambda: (DAY, "23:58"))
    monkeypatch.setattr(tasks, "time", SimpleNamespace(time=lambda: NOW))
    admin, first, second, _ = _setup_tenant(db)
    return admin, first, second


def _task(db, creator):
    return tasks.create(db, {"title": "合成の確認", "due_date": DAY, "due_time": "23:58"},
                        actor=creator)["task_id"]


def _keys(db):
    return [tuple(row) for row in db.execute(
        "SELECT recipient_staff_id, dedupe_key FROM staff_notifications "
        "WHERE category='task_overdue' ORDER BY notification_id")]


def _sync(db):
    return notices.sync_overdue_tasks(db, today=DAY, now_hhmm="23:59")


def test_only_missing_recipients_need_a_writer_or_an_insert(db, tmp_path, team):
    admin, first, second = team
    for person, start in ((first, 1200), (first, 1300), (second, 1200)):
        duties.create(db, person, start, 480, actor=admin)
    _saved(notices.update_prefs_tx, db, {"task_overdue": False}, actor=second)
    tid = _task(db, admin)
    key = f"task_overdue:{tid}:{DAY}"
    assert tasks.sync_overdue_unassigned(db) == 0
    assert tasks.sync_overdue_unassigned(db, today=DAY, now_hhmm="23:59") == 2
    assert _keys(db) == [(first, key), (admin, key)]  # Duty order, then the creator.
    ids = dict(db.execute("SELECT recipient_staff_id, notification_id FROM staff_notifications"))
    notices.dismiss(db, ids[first], actor=first)
    notices.mark_read(db, [ids[admin]], actor=admin)
    saved = db.execute("SELECT * FROM staff_notifications ORDER BY notification_id").fetchall()

    db.execute("PRAGMA busy_timeout=0")
    with closing(store.connect(tmp_path / "homecare.db", REGISTRY.modules)) as writer:
        with store.transaction(writer):
            assert _sync(db) == 0
        _saved(notices.update_prefs_tx, db, {"task_overdue": True}, actor=second)
        with store.transaction(writer), pytest.raises(sqlite3.OperationalError) as busy:
            _sync(db)
        assert busy.value.sqlite_errorname == "SQLITE_BUSY"
    assert not db.in_transaction

    statements = []
    db.set_trace_callback(statements.append)
    try:
        assert _sync(db) == 1
    finally:
        db.set_trace_callback(None)
    assert sum(sql.lstrip().upper().startswith("INSERT") for sql in statements) == 1
    assert _keys(db) == [(first, key), (admin, key), (second, key)]
    assert db.execute("SELECT * FROM staff_notifications ORDER BY notification_id").fetchall()[:2] == saved
    assert _sync(db) == 0


@pytest.mark.parametrize("change", ["retire", "start", "enable"])
def test_one_read_snapshot_distinguishes_a_handoff_from_a_new_recipient_at_midnight(
        db, tmp_path, team, monkeypatch, change):
    admin, duty, creator = team
    if change != "start":
        duties.create(db, duty, 1200, 480, actor=admin)
    initial = admin if change == "start" else duty
    recipient = admin if change == "retire" else duty
    _saved(notices.update_prefs_tx, db, {"task_overdue": False}, actor=initial)
    tid = _task(db, creator)
    key = f"task_overdue:{tid}:{DAY}"
    assert _sync(db) == 1 and _keys(db) == [(creator, key)]
    if change != "enable":
        _saved(notices.update_prefs_tx, db, {"task_overdue": True}, actor=initial)

    path = tmp_path / "homecare.db"
    lookup = notices.current_duty_staff_ids
    changed = False

    def switch_after_lookup(conn, now=None):
        nonlocal changed
        before = lookup(conn, now=now)
        if conn is db and not changed:
            changed = True
            assert before == ([] if change == "start" else [duty])
            if change == "start":  # Between the empty duty lookup and the admin lookup.
                with store.transaction(writer):
                    duties.create(writer, duty, 1200, 480, actor=admin)
                    notices.update_prefs_tx(writer, {"task_overdue": False}, actor=admin)
            elif change == "retire":
                summary = records.staff_offboarding_summary(writer, duty, registry=REGISTRY)
                records.update(writer, "staff", duty, {
                    "active": False, "end_duties": True, "expected_offboarding": summary,
                }, expected_version=1, actor=admin, registry=REGISTRY)
            else:
                _saved(notices.update_prefs_tx, writer, {"task_overdue": True}, actor=duty)
        return before

    monkeypatch.setattr(notices, "current_duty_staff_ids", switch_after_lookup)
    monkeypatch.setattr(local, "_SYNC_MEMO", {})
    monkeypatch.setattr(local, "_maybe_prune_notifications", lambda *_: None)
    expected = [(creator, key)]
    if change != "enable":  # A recipient existed on both sides of the handoff.
        expected.append((recipient, key))
    with closing(store.connect(path, REGISTRY.modules)) as writer:
        for elapsed in (0, 1, 20):
            clock = SimpleNamespace(time=lambda: NOW + elapsed, monotonic=lambda: 200 + elapsed)
            monkeypatch.setattr(local, "time", clock)
            monkeypatch.setattr(tasks, "time", clock)
            site = (DAY, "23:59") if elapsed < 20 else (NEXT_DAY, "00:00")
            monkeypatch.setattr(tasks, "_site_observation", lambda: site)
            local.sync_notifications(db, None, None, homecare_path=path)
            if elapsed == 20:
                expected.extend((sid, f"task_overdue:{tid}:{NEXT_DAY}")
                                for sid in (creator, recipient))
            assert changed and not db.in_transaction
            assert next(iter(local._SYNC_MEMO.values()))["overdue_at"] == (220 if elapsed == 20 else 200)
            assert _keys(db) == expected


def test_writer_rechecks_both_duty_and_assignment_after_the_probe(db, tmp_path, team, monkeypatch):
    admin, first, replacement = team
    shift = duties.create(db, first, 1200, 480, actor=admin)
    assigned, pending = _task(db, admin), _task(db, admin)

    def handoff_then_lock(conn):
        assert not conn.in_transaction
        with store.transaction(writer):
            duties.end(writer, shift["duty_id"], actor=admin)
            duties.create(writer, replacement, 1200, 480, actor=admin)
            tasks.update_tx(writer, assigned, {"version": 1, "assignee_staff_id": first}, actor=admin)
        return store.transaction(conn)

    with closing(store.connect(tmp_path / "homecare.db", REGISTRY.modules)) as writer:
        monkeypatch.setattr(tasks, "transaction", handoff_then_lock)
        assert tasks.sync_overdue_unassigned(db, today=DAY, now_hhmm="23:59") == 2
    assert _keys(db) == [(sid, f"task_overdue:{pending}:{DAY}") for sid in (replacement, admin)]


@pytest.mark.parametrize("outer", [False, True])
def test_failure_rolls_back_the_owning_transaction_and_retry_fills_only_gaps(db, team, outer):
    creator, first, second = team
    for person in (first, second):
        duties.create(db, person, 1200, 480, actor=creator)
    tid = _task(db, creator)
    key = f"task_overdue:{tid}:{DAY}"
    db.execute(f"""CREATE TEMP TRIGGER fail_second BEFORE INSERT ON staff_notifications
                   WHEN NEW.recipient_staff_id={second} BEGIN SELECT RAISE(ABORT,'synthetic failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic failure"):
        with store.transaction(db) if outer else nullcontext():
            _sync(db)
    assert not db.in_transaction
    # Without an enclosing transaction the creator's earlier notification has already committed.
    assert _keys(db) == ([] if outer else [(creator, key)])
    db.execute("DROP TRIGGER fail_second")
    assert _sync(db) == (3 if outer else 2)
    assert _keys(db) == [(sid, key) for sid in (creator, first, second)]
    assert _sync(db) == 0
