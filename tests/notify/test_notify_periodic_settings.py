"""The periodic summary's schedule, destination and settings: what is refused, kept or turned off."""
from __future__ import annotations

from datetime import date

import pytest

import mcs_config
import notify_flush
import notify_sender
import notify_periodic_summary as summary
import summary_schedule
from notify_testkit import _at, _patient, led
from semantic_send_gate import DeferredSend
from periodic_summary_testkit import DAY, ON, T, _events, _post, _records, _settings, _text

__all__ = ["led"]


def test_default_schedule_is_hourly_from_8_to_20_every_day():
    s = _settings()
    assert summary_schedule.due_slot(s, _at(DAY, 7, 59)) is None
    assert summary_schedule.due_slot(s, _at(DAY, 12, 3)).isoformat() == "2026-10-01T12:00:00+09:00"
    assert summary_schedule.due_slot(s, _at(DAY, 20, 29)).hour == 20
    assert summary_schedule.due_slot(s, _at(DAY, 20, 31)) is None
    assert summary_schedule.due_slot(s, _at(DAY, 23, 0)) is None
    assert summary_schedule.next_slot(s, _at(DAY, 20, 0)).isoformat() == "2026-10-02T08:00:00+09:00"
    assert summary.settings({"periodic_summary": {}}) is None


def test_the_same_lateness_limit_applies_across_midnight_and_is_configurable():
    s = _settings(schedule=[{"days": "all", "times": ["23:55"]}], max_late_min=45)
    assert summary_schedule.due_slot(s, _at("2026-10-02", 0, 39)).isoformat() == "2026-10-01T23:55:00+09:00"
    assert summary_schedule.due_slot(s, _at("2026-10-02", 0, 41)) is None
    s = _settings(schedule=[{"days": "all", "times": ["12:00"]}], max_late_min=45)
    assert summary_schedule.due_slot(s, _at(DAY, 12, 44)).isoformat() == "2026-10-01T12:00:00+09:00"
    assert summary_schedule.due_slot(s, _at(DAY, 12, 46)) is None


def test_weekday_holiday_and_listed_holiday_rules():
    s = _settings(schedule=[
        {"days": "weekday", "start": "08:00", "end": "20:00", "interval_min": 45},
        {"days": "all", "times": ["07:30"]},
        {"days": "holiday", "times": ["12:00", "18:00"]}], holidays=["2026-10-02"])
    assert summary_schedule._day_slots(s, date(2026, 10, 1))[:4] == [450, 480, 525, 570]
    for day in ("2026-10-02", "2026-10-03"):         # a listed holiday, a Saturday
        assert summary_schedule._day_slots(s, date.fromisoformat(day)) == [450, 720, 1080]
    # Thursday 20:00 → the listed holiday's 07:30
    assert summary_schedule.next_slot(s, _at(DAY, 20, 0)).isoformat() == "2026-10-02T07:30:00+09:00"


def test_a_slot_just_before_midnight_is_still_sent_after_it():
    s = _settings(schedule=[{"days": "all", "times": ["23:55"]}])
    assert summary_schedule.due_slot(s, _at("2026-10-02", 0, 5)).isoformat() == "2026-10-01T23:55:00+09:00"
    assert summary_schedule.due_slot(s, _at("2026-10-02", 0, 25)).isoformat() == "2026-10-01T23:55:00+09:00"
    assert summary_schedule.due_slot(s, _at("2026-10-02", 0, 26)) is None
    assert summary_schedule.due_slot(s, _at("2026-10-02", 23, 55)).isoformat() == "2026-10-02T23:55:00+09:00"


def test_the_summary_channel_must_differ_from_the_patient_and_ops_channels():
    for key in ("notify_target", "notify_system_target"):
        errors, _warnings = mcs_config.validate_config(
            {key: "slack:C00000002", "periodic_summary": {"enabled": True, "target": "slack:C00000002"}})
        assert any(e.startswith("periodic_summary.target:") for e in errors)


_ROUTE = {"route_id": "r1", "transport": "discord", "profile": "mcs", "application_id": "1",
          "guild_id": "9", "channel_id": "0042"}


@pytest.mark.parametrize("cfg,target", [
    # a thread of the patient channel is the patient channel
    ({"notify_target": "slack:C00000002:1700000000.000100"}, "slack:C00000002"),
    ({"notify_system_target": " slack:C00000002 "}, "slack:C00000002"),
    # a Discord id with a leading zero is the same channel
    ({"notify_target": "discord:02"}, "discord:2"),
    # a notify.routes channel, compared as an integer
    ({"notify": {"routes": [_ROUTE]}}, "discord:42"),
    # the LINE WORKS card room
    ({"notify": {"interactive": "lineworks", "lineworks": {"channel_id": "room-1"}}}, "lineworks:room-1"),
])
def test_the_summary_target_never_shares_a_patient_destination_however_it_is_written(cfg, target):
    cfg = {**cfg, "periodic_summary": {"enabled": True, "target": target}}
    errors, _warnings = mcs_config.validate_config(cfg)
    assert any(e.startswith("periodic_summary.target:") for e in errors), errors
    # at send time it is refused, never sent to the patient channel instead
    assert summary_schedule.target(cfg) is None
    assert notify_sender.target(cfg, "periodic_summary") is None


