"""The morning brief: when the periodic summary takes the daily digest's place and when the digest stays."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

import mcs_config
import notify_periodic_summary as summary
from notify_testkit import _at, _patient, _signal_row, led
from periodic_summary_testkit import DAY, ON, _events, _post, _records, _settings, _text

__all__ = ["led"]


def test_morning_brief_defaults_and_only_explicit_contradiction_is_an_error():
    s = _settings()
    assert s["morning_brief"] is True and s["morning_brief_suppress_digest"] is True
    s = _settings(morning_brief=False)
    assert s["morning_brief"] is False and s["morning_brief_suppress_digest"] is False
    errors, _warnings = mcs_config.validate_config({"periodic_summary": {
        "enabled": True, "morning_brief": False, "morning_brief_suppress_digest": True}})
    assert any(e.startswith("periodic_summary.morning_brief_suppress_digest:") for e in errors)
    errors, _warnings = mcs_config.validate_config({"periodic_summary": {"enabled": True, "morning_brief": False}})
    assert not [e for e in errors if e.startswith("periodic_summary.morning_brief")]
    for key in ("morning_brief", "morning_brief_suppress_digest"):
        errors, _warnings = mcs_config.validate_config({"periodic_summary": {"enabled": True, key: "yes"}})
        assert any(e.startswith(f"periodic_summary.{key}:") for e in errors)


def test_a_completely_quiet_morning_issues_no_periodic_summary(led):
    assert summary.maybe_issue(led, ON, now=_at(DAY, 8, 3)) == 0
    assert _records(led) == [] and _events(led) == []


def test_a_waiting_post_past_the_grace_is_still_sent_on_a_quiet_morning(led):
    _patient(led)
    _post(led, 100, _at(DAY, 7, 40))
    assert summary.maybe_issue(led, ON, now=_at(DAY, 8, 3)) == 1
    assert "⏳ **患者A** 07:40" in _text(led)


def test_a_morning_new_post_commits_the_brief_and_suppresses_the_digest(led):
    import notify_digest
    _patient(led, 1, name="合成 太郎")
    _post(led, 200, _at(DAY, 7, 50), facts={"summary": "合成薬Aへ変更", "meds": [{"name": "合成薬A", "action": "increase"}]})
    cfg = {**ON, "daily_digest": {"enabled": True, "hour_jst": 8, "skip_when_quiet": False}}
    at = _at(DAY, 8, 3)
    assert summary.maybe_issue(led, cfg, now=at) == 1
    [record] = _records(led)
    assert record["morning_brief_day"] == "2026-10-01" and isinstance(record["metrics"], dict)
    assert "朝のまとめ" in _text(led) and "🔄" in _text(led)
    assert notify_digest.maybe_enqueue(led, cfg, now=at) == 0
    rows = led.db.execute("SELECT state,payload FROM notify_outbox WHERE kind='daily_digest'").fetchall()
    assert [row["state"] for row in rows] == ["suppressed"]
    assert json.loads(rows[0]["payload"])["date"] == "2026-10-01"


def test_morning_brief_requires_an_integer_record_id(led):
    rid = led.artifact_add(summary.KIND, json.dumps({"morning_brief_day": DAY}))
    led.outbox_add(summary.KIND, None, {"record_id": float(rid)})
    assert not summary.morning_brief_committed(led.db, DAY)
    led.outbox_add(summary.KIND, None, {"record_id": rid})
    assert summary.morning_brief_committed(led.db, DAY)
    assert not summary.morning_brief_committed(led.db, "2026-10-02")


def test_morning_matrix_periodic_missing_target_falls_back_to_the_digest(led):
    import notify_digest
    cfg = {"notify_target": "discord:1", "periodic_summary": {"enabled": True},
           "daily_digest": {"enabled": True, "hour_jst": 8}}
    _patient(led, 1)
    _post(led, 201, _at(DAY, 7, 50), facts={"summary": "合成薬Aへ変更", "meds": [{"name": "合成薬A", "action": "increase"}]})
    at = _at(DAY, 8, 3)
    assert summary.maybe_issue(led, cfg, now=at) == 1
    assert _events(led) == []                       # no dedicated target, so no proof of sendability
    assert notify_digest.maybe_enqueue(led, cfg, now=at) == 1


def test_morning_matrix_an_empty_periodic_record_still_falls_back_to_the_digest(led):
    import notify_digest
    _patient(led, 1, name="合成 太郎")
    _signal_row(led, "old-open", pid=1, stype="adherence_concern")
    led.db.execute("UPDATE artifacts SET created_at=? WHERE kind='signal_v1' AND json_extract(meta,'$.key')=?",
                   (MORNING - 4 * 86400, "old-open"))
    led.db.commit()
    cfg = _matrix_cfg({"enabled": True, "target": "discord:2"})
    cfg["signals"] = {**cfg["signals"], "notify": True}
    assert summary.maybe_issue(led, cfg, now=MORNING) == 1
    [record] = _records(led)
    assert record["total"] == 0 and record["morning_brief"]["stale_alerts"] == 1
    assert _events(led) == []
    assert notify_digest.maybe_enqueue(led, cfg, now=MORNING) == 1
    row = _digest_rows(led)[0]
    assert row["state"] == "pending" and "滞留アラート" in json.loads(row["payload"])["text"]


def test_morning_matrix_periodic_failure_falls_back_to_the_digest(led, monkeypatch):
    import notify_digest
    import notify_morning_brief
    _patient(led, 1)
    _morning_med_post(led, mid=202)
    cfg = _matrix_cfg({"enabled": True, "target": "discord:2"})
    def fail_snapshot(*a, **k):
        raise RuntimeError("synthetic")

    with monkeypatch.context() as failing:
        failing.setattr(notify_morning_brief, "snapshot", fail_snapshot)
        with pytest.raises(RuntimeError):
            summary.maybe_issue(led, cfg, now=MORNING)
    assert _records(led) == [] and _events(led) == []
    assert notify_digest.maybe_enqueue(led, cfg, now=MORNING) == 1
    assert _digest_rows(led)[0]["state"] == "pending"


MORNING = _at(DAY, 8, 3)


def _matrix_cfg(periodic):
    return {"notify_target": "discord:1", "periodic_summary": periodic,
            "signals": {"self_organizations": ["みどり薬局"]},
            "daily_digest": {"enabled": True, "hour_jst": 8}}


def _late_task(led, pid=1, due="2026-09-30"):
    led.db.execute(
        "INSERT INTO requests(project_id,source_message_id,source_hash,title,due_date,status,revision,created_at,updated_at) "
        "VALUES(?,1,?,'t',?,'open',1,0,0)", (pid, f"{pid:064x}", due))
    led.db.commit()


def _morning_med_post(led, mid=200, pid=1):
    _post(led, mid, _at(DAY, 7, 50), pid=pid, facts={
        "summary": "合成薬Aへ変更", "meds": [{"name": "合成薬A", "action": "increase"}]})


def _digest_rows(led):
    return led.db.execute("SELECT * FROM notify_outbox WHERE kind='daily_digest' ORDER BY event_id").fetchall()


def test_morning_matrix_periodic_action_and_new_post_integrates_and_suppresses_digest(led):
    import notify_digest
    _patient(led, 1, name="合成 太郎")
    _late_task(led)
    _morning_med_post(led)
    cfg = _matrix_cfg({"enabled": True, "target": "discord:2"})
    assert summary.maybe_issue(led, cfg, now=MORNING) == 1
    [record] = _records(led)
    assert record["morning_brief_day"] == "2026-10-01" and record["total"] == 1
    assert record["morning_brief"]["late_count"] == 1
    text = _text(led)
    assert "要対応 1件" in text and "⚠ **合成 太郎** 要対応" in text and "🔄 **合成 太郎**" in text
    assert notify_digest.maybe_enqueue(led, cfg, now=MORNING) == 0
    assert [row["state"] for row in _digest_rows(led)] == ["suppressed"]


def test_morning_matrix_periodic_action_without_new_posts_integrates_and_suppresses_digest(led):
    import notify_digest
    _patient(led, 1, name="合成 太郎")
    _late_task(led)
    cfg = _matrix_cfg({"enabled": True, "target": "discord:2"})
    assert summary.maybe_issue(led, cfg, now=MORNING) == 1
    [record] = _records(led)
    assert record["total"] == 0 and record["morning_brief"]["late_count"] == 1
    text = _text(led)
    assert "要対応 1件" in text and "新着 0件" in text and "⚠ **合成 太郎** 要対応" in text
    assert notify_digest.maybe_enqueue(led, cfg, now=MORNING) == 0
    assert [row["state"] for row in _digest_rows(led)] == ["suppressed"]


def test_morning_matrix_periodic_new_post_without_action_integrates_and_suppresses_digest(led):
    import notify_digest
    _patient(led, 1, name="合成 太郎")
    _morning_med_post(led)
    cfg = _matrix_cfg({"enabled": True, "target": "discord:2"})
    assert summary.maybe_issue(led, cfg, now=MORNING) == 1
    [record] = _records(led)
    assert record["total"] == 1 and record["morning_brief"]["late_count"] == 0
    assert "要対応 0件" in _text(led) and "🔄 **合成 太郎**" in _text(led)
    assert notify_digest.maybe_enqueue(led, cfg, now=MORNING) == 0
    assert [row["state"] for row in _digest_rows(led)] == ["suppressed"]


def test_morning_matrix_periodic_completely_quiet_sends_nothing(led):
    import notify_digest
    cfg = _matrix_cfg({"enabled": True, "target": "discord:2"})
    assert summary.maybe_issue(led, cfg, now=MORNING) == 0
    assert _records(led) == [] and _events(led) == []
    assert notify_digest.maybe_enqueue(led, cfg, now=MORNING) == 0
    assert [row["state"] for row in _digest_rows(led)] == ["suppressed"]


def test_morning_matrix_periodic_off_with_action_or_new_post_sends_the_digest(led):
    import notify_digest
    _patient(led, 1, name="合成 太郎")
    _late_task(led)
    _morning_med_post(led)
    cfg = _matrix_cfg({"enabled": False, "target": "discord:2"})
    assert summary.maybe_issue(led, cfg, now=MORNING) == 0
    assert _records(led) == []
    assert notify_digest.maybe_enqueue(led, cfg, now=MORNING) == 1
    assert _digest_rows(led)[0]["state"] == "pending"
    assert "未完了タスク" in json.loads(_digest_rows(led)[0]["payload"])["text"]


def test_morning_matrix_periodic_off_completely_quiet_suppresses_the_digest(led):
    import notify_digest
    cfg = _matrix_cfg({"enabled": False, "target": "discord:2"})
    assert summary.maybe_issue(led, cfg, now=MORNING) == 0
    assert notify_digest.maybe_enqueue(led, cfg, now=MORNING) == 0
    rows = _digest_rows(led)
    assert len(rows) == 1 and rows[0]["state"] == "suppressed"


@pytest.mark.parametrize("privacy,hidden,shown", [
    ("initial", "合成 太郎", "合○ 太○"),
    ("minimal", "合成 太郎", "患者記録"),
])
def test_morning_brief_action_rows_follow_preview_privacy(led, privacy, hidden, shown):
    _patient(led, 1, name="合成 太郎")
    _late_task(led)
    cfg = {**ON, "notify": {"preview_privacy": privacy}}
    assert summary.maybe_issue(led, cfg, now=MORNING) == 1
    line = next(row for row in _text(led).split("\n") if row.startswith("⚠ "))
    assert hidden not in line and shown in line and "期限切れタスク" in line


def test_morning_brief_drops_an_archived_patients_action_rows(led, monkeypatch):
    import notify_morning_brief
    _patient(led, 1, name="合成 太郎")
    _late_task(led)
    monkeypatch.setattr(notify_morning_brief, "_visit_rows", lambda day, *, mcs_db: ([{
        "project_id": 1, "visit_time": "09:30", "place_kind": "patient_room",
        "absence_kind": None, "patient_id": 11}], "ok"))
    assert summary.maybe_issue(led, ON, now=MORNING) == 1
    payload = json.loads(_events(led)[0]["payload"])
    assert payload["project_ids"] == [1] and "📅" in payload["text"]
    fixed = summary.payload_without_archived(led.db, payload, {1})
    assert fixed is not None and fixed["project_ids"] == []
    assert "合成 太郎" not in fixed["text"] and "⚠" not in fixed["text"] and "📅" not in fixed["text"]
    assert "要対応 0件" in fixed["text"] and "アーカイブした患者の2件は省きました" in fixed["text"]


@pytest.mark.parametrize("block,brief_expected", [
    ({"morning_brief": False}, False),
    ({"morning_brief_suppress_digest": False}, True),
])
def test_morning_brief_opt_outs_keep_the_single_digest(led, block, brief_expected):
    import notify_digest
    _patient(led, 1, name="合成 太郎")
    _morning_med_post(led, mid=210)
    cfg = _matrix_cfg({"enabled": True, "target": "discord:2", **block})
    assert summary.maybe_issue(led, cfg, now=MORNING) == 1
    [record] = _records(led)
    assert ("morning_brief" in record) is brief_expected
    assert notify_digest.maybe_enqueue(led, cfg, now=MORNING) == 1
    assert _digest_rows(led)[0]["state"] == "pending"


def test_morning_brief_local_view_filters_rows_to_the_readers_scope(led):
    import periodic_summary_view
    _patient(led, 1, name="合成 太郎")
    _patient(led, 2, name="合成 花子")
    _late_task(led, 1)
    _late_task(led, 2)
    assert summary.maybe_issue(led, ON, now=MORNING) == 1
    view = SimpleNamespace(db=led.db, meta={"synthetic": 1})
    result = periodic_summary_view.summaries(view, {1})
    [item] = result["items"]
    rows = item["morning_brief"]["rows"]
    assert [row["project_id"] for row in rows] == [1]
    assert rows[0]["name"] == "合成 太郎" and item["outside_scope"] == 1
    assert periodic_summary_view.listed_projects(result) == [1]


def test_deliver_issues_the_periodic_summary_before_the_daily_digest(led, monkeypatch):
    import notify_card_maintenance
    import notify_digest
    import notify_urgent
    import run_check
    calls = []
    monkeypatch.setattr(summary, "maybe_issue",
                        lambda *a, **k: calls.append("periodic") or 0)
    monkeypatch.setattr(notify_digest, "maybe_enqueue",
                        lambda *a, **k: calls.append("digest") or 0)
    monkeypatch.setattr(notify_urgent, "maybe_enqueue", lambda *a, **k: 0)
    monkeypatch.setattr(notify_card_maintenance, "sweep", lambda *a, **k: {})
    monkeypatch.setattr(notify_card_maintenance, "gc", lambda *a, **k: {})
    result = {"errors": []}
    run_check._deliver(led, SimpleNamespace(no_notify=True), ON, result, time.monotonic() + 60)
    assert calls[:2] == ["periodic", "digest"]
    assert result["errors"] == []
