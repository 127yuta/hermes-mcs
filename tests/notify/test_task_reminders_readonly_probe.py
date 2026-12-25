"""task_reminders avoids writer locks via read-only probes when baseline exists or no reminders are due."""
from __future__ import annotations

import sqlite3

import notify_card_maintenance
from notify_testkit import CFG, _add_request, _at, _delivered_card, led

__all__ = ["led"]


def _trace_call(led, now, *, limit=notify_card_maintenance.REMINDER_LIMIT):
    stmts: list[str] = []
    led.db.set_trace_callback(stmts.append)
    try:
        sent = notify_card_maintenance.task_reminders(led, CFG, now=now, limit=limit)
    finally:
        led.db.set_trace_callback(None)
    begin_imm = sum(1 for s in stmts if s.strip().upper() == "BEGIN IMMEDIATE")
    return sent, begin_imm, stmts


def test_task_reminders_skips_write_lock_after_baseline_outside_hours(led):
    _delivered_card(led)
    assert notify_card_maintenance.task_reminders(led, CFG, now=_at("2026-09-20", 9)) == 0
    _add_request(led, title="今日の確認", due="2026-10-01")

    sent, begin_imm, stmts = _trace_call(led, _at("2026-10-01", 23))
    assert sent == 0
    assert begin_imm == 0
    assert len(stmts) == 1
    assert not led.db.in_transaction


def test_task_reminders_skips_write_lock_after_baseline_when_idle(led):
    _delivered_card(led)
    assert notify_card_maintenance.task_reminders(led, CFG, now=_at("2026-09-20", 9)) == 0

    sent, begin_imm, stmts = _trace_call(led, _at("2026-10-01", 9))
    assert sent == 0
    assert begin_imm == 0
    assert len(stmts) == 2
    assert not led.db.in_transaction

    _add_request(led, title="上限ゼロ確認", due="2026-10-01")
    sent_zero, begin_imm_zero, _ = _trace_call(led, _at("2026-10-01", 9), limit=0)
    assert sent_zero == 0
    assert begin_imm_zero == 0
    assert not led.db.in_transaction


def test_task_reminders_takes_single_write_lock_when_sending(led):
    _delivered_card(led)
    assert notify_card_maintenance.task_reminders(led, CFG, now=_at("2026-09-20", 9)) == 0
    due = _add_request(led, title="今日の確認", assignee="山田", due="2026-10-01")
    late = _add_request(led, src_mid=101, title="昨日の件", due="2026-09-30")

    sent, begin_imm, _ = _trace_call(led, _at("2026-10-01", 9))
    assert sent == 2
    assert begin_imm == 1
    assert not led.db.in_transaction
    rows = led.db.execute(
        "SELECT request_id, stage, due_date, event_id IS NOT NULL "
        "FROM notification_task_reminders ORDER BY request_id, stage"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        (0, "baseline", "2026-09-20", 0),
        (due, "due", "2026-10-01", 1),
        (late, "overdue", "2026-09-30", 1),
    ]

    # Immediately repeating the tick sees zero pending items without a write lock.
    sent2, begin_imm2, _ = _trace_call(led, _at("2026-10-01", 9, 1))
    assert sent2 == 0
    assert begin_imm2 == 0


def test_task_reminders_first_baseline_records_overdue_and_sends_due(led):
    _delivered_card(led)
    old = _add_request(led, title="古い期限切れ", due="2026-09-01")
    today = _add_request(led, src_mid=101, title="本日", due="2026-10-01")

    sent, begin_imm, _ = _trace_call(led, _at("2026-10-01", 9))
    assert sent == 1
    assert begin_imm == 2
    assert not led.db.in_transaction
    rows = led.db.execute(
        "SELECT request_id, stage, due_date, event_id IS NOT NULL "
        "FROM notification_task_reminders ORDER BY request_id, stage"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        (0, "baseline", "2026-10-01", 0),
        (old, "overdue", "2026-09-01", 0),
        (today, "due", "2026-10-01", 1),
    ]


class _RaceBeforeBeginImmediate:
    """Delegate sqlite3.Connection calls and run a hook right before BEGIN IMMEDIATE."""

    def __init__(self, db, on_begin):
        self._db = db
        self._on_begin = on_begin
        self._fired = False

    def __enter__(self):
        return self._db.__enter__()

    def __exit__(self, exc_type, exc, tb):
        return self._db.__exit__(exc_type, exc, tb)

    def execute(self, sql, *args, **kwargs):
        if not self._fired and sql.strip().upper() == "BEGIN IMMEDIATE":
            self._fired = True
            self._on_begin()
        return self._db.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_task_reminders_double_checked_baseline_handles_concurrent_writer(led, monkeypatch):
    _delivered_card(led)
    _add_request(led, title="古い期限切れ", due="2026-09-01")
    db_path = led.db.execute("PRAGMA database_list").fetchone()["file"]
    now = _at("2026-10-01", 23)

    def concurrent_baseline():
        other = sqlite3.connect(db_path)
        try:
            with other:
                other.execute(
                    "INSERT INTO notification_task_reminders VALUES(0,'baseline',?,NULL,?)",
                    ("2026-10-01", now - 1),
                )
        finally:
            other.close()

    monkeypatch.setattr(
        notify_card_maintenance,
        "connection",
        lambda _ledger: _RaceBeforeBeginImmediate(led.db, concurrent_baseline),
    )
    assert notify_card_maintenance.task_reminders(led, CFG, now=now) == 0
    rows = led.db.execute(
        "SELECT request_id, stage, due_date FROM notification_task_reminders"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(0, "baseline", "2026-10-01")]


def test_task_reminders_recheck_handles_concurrent_reminder_insert(led, monkeypatch):
    _delivered_card(led)
    assert notify_card_maintenance.task_reminders(led, CFG, now=_at("2026-09-20", 9)) == 0
    rid = _add_request(led, title="今日の確認", due="2026-10-01")
    db_path = led.db.execute("PRAGMA database_list").fetchone()["file"]
    now = _at("2026-10-01", 9)

    def concurrent_mark():
        other = sqlite3.connect(db_path)
        try:
            with other:
                other.execute(
                    "INSERT INTO notification_task_reminders"
                    "(request_id,stage,due_date,event_id,created_at) VALUES(?,?,?,?,?)",
                    (rid, "due", "2026-10-01", 999, now - 1),
                )
        finally:
            other.close()

    monkeypatch.setattr(
        notify_card_maintenance,
        "connection",
        lambda _ledger: _RaceBeforeBeginImmediate(led.db, concurrent_mark),
    )
    assert notify_card_maintenance.task_reminders(led, CFG, now=now) == 0
    outbox_count = led.db.execute(
        "SELECT COUNT(*) FROM notify_outbox WHERE kind='task_reminder'"
    ).fetchone()[0]
    assert outbox_count == 0