def test_a_distinct_summary_target_is_kept():
    cfg = {"notify_target": "discord:1", "notify": {"routes": [_ROUTE]},
           "periodic_summary": {"enabled": True, "target": "discord:43"}}
    assert summary_schedule.target(cfg) == "discord:43"


def test_two_routes_to_one_channel_are_rejected_whatever_profile_reaches_it():
    base = {"interactive": "discord", "discord": {"profile": "mcs", "application_id": "1",
                                                  "guild_id": "9", "channel_id": "42"}}
    other = {**_ROUTE, "route_id": "r2", "profile": "other", "application_id": "2", "channel_id": "100"}
    assert not [e for e in mcs_config.validate_notify({**base, "routes": [other]}) if "同じ宛先" in e]
    # the implicit default route
    errors = mcs_config.validate_notify({**base, "routes": [_ROUTE]})
    assert any(e.startswith("notify.routes[0]:") and "同じ宛先" in e for e in errors), errors
    # two explicit routes, one spelled with a leading zero and another profile
    errors = mcs_config.validate_notify({**base, "routes": [other, {**other, "route_id": "r3", "profile": "p3",
                                                                    "channel_id": " 0100 "}]})
    assert any(e.startswith("notify.routes[1]:") and "同じ宛先" in e for e in errors), errors


def test_a_disabled_summary_keeps_no_destination():
    cfg = {"notify_target": "slack:C00000001", "notify_system_target": "slack:C00000002",
           "periodic_summary": {"enabled": False, "target": "slack:C00000003"}}
    assert summary_schedule.target(cfg) is None
    assert notify_sender.target(cfg, "periodic_summary") is None
    assert notify_sender.target(cfg, "run_failed") == "slack:C00000002"


@pytest.mark.parametrize("block,key", [
    ({"enabled": "yes"}, "enabled"),
    ({"schedule": []}, "schedule"),
    ({"schedule": [{"days": "sunday", "times": ["07:30"]}]}, "schedule[0]"),
    ({"schedule": [{"times": ["7:30"]}]}, "schedule[0]"),
    ({"schedule": [{"times": ["07:30"], "interval_min": 30}]}, "schedule[0]"),
    ({"schedule": [{"start": "08:00", "end": "20:00", "interval_min": 5}]}, "schedule[0]"),
    ({"schedule": [{"start": "20:00", "end": "08:00", "interval_min": 60}]}, "schedule[0]"),
    ({"holidays": ["2026-13-01"]}, "holidays"),
    ({"holidays": ["2027-W01-1"]}, "holidays"),
    ({"target": "general"}, "target"),
    ({"max_late_min": 0}, "max_late_min"),
    ({"max_late_min": 721}, "max_late_min"),
    ({"first_window_h": 0}, "first_window_h"),
    ({"first_window_h": 25}, "first_window_h"),
    ({"sections": []}, "sections"),
    ({"sections": "pharmacy"}, "sections"),
    ({"sections": [{}]}, "sections"),
    ({"sections": ["pharmacy", "pharmacy"]}, "sections"),
    ({"sections": ["薬局"]}, "sections"),
])
def test_invalid_blocks_are_config_errors_and_turn_the_summary_off(block, key):
    errors, _warnings = mcs_config.validate_config({"periodic_summary": block})
    assert any(e.startswith(f"periodic_summary.{key}:") for e in errors)
    assert summary.settings({"periodic_summary": {"enabled": True, **block}}) is None


def test_without_a_dedicated_channel_the_record_is_kept_and_nothing_is_sent(led):
    cfg = {"notify_target": "discord:1", "periodic_summary": {"enabled": True}}
    assert notify_sender.target(cfg, "periodic_summary") is None
    assert summary.maybe_issue(led, cfg, now=T) == 1
    assert len(_records(led)) == 1 and _events(led) == []


def test_the_first_window_is_configurable_up_to_a_day(led):
    cfg = {**ON, "periodic_summary": {**ON["periodic_summary"], "first_window_h": 3}}
    assert summary.maybe_issue(led, cfg, now=T) == 1
    assert _records(led)[0]["since"] == T - 3 * 3600


