"""Synthetic administrator settings for reminder policies and periodic summary windows."""
import copy
import json

import pytest

import install_settings
import notify_urgent
import settings_ops
import summary_schedule


MODE = "urgency_escalation.mode"
COOLDOWN = "urgency_escalation.room_cooldown_min"
LATE = "periodic_summary.max_late_min"
WINDOW = "periodic_summary.first_window_h"
SLACK = {"interactive": "slack", "card_thread": True, "slack": {
    "profile": "synthetic", "application_id": "A1234567890", "team_id": "T1234567890", "channel_id": "C1234567890"}}
DISCORD = {"interactive": "discord", "card_thread": True, "discord": {
    "profile": "synthetic", "application_id": "1", "guild_id": "2", "channel_id": "3"}}
LINEWORKS = {"interactive": "lineworks", "lineworks": {
    "profile": "synthetic", "application_id": "1", "team_id": "2", "channel_id": "3",
    "allowed_user_ids": ["synthetic"], "project_ids_auto": True}}


def _fields(cfg, section):
    group = next(row for row in install_settings.sections(cfg) if row["id"] == section)
    return {field["key"]: field for field in group["fields"]}


def test_reminder_help_distinguishes_message_time_from_sync_and_card_delivery():
    fields = _fields({}, "urgent")
    urgent = fields["urgency_escalation.after_min"]["help"]
    request = fields["urgency_escalation.request_after_min"]["help"]
    assert "まちそいの緊急通知は最初の同期時刻" in urgent
    assert "MCSの投稿時刻（不明なら同期時刻）" in request
    assert "通知カードは初回の配送確認時刻" in urgent
    assert "通知カードでは初回の配送確認時刻" in request
    assert f"{notify_urgent.REQUEST_FRESH_S // 3600}時間以内" in request


def test_reminder_defaults_match_runtime_without_creating_a_cooldown():
    fields = _fields({}, "urgent")
    assert fields[MODE]["value"] == "off"
    assert [c["value"] for c in fields[MODE]["choices"]] == ["off", "shadow", "on"]
    assert fields[COOLDOWN]["value"] is None and fields[COOLDOWN]["nullable"]
    assert fields[COOLDOWN]["min"] == 0 and fields[COOLDOWN]["minExclusive"]
    assert all(not field["specified"] for field in fields.values())
    values = {key: field["value"] for key, field in fields.items()}
    assert install_settings.changes_for({}, "urgent", values) == {}
    changes = install_settings.changes_for({}, "urgent", {**values, MODE: "shadow", COOLDOWN: 0.5})
    assert changes == {MODE: "shadow", COOLDOWN: 0.5}
    runtime = notify_urgent.settings(settings_ops.edit_copy({}, changes))
    assert {f"urgency_escalation.{k}": v for k, v in runtime.items()} == {**values, **changes}


@pytest.mark.parametrize("after,request_after", [(30, 10), (10, 30)])
def test_board_waits_for_both_request_intervals(monkeypatch, after, request_after):
    from contextlib import nullcontext
    from unittest.mock import Mock

    import homecare_notifications
    import homecare_store
    import local_chat_notifications
    import mcs_view

    cfg = {"notify": SLACK}
    changes = install_settings.changes_for(cfg, "urgent", {
        MODE: "on", COOLDOWN: 1, "urgency_escalation.after_min": after,
        "urgency_escalation.request_after_min": request_after})
    cfg = settings_ops.edit_copy(cfg, changes)
    fields = _fields(cfg, "urgent")
    help_text = fields["urgency_escalation.request_after_min"]["help"]
    assert "まちそい" in help_text and "両方" in help_text
    assert fields["urgency_escalation.after_min"]["label"].removesuffix("（分）") in help_text

    start = 1_800_000_000
    request = {"posts": {(1, 2): {"first_at": start}}, "rounds": []}
    monkeypatch.setattr(homecare_notifications, "urgent_repeat_state", Mock(return_value={"posts": {}, "rounds": []}))
    monkeypatch.setattr(homecare_notifications, "request_repeat_state", Mock(return_value=request))
    monkeypatch.setattr(mcs_view, "View", Mock())
    monkeypatch.setattr(notify_urgent, "_current", Mock(return_value={"kind": "extract_llm", "urgency": "routine"}))
    monkeypatch.setattr(notify_urgent, "_own_office_request", Mock(return_value=True))
    monkeypatch.setattr(notify_urgent, "_engagement", Mock(return_value=None))
    monkeypatch.setattr(homecare_store, "transaction", lambda db: nullcontext())
    monkeypatch.setattr(homecare_notifications, "emit_request_repeat_tx", Mock(return_value=[1]))
    for elapsed, count in ((10 * 60, 0), (30 * 60 - 1, 0), (30 * 60, 1), (48 * 3600, 1), (48 * 3600 + 1, 0)):
        assert local_chat_notifications.renotify_urgent(None, None, cfg, now=start + elapsed) == count


