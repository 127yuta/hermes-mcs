"""Synthetic: commands left queued in data/cmd_int past one drain deadline degrade health and page."""
import json
import os

import pytest

import health_alert_text
import health_report
import health_watch
from health_policy import CMD_INT_STALL_S, DEFAULT_TICK_S, RUN_GRACE_S
from ledger import Ledger

CFG = {"backup": {"enabled": False}}
NOW = 1_790_000_900
SECRET = "synthetic-patient-name"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(health_report.time, "time", lambda: NOW)
    monkeypatch.setattr(health_report, "HEALTH_FILE", str(tmp_path / "missing.json"))
    stored = Ledger(str(tmp_path / "ledger.db"))
    yield stored, tmp_path
    stored.close()


def _queue(root, name, age, body=None):
    folder = root / "cmd_int"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / name
    path.write_text(json.dumps(body or {"op": "transport_receipt", "note": SECRET}))
    os.utime(path, (NOW - age, NOW - age))
    return path


def _build(stored, errors=()):
    return health_report.build_health(stored.db, {"errors": list(errors)}, "ok", cfg=CFG)


def test_the_threshold_outlasts_one_deferred_drain():
    assert CMD_INT_STALL_S > DEFAULT_TICK_S + RUN_GRACE_S


def test_an_empty_or_missing_queue_is_ok(ledger):
    stored, root = ledger
    report = _build(stored)
    assert report["command_intake"]["state"] == "ok"
    assert report["command_intake"]["count"] == 0
    assert "cmd_int_backlog_stalled" not in report["state_reasons"]


def test_one_drain_deadline_with_a_fresh_leftover_stays_ok(ledger):
    stored, root = ledger
    _queue(root, "a.json", DEFAULT_TICK_S + RUN_GRACE_S)
    report = _build(stored, ["cmd_int_drain_deadline"])
    assert report["command_intake"]["state"] == "ok"
    assert report["command_intake"]["count"] == 1
    assert report["command_intake"]["oldest_age_s"] == DEFAULT_TICK_S + RUN_GRACE_S
    assert "cmd_int_backlog_stalled" not in report["state_reasons"]


def test_a_command_queued_past_the_threshold_degrades_health(ledger):
    stored, root = ledger
    _queue(root, "a.json", 60)
    _queue(root, "b.json", CMD_INT_STALL_S + 60)
    report = _build(stored, ["cmd_int_drain_deadline"])
    intake = report["command_intake"]
    assert intake["state"] == "stalled" and intake["count"] == 2
    assert intake["oldest_age_s"] == CMD_INT_STALL_S + 60
    assert intake["stall_after_s"] == CMD_INT_STALL_S
    assert report["overall"] == "degraded"
    assert "cmd_int_backlog_stalled" in report["state_reasons"]
    # neither a file name nor a command body reaches the report
    text = json.dumps(report)
    assert SECRET not in text and "b.json" not in text


def test_only_queued_regular_command_files_count(ledger, tmp_path):
    stored, root = ledger
    old = CMD_INT_STALL_S + 600
    _queue(root, "bad.json.invalid", old)       # quarantined: reported elsewhere
    _queue(root, ".drain-cursor", old)          # the drain's scheduling hint
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    os.utime(outside, (NOW - old, NOW - old))
    (root / "cmd_int" / "link.json").symlink_to(outside)
    report = _build(stored)
    assert report["command_intake"]["state"] == "ok"
    assert report["command_intake"]["count"] == 0


def test_a_future_mtime_reads_as_new(ledger):
    stored, root = ledger
    _queue(root, "a.json", -3600)
    intake = _build(stored)["command_intake"]
    assert intake["state"] == "ok" and intake["oldest_age_s"] == 0


def test_a_cut_short_scan_is_unknown_unless_what_it_saw_already_proves_the_stall(ledger, monkeypatch):
    stored, root = ledger
    _queue(root, "a.json", 60)
    _queue(root, "b.json", 120)
    folder = str(root / "cmd_int")
    monkeypatch.setattr(health_report, "QUARANTINE_SCAN_MAX", 1)
    intake = health_report.command_intake_backlog(folder, NOW, 5.0)
    assert intake["state"] == "unknown"
    assert intake["count"] is None and intake["oldest_age_s"] is None
    for name in ("a.json", "b.json"):
        os.utime(root / "cmd_int" / name, (NOW - CMD_INT_STALL_S - 60,) * 2)
    intake = health_report.command_intake_backlog(folder, NOW, 5.0)
    assert intake["state"] == "stalled" and intake["count"] is None
    assert intake["oldest_age_s"] == CMD_INT_STALL_S + 60


def test_an_exhausted_health_window_reads_as_unknown(ledger, monkeypatch):
    stored, root = ledger
    _queue(root, "a.json", 60)
    ticks = [0.0]

    def monotonic():                      # each read advances the clock 1s
        ticks[0] += 1.0
        return ticks[0]

    monkeypatch.setattr(health_report.time, "monotonic", monotonic)
    intake = health_report.command_intake_backlog(str(root / "cmd_int"), NOW, 0.0)
    assert intake["state"] == "unknown"


def test_a_symlinked_queue_is_never_followed(ledger, tmp_path):
    stored, root = ledger
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "a.json").write_text("{}")
    os.utime(outside / "a.json", (NOW - CMD_INT_STALL_S - 60,) * 2)
    link = tmp_path / "spool"
    link.symlink_to(outside, target_is_directory=True)
    intake = health_report.command_intake_backlog(str(link), NOW, 5.0)
    assert intake["state"] == "unknown"


def test_an_unreadable_queue_is_warned_about_without_changing_the_verdict(ledger, tmp_path):
    stored, root = ledger
    baseline = _build(stored)
    assert "cmd_int_backlog_unknown" not in baseline["warnings"]
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (root / "cmd_int").symlink_to(outside, target_is_directory=True)   # never followed
    report = _build(stored)
    assert report["command_intake"]["state"] == "unknown"
    assert report["warnings"].count("cmd_int_backlog_unknown") == 1
    assert (report["overall"], report["state_reasons"]) == (baseline["overall"], baseline["state_reasons"])


def test_a_proven_stall_is_not_also_reported_as_unknown(ledger):
    stored, root = ledger
    _queue(root, "a.json", CMD_INT_STALL_S + 60)
    report = _build(stored)
    assert report["command_intake"]["state"] == "stalled"
    assert "cmd_int_backlog_unknown" not in report["warnings"]


def test_the_watcher_pages_at_once_with_the_oldest_age_and_count(ledger):
    stored, root = ledger
    _queue(root, "a.json", CMD_INT_STALL_S + 600)
    health = root / "health.json"
    health.write_text(json.dumps(_build(stored, ["cmd_int_drain_deadline"])))
    report = health_watch.classify_health(str(health), now=NOW, deadline_s=900)
    assert report["status"] == "degraded"
    assert "cmd_int_backlog_stalled" in report["state_reasons"]
    assert "cmd_int_backlog_stalled" not in health_watch.TRANSIENT_REASONS
    assert report["cmd_int_oldest_age_s"] == CMD_INT_STALL_S + 600
    assert report["cmd_int_count"] == 1
    text = "\n".join(health_alert_text._alert_lines({**report, "alert": True, "disk_alert": False}))
    meaning, action = health_alert_text._REASON_JA["cmd_int_backlog_stalled"]
    assert meaning + f"（最古 {(CMD_INT_STALL_S + 600) // 60}分／1件）" in text
    assert "操作の取込みに遅れや不具合があります" in text and "原因未分類" not in text
    assert SECRET not in text
