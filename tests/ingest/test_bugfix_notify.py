"""Synthetic regression tests for notify-area health watch fixes."""
import json

import health_watch

CFG = {"health": {"tick_interval_s": 300, "max_missed_runs": 2},
       "attachment_ocr": {"enabled": True, "executable": "/synthetic/yomitoku"}}


def _health(home, at, overall, reasons):
    data = home / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "health.json").write_text(json.dumps({
        "overall": overall, "at": at, "unread_at": at, "last_ok_at": at,
        "state_reasons": list(reasons)}))


def _ocr_status(home, at):
    path = home / "data" / "attachment_ocr_status.json"
    path.write_text(json.dumps({
        "at": at, "complete": 0, "empty": 0, "failed": 0, "unsupported": 0, "deferred": 0,
        "pending_failed": 0, "local_done": 0, "local_deferred": 0, "queue_status": "known"}))
    path.chmod(0o600)


def test_first_ocr_drain_after_first_collection_is_held_until_deadline(tmp_path):
    # Day 0: nothing written yet (deadline 900 s from the first observation).
    first = health_watch.evaluate(str(tmp_path), now=1000.0, cfg=CFG)
    assert first["status"] == "missing" and first["alert_held"] is True
    # The first collection wrote health.json; mcs_ocr is still in its first drain.
    _health(tmp_path, 1295.0, "degraded", ["collection_incomplete"])
    drain = health_watch.evaluate(str(tmp_path), now=1300.0, cfg=CFG)
    assert drain["status"] == "degraded"
    assert drain["state_reasons"] == ["collection_incomplete", "attachment_ocr_status_missing"]
    assert drain["alert"] is False and drain["alert_held"] is True
    _health(tmp_path, 1595.0, "ok", [])
    only_ocr = health_watch.evaluate(str(tmp_path), now=1600.0, cfg=CFG)
    assert only_ocr["state_reasons"] == ["attachment_ocr_status_missing"]
    assert only_ocr["alert"] is False and only_ocr["alert_held"] is True
    # Still absent one deadline after the first observation: alert once.
    _health(tmp_path, 1895.0, "ok", [])
    due = health_watch.evaluate(str(tmp_path), now=1900.0, cfg=CFG)
    assert due["status"] == "degraded" and due["alert"] is True and due["alert_held"] is False
    _health(tmp_path, 2195.0, "ok", [])
    assert health_watch.evaluate(str(tmp_path), now=2200.0, cfg=CFG)["alert"] is False


def test_first_ocr_status_written_during_the_wait_never_alerts(tmp_path):
    _health(tmp_path, 995.0, "ok", [])
    first = health_watch.evaluate(str(tmp_path), now=1000.0, cfg=CFG)
    assert first["state_reasons"] == ["attachment_ocr_status_missing"]
    assert first["alert"] is False and first["alert_held"] is True
    _ocr_status(tmp_path, 1290.0)
    _health(tmp_path, 1295.0, "ok", [])
    written = health_watch.evaluate(str(tmp_path), now=1300.0, cfg=CFG)
    assert written["status"] == "ok" and written["alert"] is False
    # Once seen, a later disappearance alerts at once.
    (tmp_path / "data" / "attachment_ocr_status.json").unlink()
    _health(tmp_path, 1595.0, "ok", [])
    gone = health_watch.evaluate(str(tmp_path), now=1600.0, cfg=CFG)
    assert gone["status"] == "degraded" and gone["alert"] is True and gone["alert_held"] is False


def test_ocr_wait_does_not_hold_another_current_reason(tmp_path):
    _health(tmp_path, 995.0, "degraded", ["notification_deferred_synthetic_other"])
    report = health_watch.evaluate(str(tmp_path), now=1000.0, cfg=CFG)
    assert "attachment_ocr_status_missing" in report["state_reasons"]
    assert report["alert"] is True and report["alert_held"] is False