def test_late_card_verdict_can_precede_the_common_wait():
    cfg = {"urgency_escalation": {"mode": "on", "room_cooldown_min": 1, "request_after_min": 10}}
    assert "通知カード" in _fields(cfg, "urgent")["urgency_escalation.after_min"]["help"]
    opts = notify_urgent.settings(cfg)
    row = {"created_at": 110, "message_id": 2, "content_hash": "synthetic"}
    base = {"updated_at": 100, "delivery_route": "interactive"}
    now = base["updated_at"] + opts["request_after_min"] * 60
    assert notify_urgent._stage(row, base, [], opts, now, {"urgency_source": None}) == ("E1", None)
    assert notify_urgent._stage(row, base, [], opts, now, None) == (None, "after_window")


@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_cooldown_is_required_for_recording_and_sending(mode):
    with pytest.raises(ValueError, match="settings_cooldown_required"):
        install_settings.changes_for({"notify": SLACK}, "urgent", {MODE: mode})
    cfg = {"notify": SLACK, "urgency_escalation": {"mode": mode, "room_cooldown_min": 15}}
    with pytest.raises(ValueError):
        install_settings.changes_for(cfg, "urgent", {COOLDOWN: None})


@pytest.mark.parametrize("notify", [SLACK, DISCORD, LINEWORKS])
def test_enabling_keeps_the_existing_destination_and_policy(notify):
    cfg = {"notify": notify, "urgency_escalation": {"source": "llm", "room_cooldown_min": 1.5, "max_per_day": 3}}
    before = copy.deepcopy(cfg)
    requested = {MODE: "on", "urgency_escalation.max_repeats": 0, "urgency_escalation.after_min": 2.5}
    changes = install_settings.changes_for(cfg, "urgent", requested)
    assert changes == requested and cfg == before
    after = settings_ops.edit_copy(cfg, changes)
    assert after["notify"] == notify and after["urgency_escalation"]["source"] == "llm"
    assert notify_urgent.settings(after)["max_per_day"] == 3
    assert install_settings.changes_for(after, "urgent", {MODE: "on"}) == {}


@pytest.mark.parametrize("notify", [
    {}, {"interactive": "off"}, {**SLACK, "card_thread": False}, {**DISCORD, "card_thread": False},
    {"interactive": "slack", "card_thread": True}, {"interactive": "lineworks", "lineworks": {"channel_id": "3"}},
])
def test_text_or_incomplete_route_does_not_enable_sending_or_block_stopping(notify):
    cfg = {"notify": notify, "notify_target": "discord:1234", "urgency_escalation": {"room_cooldown_min": 10}}
    with pytest.raises(ValueError, match="settings_notification_not_configured"):
        install_settings.changes_for(cfg, "urgent", {MODE: "on"})
    assert install_settings.changes_for(cfg, "urgent", {MODE: "shadow"}) == {MODE: "shadow"}
    cfg["urgency_escalation"]["mode"] = "on"
    assert install_settings.changes_for(cfg, "urgent", {MODE: "off"}) == {MODE: "off"}


@pytest.mark.parametrize("key,value", [
    (MODE, "auto"), (COOLDOWN, 0), (COOLDOWN, False), (COOLDOWN, float("nan")),
    ("urgency_escalation.after_min", -1), ("urgency_escalation.repeat_min", float("inf")),
    ("urgency_escalation.request_after_min", "10"), ("urgency_escalation.max_repeats", 1.5),
    ("urgency_escalation.max_per_day", -1), ("urgency_escalation.source", "llm"),
    ("notify.card_thread", True), (LATE, 0), (LATE, 721), (LATE, 1.5), (WINDOW, 0), (WINDOW, 24.01),
])
def test_invalid_or_unapproved_reminder_fields_are_rejected_even_when_off(key, value):
    section = "periodic" if key in (WINDOW, LATE) else "urgent"
    with pytest.raises(ValueError):
        install_settings.changes_for({}, section, {key: value})


def test_hidden_policy_values_are_not_echoed_or_silently_activated():
    cfg = {"urgency_escalation": {"room_cooldown_min": 10, "source": "synthetic-private"}}
    assert "synthetic-private" not in json.dumps(_fields(cfg, "urgent"))
    with pytest.raises(ValueError, match="settings_invalid"):
        install_settings.changes_for(cfg, "urgent", {MODE: "shadow"})
    cfg = {"urgency_escalation": {"room_cooldown_min": "synthetic-private"}}
    assert COOLDOWN not in _fields(cfg, "urgent")
    with pytest.raises(ValueError):
        install_settings.changes_for(cfg, "urgent", {MODE: "shadow"})


def test_summary_windows_preserve_the_schedule_and_destination():
    cfg = {"periodic_summary": {"enabled": True, "target": "discord:1234",
                                "schedule": [{"days": "weekday", "times": ["08:30"]}]}}
    fields = _fields(cfg, "periodic")
    assert fields[LATE]["value"] == summary_schedule.LATE_MAX_MIN
    assert fields[WINDOW]["value"] == summary_schedule.FIRST_WINDOW_H
    requested = {LATE: 720, WINDOW: 0.5}
    changes = install_settings.changes_for(cfg, "periodic", requested)
    assert changes == requested
    after = settings_ops.edit_copy(cfg, changes)
    assert summary_schedule.target(after) == "discord:1234"
    assert summary_schedule.settings(after)["rules"] == summary_schedule.settings(cfg)["rules"]
    assert summary_schedule.settings(after)["first_window_s"] == 1800
    assert install_settings.changes_for(after, "periodic", requested) == {}