@pytest.mark.parametrize("hermes", [True, False])
def test_a_queued_summary_is_dropped_when_the_summary_is_turned_off(led, monkeypatch, tmp_path, hermes):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "残薬の確認", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    exe = tmp_path / "hermes"                 # absent: a standalone install without Hermes
    if hermes:
        exe.write_text("#!/bin/sh\nexit 1\n")
        exe.chmod(0o755)
    off = {**ON, "periodic_summary": {**ON["periodic_summary"], "enabled": False},
           **({} if hermes else {"runtime_mode": "standalone"})}
    monkeypatch.setattr(notify_flush, "_config", lambda: off)
    monkeypatch.setattr(notify_flush.mcs_util, "hermes_exe", lambda cfg: str(exe))
    result = notify_flush.flush(led)
    assert result["suppressed"] == 1 and result["failed"] == 0
    assert _events(led)[0]["state"] == "suppressed"


def test_both_creation_requests_are_not_a_shared_channel():
    cfg = {"notify_target": "slack:new", "periodic_summary": {"enabled": True, "target": "slack:new"}}
    assert not [e for e in mcs_config.validate_config(cfg)[0] if e.startswith("periodic_summary.target")]
    cfg = {"notify_target": "slack:C00000002 ", "periodic_summary": {"enabled": True, "target": "slack:C00000002"}}
    assert [e for e in mcs_config.validate_config(cfg)[0] if e.startswith("periodic_summary.target")]


def test_a_mistyped_destination_keeps_the_queued_summary_for_a_retry(led, monkeypatch, tmp_path):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "残薬の確認", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    typo = {**ON, "runtime_mode": "standalone", "periodic_summary": {"enabled": True, "target": "discord:2 "}}
    monkeypatch.setattr(notify_flush, "_config", lambda: typo)
    monkeypatch.setattr(notify_flush.mcs_util, "hermes_exe", lambda cfg: str(tmp_path / "hermes"))
    result = notify_flush.flush(led)
    assert result["suppressed"] == 0
    assert _events(led)[0]["state"] != "suppressed"


@pytest.mark.parametrize("block", [{**ON["periodic_summary"], "enabled": "true"}, None, [], "off", False])
def test_invalid_summary_settings_keep_a_queued_summary(led, monkeypatch, tmp_path, block):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "残薬の確認", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    typo = {**ON, "runtime_mode": "standalone", "periodic_summary": block}
    assert not summary_schedule.turned_off(typo)
    monkeypatch.setattr(notify_flush, "_config", lambda: typo)
    monkeypatch.setattr(notify_flush.mcs_util, "hermes_exe", lambda cfg: str(tmp_path / "hermes"))
    assert notify_flush.flush(led)["suppressed"] == 0
    [event] = _events(led)
    assert event["state"] == "failed" and event["next_try"] is not None
    with pytest.raises(DeferredSend, match="periodic_summary_config_invalid"):
        notify_flush._format_event(led, event)
    monkeypatch.setattr(notify_flush, "_config", lambda: ON)
    assert notify_flush._format_event(led, event)[0] == _text(led)


def test_a_turned_off_summary_is_dropped_even_when_hermes_is_missing(led, monkeypatch, tmp_path):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "残薬の確認", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    off = {**ON, "periodic_summary": {**ON["periodic_summary"], "enabled": False}}
    monkeypatch.setattr(notify_flush, "_config", lambda: off)
    monkeypatch.setattr(notify_flush.mcs_util, "hermes_exe", lambda cfg: str(tmp_path / "hermes"))
    assert notify_flush.flush(led)["suppressed"] == 1


def test_an_unreadable_config_holds_a_queued_summary_instead_of_dropping_it(led, monkeypatch, tmp_path):
    _patient(led)
    _post(led, 100, T - 600, facts={"summary": "残薬の確認", "meds": [{"name": "合成薬A"}]})
    assert summary.maybe_issue(led, ON, now=T) == 1
    monkeypatch.setattr(notify_flush, "_config", notify_flush.mcs_util.UnreadableConfig)
    monkeypatch.setattr(notify_flush.mcs_util, "hermes_exe", lambda cfg: str(tmp_path / "absent"))
    result = notify_flush.flush(led)
    assert result["suppressed"] == 0
    [ev] = _events(led)
    assert ev["state"] != "suppressed"
    with pytest.raises(DeferredSend, match="periodic_summary_config_invalid"):
        notify_flush._format_event(led, ev)


@pytest.mark.parametrize("value", [["slack:C00000002"], {"id": "C00000002"}])
def test_a_target_that_is_not_text_is_reported_not_raised(value):
    errors = mcs_config.validate_config({"periodic_summary": {"enabled": True, "target": value}})[0]
    assert any(e.startswith("periodic_summary.target:") for e in errors)
