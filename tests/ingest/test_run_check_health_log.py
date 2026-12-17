"""The printed tick result keeps the full health copy only on a status change or per interval."""
import json
import os

import health_report
import run_check


def _health(reasons=("notification_held",), cards=1):
    # synthetic: only codes and counts, the per-card detail changes every tick
    return {"overall": "degraded", "action": "none", "state_reasons": list(reasons),
            "warnings": [], "collection": "complete", "run_status": "ok",
            "at": 1000.0 + cards, "cards": {"pending": cards, "detail": "x" * 2000}}


def _printed(health, now):
    return run_check._loggable_result({"run_id": 1, "errors": [], "health": health}, now=now)


def test_unchanged_status_prints_summary_until_the_interval(tmp_path, monkeypatch):
    monkeypatch.setattr(health_report, "HEALTH_FILE", str(tmp_path / "health.json"))
    first = _printed(_health(cards=1), 10_000.0)
    assert first["health"]["cards"]["pending"] == 1
    assert first["health_log"]["full"] is True and first["health_log"]["changed"] is True

    # Fails without the fix: every tick printed the whole health record.
    second = _printed(_health(cards=2), 10_300.0)
    assert "health" not in second
    assert second["health_log"]["full"] is False and second["health_log"]["changed"] is False
    assert second["health_log"]["digest"] == first["health_log"]["digest"]
    assert second["health_log"]["state_reasons"] == ["notification_held"]
    assert len(json.dumps(second)) < 1000

    due = _printed(_health(cards=3), 10_000.0 + run_check.HEALTH_LOG_FULL_EVERY_S)
    assert due["health"]["cards"]["pending"] == 3
    assert due["health_log"] == {**due["health_log"], "full": True, "changed": False}


def test_status_change_prints_the_full_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(health_report, "HEALTH_FILE", str(tmp_path / "health.json"))
    _printed(_health(), 10_000.0)
    changed = _printed(_health(reasons=("notification_held", "collection_incomplete")), 10_060.0)
    assert changed["health"]["state_reasons"] == ["notification_held", "collection_incomplete"]
    assert changed["health_log"]["changed"] is True and changed["health_log"]["full"] is True
    # reason order alone is no change
    same = _printed(_health(reasons=("collection_incomplete", "notification_held")), 10_120.0)
    assert "health" not in same


def test_unreadable_log_state_falls_back_to_the_full_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(health_report, "HEALTH_FILE", str(tmp_path / "health.json"))
    _printed(_health(), 10_000.0)
    state = tmp_path / run_check.HEALTH_LOG_STATE_NAME
    state.write_text("{not json")
    printed = _printed(_health(), 10_060.0)
    assert printed["health"]["overall"] == "degraded" and printed["health_log"]["full"] is True
    assert json.loads(state.read_text())["full_at"] == 10_060.0
    os.chmod(tmp_path, 0o500)
    try:
        # a log state that cannot be saved never fails the printed record
        assert _printed(_health(reasons=()), 10_120.0)["health_log"]["full"] is True
    finally:
        os.chmod(tmp_path, 0o700)


def test_result_without_health_is_printed_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(health_report, "HEALTH_FILE", str(tmp_path / "health.json"))
    result = {"run_id": 1, "ok": False, "errors": ["run_lock_lost"]}
    assert run_check._loggable_result(result) is result
    assert not (tmp_path / run_check.HEALTH_LOG_STATE_NAME).exists()
