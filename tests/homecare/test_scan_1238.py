"""Synthetic regression tests for issue #1238 (periodic sync failures must stay visible and be retried)."""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import homecare_notifications
import local_chat_homecare

import homecare_testkit as kit


@pytest.fixture
def db(tmp_path):
    connection = kit.connect(tmp_path / "homecare.db")
    yield connection
    connection.close()


@pytest.fixture(autouse=True)
def _clean_sync_memo():
    local_chat_homecare._SYNC_MEMO.clear()
    yield
    local_chat_homecare._SYNC_MEMO.clear()


def _stderr_lines(capsys):
    return [json.loads(line) for line in capsys.readouterr().err.strip().splitlines() if line.strip()]


def test_a_failed_overdue_sync_is_logged_with_fixed_codes_and_retried(db, tmp_path, capsys):
    """#1238: before the fix the exception was swallowed by pass and overdue_at was still stamped,
    so a continuously failing sync stayed invisible and unretried. The failure must reach the agent
    log as one JSON line with fixed codes, and the next poll must try again."""
    path = tmp_path / "homecare.db"
    calls = []

    def failing(connection):
        calls.append(1)
        raise sqlite3.Error("synthetic failure")

    with patch.object(homecare_notifications, "sync_overdue_tasks", failing), \
            patch.object(local_chat_homecare, "_maybe_prune_notifications", lambda *a, **k: None):
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)

    assert len(calls) == 2, "the failed step must be retried on the very next poll"
    events = _stderr_lines(capsys)
    assert events and events[0]["event"] == "local_chat_sync_error"
    assert events[0]["item"] == "overdue_tasks"
    assert events[0]["error"] == "Error"
    assert str(tmp_path) not in json.dumps(events), "the log line must never carry paths"


def test_a_successful_sync_is_not_retried_within_twenty_seconds(db, tmp_path, capsys):
    path = tmp_path / "homecare.db"
    calls = []
    with patch.object(homecare_notifications, "sync_overdue_tasks", lambda connection: calls.append(1) or 0), \
            patch.object(local_chat_homecare, "_maybe_prune_notifications", lambda *a, **k: None):
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)
    assert len(calls) == 1, "the 20 second throttle must hold when nothing failed"
    assert _stderr_lines(capsys) == []


def test_a_failed_system_alert_sync_is_logged_and_retried(db, tmp_path, capsys):
    path = tmp_path / "homecare.db"
    server = SimpleNamespace()
    calls = []

    def failing(connection, srv, *, now):
        calls.append(1)
        raise sqlite3.Error("synthetic failure")

    import local_chat_notifications
    # time.monotonic is the machine's uptime: on a fresh runner (< 60 seconds) the system-alert
    # gate never opens once the memo exists, so the clock must be pinned above the interval.
    with patch.object(homecare_notifications, "sync_overdue_tasks", lambda connection: 0), \
            patch.object(local_chat_homecare, "_maybe_prune_notifications", lambda *a, **k: None), \
            patch.object(local_chat_notifications, "sync_system_alerts", failing), \
            patch("time.monotonic", return_value=100_000.0):
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path, server=server)
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path, server=server)

    assert len(calls) == 2
    items = [event["item"] for event in _stderr_lines(capsys)]
    assert "system_alerts" in items


def test_the_error_log_is_throttled_per_item(db, tmp_path, capsys):
    """A persistent failure stays visible without flooding the agent log: once the memo entry
    exists, the same item logs at most one line per 20 seconds while every poll still retries."""
    path = tmp_path / "homecare.db"
    with patch.object(homecare_notifications, "sync_overdue_tasks", lambda connection: 0), \
            patch.object(local_chat_homecare, "_maybe_prune_notifications", lambda *a, **k: None):
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)
    capsys.readouterr()
    # Reopen the 20 second gate directly: the successful run stamped overdue_at, which would
    # otherwise keep the block out for 20 seconds and never exercise the failures at all.
    memo = next(iter(local_chat_homecare._SYNC_MEMO.values()))
    memo["overdue_at"] = 0.0

    def failing(connection):
        raise sqlite3.Error("synthetic failure")

    with patch.object(homecare_notifications, "sync_overdue_tasks", failing), \
            patch.object(local_chat_homecare, "_maybe_prune_notifications", lambda *a, **k: None):
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)

    events = [event for event in _stderr_lines(capsys) if event["item"] == "overdue_tasks"]
    assert len(events) == 1, "repeated failures inside 20 seconds must log once per item"


def test_a_prune_failure_also_keeps_the_next_poll_retrying(db, tmp_path, capsys):
    path = tmp_path / "homecare.db"
    calls = []
    with patch.object(homecare_notifications, "sync_overdue_tasks", lambda connection: calls.append(1) or 0), \
            patch.object(local_chat_homecare, "_maybe_prune_notifications",
                         lambda *a, **k: (_ for _ in ()).throw(sqlite3.Error("synthetic failure"))):
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)
        local_chat_homecare.sync_notifications(db, None, None, homecare_path=path)
    assert len(calls) == 2, "any failed step in the block must keep the block retrying"
    items = [event["item"] for event in _stderr_lines(capsys)]
    assert "prune_notifications" in items
