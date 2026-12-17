"""Synthetic regressions for setup fixes: Hermes scope reads and kept wizard values."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

import setup_integration
import setup_wizard


def _completed(rc, stdout="", stderr=""):
    return subprocess.CompletedProcess(["hermes"], rc, stdout, stderr)


@pytest.mark.parametrize("result,expected", [
    (_completed(0, "[1, 2]\n"), "[1, 2]"),
    (_completed(0, ""), None),
    (_completed(1, "", "Config key not set: plugins.x\n"), None),
])
def test_hermes_config_get_separates_unset_from_value(monkeypatch, result, expected):
    monkeypatch.setattr(setup_integration.service_management, "hermes_cli", lambda *a, **k: result)
    assert setup_integration._hermes_config_get("/synthetic/hermes", "", "plugins.x") == expected


@pytest.mark.parametrize("result", [None, _completed(1, "", "config.yaml unreadable"), _completed(2)])
def test_hermes_config_get_raises_when_unreadable(monkeypatch, result):
    monkeypatch.setattr(setup_integration.service_management, "hermes_cli", lambda *a, **k: result)
    with pytest.raises(setup_integration.HermesConfigUnreadable):
        setup_integration._hermes_config_get("/synthetic/hermes", "", "plugins.x")


def test_unreadable_project_ids_never_widen_to_automatic_scope(monkeypatch, capsys):
    """`init --yes` on a host whose stored project_ids cannot be read keeps them as they are."""
    written = []
    monkeypatch.setattr("mcs_util.hermes_exe", lambda cfg: "/synthetic/hermes")
    monkeypatch.setattr("runtime_inspection.executable_available", lambda exe: True)

    def unreadable(exe, profile, key):
        raise setup_integration.HermesConfigUnreadable(key)

    monkeypatch.setattr(setup_integration, "_hermes_config_get", unreadable)
    monkeypatch.setattr(setup_integration, "_hermes_config_set",
                        lambda exe, prof, k, v: written.append((k, v)) or True)
    monkeypatch.setattr(setup_integration, "_plugin_store_tokens", lambda *a, **k: False)
    cfg = {"notify": {"interactive": "slack", "slack": {
        "profile": "default", "application_id": "A1", "team_id": "T1", "channel_id": "C1"}}}
    args = SimpleNamespace(yes=True, auto_project_scope=True, plugin_profile=None,
                           plugin_user_ids=None, plugin_chat_ids=None, plugin_role_ids=None,
                           plugin_project_ids=None)
    assert setup_integration._apply_plugin_integration(cfg, args) is False
    keys = {key for key, _ in written}
    assert f"{setup_integration.PLUGIN_SETTINGS}.project_ids_auto" not in keys
    assert f"{setup_integration.PLUGIN_SETTINGS}.project_ids" not in keys
    assert "読み取れませんでした" in capsys.readouterr().out


@pytest.mark.parametrize("key,current,new", [
    ("notify_system_target", "slack:D0123456789", "slack:D0987654321"),
    ("notify.slack.profile", "mcs:pharmacy", "mcs:other"),
])
def test_wizard_keeps_existing_value_but_rejects_new_entry_mistake(key, current, new):
    cfg = {"runtime_mode": "standalone", "notify_target": "slack:C00000001",
           "notify": {"interactive": "slack", "slack": {}}}
    setup_wizard.set_key(cfg, key, current)
    assert setup_wizard.item_problem(cfg, key, current) is None
    assert setup_wizard.item_problem(cfg, key, new)


@pytest.mark.parametrize("cfg,key,new", [
    ({"runtime_mode": "standalone", "notify_target": "lineworks:room2",
      "notify_system_target": "slack:D0123456789",
      "notify": {"interactive": "lineworks", "lineworks": {"channel_id": "room1"}}},
     "notify.lineworks.channel_id", "room2"),
    ({"runtime_mode": "standalone",
      "notify": {"interactive": "discord", "discord": {"guild_id": "12 34"}}},
     "notify.discord.allowed_role_ids", ["5555"]),
])
def test_wizard_new_answer_is_not_rejected_for_earlier_kept_entry_mistake(cfg, key, new):
    """An earlier item's existing value that predates the entry rules stays a warning."""
    assert setup_wizard.item_problem(cfg, key, new) is None


@pytest.mark.parametrize("health,expect_first", [
    (None, True),
    ({"unread_at": None, "last_ok_at": None, "last_error": "session_expired"}, True),
    ({"unread_at": 1700000000.0, "last_ok_at": 1700000000.0}, False),
])
def test_first_collection_guidance_only_before_any_collection(tmp_path, capsys, health, expect_first):
    """A setup rerun on a host that already collects does not say notifications wait for a first collection."""
    import json

    import mcs_setup
    if health is not None:
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "health.json").write_text(json.dumps(health), encoding="utf-8")
    cfg = {"notify": {"interactive": "slack"}, "stamps": {"operators": ["U0SYNTH"]}}
    mcs_setup._print_notification_start_guidance(cfg, str(tmp_path))
    out = capsys.readouterr().out
    assert ("初回収集完了後の新着から通知されます" in out) is expect_first
