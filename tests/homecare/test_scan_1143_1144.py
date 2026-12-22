"""Synthetic regression tests for issue #1143 (midnight-split site clock) and #1144 (unreadable notification holds)."""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import homecare_notifications
import homecare_tasks
import ledger
import local_chat_homecare as hc
import local_chat_notifications

import homecare_testkit as kit


@pytest.fixture
def db(tmp_path):
    connection = kit.connect(tmp_path / "homecare.db")
    yield connection
    connection.close()


def _tenant(db):
    admin = kit.first_staff(db)["staff_id"]
    member = kit.staff(db, admin)["staff_id"]
    return admin, member


def _alert_server(data_dir, live_ledger, snapshot=None):
    return SimpleNamespace(
        live_ledger=live_ledger,
        snapshot=snapshot,
        homecare=data_dir / "homecare.db",
        status_path=data_dir / "local_chat_status.json",
    )


def _published_snapshot(data_dir):
    """The snapshot path of an installation that has published before; the copy itself is gone."""
    views = data_dir / "views"
    views.mkdir()
    (views / hc.PUBLISH_MARKER).write_text(json.dumps({"sig": {}, "published_at": 1_797_000_000.0}), encoding="utf-8")
    return views / "ledger.db"


def _empty_data_dir(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    return data_dir


def test_overdue_time_task_is_overdue_at_the_first_sync_after_midnight(db):
    """#1143: just after midnight the day has already turned, so a task with a due time on the
    previous day is overdue from the very first sync of the new day. The pre-fix split clock
    (yesterday's date paired with 00:00) compared 23:30 < 00:00 inside the wrong day and missed it."""
    admin, _member = _tenant(db)
    task = homecare_tasks.create(db, {
        "title": "合成の夜半タスク", "assignee_staff_id": admin,
        "due_date": "2026-12-20", "due_time": "23:30",
    }, actor=admin)
    with patch.object(homecare_tasks, "_site_observation", return_value=("2026-12-21", "00:00")):
        assert homecare_notifications.sync_overdue_tasks(db) == 1
    rows = db.execute(
        "SELECT recipient_staff_id, dedupe_key FROM staff_notifications WHERE category='task_overdue'").fetchall()
    assert [(row["recipient_staff_id"], row["dedupe_key"]) for row in rows] == [
        (admin, f"task_overdue:{task['task_id']}:2026-12-21")]


def test_overdue_alert_is_not_emitted_twice_within_the_new_day(db):
    """#1143: the dedupe key's date is the same single-observation date as the overdue judgment,
    so repeated syncs across the first minutes of the new day emit one alert per recipient, not two."""
    admin, _member = _tenant(db)
    task = homecare_tasks.create(db, {
        "title": "合成の夜半タスク", "assignee_staff_id": admin,
        "due_date": "2026-12-20", "due_time": "23:30",
    }, actor=admin)
    for clock in ("00:00", "00:01", "00:30", "09:15"):
        with patch.object(homecare_tasks, "_site_observation", return_value=("2026-12-21", clock)):
            expected = 1 if clock == "00:00" else 0
            assert homecare_notifications.sync_overdue_tasks(db) == expected
    rows = db.execute(
        "SELECT dedupe_key FROM staff_notifications WHERE category='task_overdue'").fetchall()
    assert [row["dedupe_key"] for row in rows] == [f"task_overdue:{task['task_id']}:2026-12-21"]
    # The next day is a new per-day alert by design, keyed with that day's single-observation date.
    with patch.object(homecare_tasks, "_site_observation", return_value=("2026-12-22", "00:00")):
        assert homecare_notifications.sync_overdue_tasks(db) == 1
    keys = sorted(row["dedupe_key"] for row in db.execute(
        "SELECT dedupe_key FROM staff_notifications WHERE category='task_overdue'"))
    assert keys == [f"task_overdue:{task['task_id']}:2026-12-21", f"task_overdue:{task['task_id']}:2026-12-22"]


def test_site_reference_reads_the_clock_once_for_the_missing_half():
    """#1143: explicit overrides still win, but whichever half is missing comes from one observation."""
    with patch.object(homecare_tasks, "_site_observation", return_value=("2026-12-21", "00:00")) as probe:
        assert homecare_tasks.site_reference() == ("2026-12-21", "00:00")
        assert probe.call_count == 1
    with patch.object(homecare_tasks, "_site_observation", return_value=("2026-12-21", "00:00")):
        assert homecare_tasks.site_reference(today="2026-12-20") == ("2026-12-20", "00:00")
        assert homecare_tasks.site_reference(now_hhmm="12:00") == ("2026-12-21", "12:00")
    assert homecare_tasks.site_reference(today="2026-12-20", now_hhmm="12:00") == ("2026-12-20", "12:00")


def _live_ledger(tmp_path):
    live = tmp_path / "data" / "ledger.db"
    live.parent.mkdir(exist_ok=True)
    store = ledger.Ledger(str(live))
    store.close()
    return live


def test_holds_unreadable_alert_when_the_live_ledger_cannot_be_opened(db, tmp_path):
    """#1144: a configured but unreachable live ledger is not 'no holds' — exactly one distinct alert."""
    data_dir = _empty_data_dir(tmp_path)
    server = _alert_server(data_dir, data_dir / "missing" / "ledger.db", _published_snapshot(data_dir))
    alerts = local_chat_notifications.collect_system_alerts(server)
    codes = [alert["code"] for alert in alerts]
    assert codes == ["notification_holds_unreadable"]
    [alert] = alerts
    assert alert["severity"] == "important"
    assert "送信結果が不明な通知の確認ができませんでした" in alert["title"]
    # No path, exception text or count leaks into the alert.
    assert str(data_dir) not in alert["title"] + alert["summary"]
    assert "ledger.db" not in alert["title"] + alert["summary"]


def test_only_the_time_before_the_first_collection_has_no_holds_to_check(tmp_path):
    """No ledger and no publish yet is a new installation; the same missing ledger after a publish,
    or a dangling link in its place, is a fault."""
    data_dir = _empty_data_dir(tmp_path)
    live = data_dir / "ledger.db"
    server = _alert_server(data_dir, live, data_dir / "views" / "ledger.db")
    assert local_chat_notifications.collect_system_alerts(server) == []
    live.symlink_to(data_dir / "gone.db")
    assert [alert["code"] for alert in local_chat_notifications.collect_system_alerts(server)] == [
        "notification_holds_unreadable"]
    live.unlink()
    assert _published_snapshot(data_dir) == server.snapshot
    assert [alert["code"] for alert in local_chat_notifications.collect_system_alerts(server)] == [
        "notification_holds_unreadable"]


def test_holds_unreadable_alert_when_the_live_ledger_read_fails(db, tmp_path):
    """#1144: a readable file that is not the ledger schema fails the bounded read the same way."""
    data_dir = _empty_data_dir(tmp_path)
    broken = data_dir / "ledger.db"
    conn = sqlite3.connect(broken)
    conn.execute("CREATE TABLE unrelated(x)")
    conn.commit()
    conn.close()
    server = _alert_server(data_dir, broken)
    codes = [alert["code"] for alert in local_chat_notifications.collect_system_alerts(server)]
    assert codes == ["notification_holds_unreadable"]


def test_no_holds_alert_at_all_when_the_ledger_is_readable_and_empty(db, tmp_path):
    """#1144: a successful read with zero holds emits neither the holds nor the unreadable alert."""
    data_dir = _empty_data_dir(tmp_path)
    live = _live_ledger(tmp_path)
    server = _alert_server(data_dir, live)
    codes = [alert["code"] for alert in local_chat_notifications.collect_system_alerts(server)]
    assert "notification_holds" not in codes
    assert "notification_holds_unreadable" not in codes


def test_held_rows_emit_only_the_holds_alert(db, tmp_path):
    """#1144: a readable ledger with a held row keeps the original counting alert, never the unreadable one."""
    data_dir = _empty_data_dir(tmp_path)
    live = _live_ledger(tmp_path)
    store = ledger.Ledger(str(live))
    event_id = store.outbox_add("run_failed", None, {"code": "synthetic_crash"})
    progress = {"sending": {"chunk": 0}, "fingerprint": "synthetic-fp",
                "sent": {"chunk": 0}, "hold_reason": "send_outcome_unknown"}
    store.db.execute(
        "UPDATE notify_outbox SET state='failed',next_try=NULL,route='text',progress=?,attempts=2 "
        "WHERE event_id=?", (json.dumps(progress), event_id))
    store.db.commit()
    store.close()
    server = _alert_server(data_dir, live)
    alerts = local_chat_notifications.collect_system_alerts(server)
    codes = [alert["code"] for alert in alerts]
    assert codes == ["notification_holds"]
    assert "1 件" in alerts[0]["title"]


def test_unreadable_alert_dedupes_and_never_supersedes_a_holds_alert(db, tmp_path):
    """#1144: the unreadable alert dedupes per day like the others, and nothing in the sync marks a
    previous holds or unreadable notification resolved — they stay listed until a person acts."""
    admin, member = _tenant(db)
    data_dir = _empty_data_dir(tmp_path)
    server = _alert_server(data_dir, data_dir / "missing" / "ledger.db", _published_snapshot(data_dir))
    now = 1_800_000_100.0
    assert local_chat_notifications.sync_system_alerts(db, server, now=now) == 1
    assert local_chat_notifications.sync_system_alerts(db, server, now=now + 60) == 0
    items = homecare_notifications.listing(db, actor=admin, category="system_alert")["items"]
    assert [item["title"] for item in items] == ["【システム】送信結果が不明な通知の確認ができませんでした"]
    assert homecare_notifications.listing(db, actor=member, category="system_alert")["items"] == []
    # A later sync that finds nothing (the server lost its ledger path) emits nothing,
    # and the earlier notification is still there, unread and undismissed.
    server_without_ledger = SimpleNamespace(
        live_ledger=None, homecare=data_dir / "homecare.db",
        status_path=data_dir / "local_chat_status.json")
    assert local_chat_notifications.sync_system_alerts(db, server_without_ledger, now=now + 120) == 0
    row = db.execute(
        "SELECT read_at, dismissed_at FROM staff_notifications WHERE category='system_alert'").fetchone()
    assert (row["read_at"], row["dismissed_at"]) == (None, None)
