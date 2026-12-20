"""Synthetic regression tests for the setup review fixes of the v1.5.0 first-install group."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import browser_setup
import environment_diagnostics
import mcs_setup
import setup_integration
import setup_wizard

SETTINGS = mcs_setup.PLUGIN_SETTINGS
SLACK_CFG = {"notify": {"interactive": "slack", "slack": {
    "profile": "default", "application_id": "A1", "team_id": "T1", "channel_id": "C1"}}}


def _hermes(monkeypatch, stored: dict):
    """A fake `hermes config` CLI over ``stored``; returns the ordered writes."""
    written = []
    monkeypatch.setattr("mcs_util.hermes_exe", lambda cfg: "/synthetic/hermes")
    monkeypatch.setattr("runtime_inspection.executable_available", lambda exe: True)
    monkeypatch.setattr(setup_integration, "_hermes_config_get",
                        lambda exe, prof, key: stored.get(key))
    monkeypatch.setattr(setup_integration, "_hermes_config_set",
                        lambda exe, prof, key, val: written.append((key, val)) or stored.update({key: val}) or True)
    monkeypatch.setattr(setup_integration, "_plugin_store_tokens", lambda *a, **k: False)
    return written


def _args(**overrides):
    values = dict(yes=True, plugin_profile="default", plugin_user_ids="U00000001",
                  plugin_chat_ids=None, plugin_role_ids=None, plugin_project_ids=None)
    values.update(overrides)
    return SimpleNamespace(**values)


def test_auto_scope_without_project_ids_is_finished_not_reported_as_set(monkeypatch, capsys):
    # An earlier run wrote project_ids_auto but stopped before project_ids:
    # the plugin stays disabled until project_ids itself exists.
    written = _hermes(monkeypatch, {f"{SETTINGS}.project_ids_auto": "true"})
    assert setup_integration._apply_plugin_integration(SLACK_CFG, _args()) is True
    assert (f"{SETTINGS}.project_ids", "[]") in written
    assert "settings.project_ids: 設定済み" not in capsys.readouterr().out


def test_existing_project_ids_are_kept_and_their_scope_shown(monkeypatch, capsys):
    written = _hermes(monkeypatch, {f"{SETTINGS}.project_ids": "[101]"})
    assert setup_integration._apply_plugin_integration(SLACK_CFG, _args()) is True
    assert not any(key.startswith(f"{SETTINGS}.project_ids") for key, _ in written)
    assert "settings.project_ids: 設定済み（指定したプロジェクトのみ）" in capsys.readouterr().out


def test_explicit_project_ids_clear_the_automatic_scope_first(monkeypatch):
    written = _hermes(monkeypatch, {f"{SETTINGS}.project_ids_auto": "true", f"{SETTINGS}.project_ids": "[]"})
    assert setup_integration._apply_plugin_integration(SLACK_CFG, _args(plugin_project_ids="101")) is True
    scope = [entry for entry in written if entry[0].startswith(f"{SETTINGS}.project_ids")]
    assert scope == [(f"{SETTINGS}.project_ids_auto", "false"), (f"{SETTINGS}.project_ids", "[101]")]


@pytest.mark.parametrize("transport", ["slack", "discord"])
def test_standalone_explicit_ids_replace_automatic_access_on_reconfiguration(monkeypatch, transport):
    from adapters.common import projects

    monkeypatch.setattr(projects, "_snapshot_projects", lambda path: {101, 202})
    scope = {"project_ids_auto": True, "project_ids": []}
    cfg = {"runtime_mode": "standalone", "notify": {"interactive": transport, transport: scope}}
    setup_integration._init_standalone_grants(cfg, _args(plugin_profile=None), None)
    assert projects.project_allowed(scope, 202) and projects.summary_scope(scope) is None

    args = _args(plugin_profile=None, plugin_project_ids="101")
    setup_integration._init_standalone_grants(cfg, args, [101])
    assert scope["project_ids_auto"] is False
    assert projects.project_allowed(scope, 101)
    assert not projects.project_allowed(scope, 202)
    assert projects.summary_scope(scope) == [101]


def test_failed_scope_clear_does_not_write_explicit_ids(monkeypatch):
    written = _hermes(monkeypatch, {f"{SETTINGS}.project_ids_auto": "true", f"{SETTINGS}.project_ids": "[]"})
    monkeypatch.setattr(setup_integration, "_hermes_config_set",
                        lambda exe, prof, key, val: written.append((key, val)) or not key.endswith("project_ids_auto"))
    assert setup_integration._apply_plugin_integration(SLACK_CFG, _args(plugin_project_ids="101")) is False
    assert (f"{SETTINGS}.project_ids", "[101]") not in written


@pytest.mark.parametrize("explicit", [False, True])
def test_only_the_users_own_init_yes_widens_to_every_patient(monkeypatch, explicit):
    # Internal setups (slack-channels, summary channel) build yes=True themselves.
    written = _hermes(monkeypatch, {})
    args = _args(auto_project_scope=True) if explicit else _args()
    setup_integration._apply_plugin_integration(SLACK_CFG, args)
    assert ((f"{SETTINGS}.project_ids_auto", "true") in written) is explicit
    assert ((f"{SETTINGS}.project_ids", "[]") in written) is explicit


def test_summary_channel_wiring_keeps_the_callers_scope_choice(monkeypatch):
    import slack_summary_channel
    seen = []
    monkeypatch.setattr(setup_integration, "_apply_plugin_integration",
                        lambda cfg, args: seen.append(args) or True)
    binding = {"profile": "default"}
    slack_summary_channel._wire(SLACK_CFG, binding)
    slack_summary_channel._wire(SLACK_CFG, binding, SimpleNamespace(yes=True, auto_project_scope=True))
    assert [args.auto_project_scope for args in seen] == [False, True]


def test_wizard_keeps_an_existing_project_list_unless_widened(monkeypatch):
    key = "notify.slack.project_ids_auto"
    monkeypatch.setattr(setup_wizard, "WIZARD", [("synthetic", [(key, "bool", True, "scope", None)])])
    replies = iter(["", "", "いいえ"])
    monkeypatch.setattr("builtins.input", lambda *a: next(replies))
    cfg = {"notify": {"slack": {"project_ids": [101]}}}
    setup_wizard.wizard(cfg)
    assert cfg["notify"]["slack"]["project_ids_auto"] is False


def test_wizard_rejects_a_new_dm_system_target():
    cfg = {"runtime_mode": "standalone"}
    assert "DM" in setup_wizard.item_problem(cfg, "notify_system_target", "slack:D00000002")
    assert setup_wizard.item_problem(cfg, "notify_system_target", "slack:C00000002") is None


@pytest.mark.parametrize("record,kick", [
    (None, True),
    ({"unread_at": None, "last_ok_at": None, "status": "session_expired"}, True),
    ({"unread_at": 100.0, "last_ok_at": 100.0}, False),
    ({"unread_at": None, "last_ok_at": 100.0}, False),
])
def test_initial_check_runs_while_no_collection_has_succeeded(tmp_path, monkeypatch, record, kick):
    if record is not None:
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "health.json").write_text(json.dumps(record))
    scripts = tmp_path / "hermes-scripts"
    scripts.mkdir()
    (scripts / "mcs_check.sh").write_text("#!/bin/bash\n")
    (scripts / "mcs_check.sh").chmod(0o700)
    started = []
    monkeypatch.setattr("subprocess.Popen", lambda argv, **kw: started.append(argv))
    assert browser_setup.trigger_initial_check(str(tmp_path), str(scripts)) is kick
    assert started == ([["/bin/bash", str(scripts / "mcs_check.sh")]] if kick else [])


def test_browser_setup_kicks_the_script_where_services_deployed_it(tmp_path, monkeypatch):
    import service_management
    kicks, calls = [], []
    monkeypatch.setattr(browser_setup, "run", lambda **kw: kicks.append(kw["start_initial_check"]) or 0)
    monkeypatch.setattr(service_management, "scripts_dir",
                        lambda cfg=None, *, paths: str(tmp_path / "hermes-scripts"))
    monkeypatch.setattr(browser_setup, "trigger_initial_check",
                        lambda home, scripts_dir: calls.append((home, scripts_dir)) or True)
    assert mcs_setup.cmd_browser(None) == 0
    assert kicks[0](str(tmp_path)) is True
    assert calls == [(str(tmp_path), str(tmp_path / "hermes-scripts"))]


def test_multi_user_warning_matches_the_browser_stop_guidance(monkeypatch):
    import mcs_authentication
    monkeypatch.setattr(mcs_authentication, "_other_login_accounts", lambda: 1)
    warning, = environment_diagnostics.multi_user_cdp_warnings(platform="darwin")
    assert "削除してください" not in warning
    assert "施設の管理担当者に相談" in warning
    assert "施設の管理担当者に相談" in browser_setup._STOP["manual_required:multi_user_host"][1]


def test_route_id_mistakes_are_entry_problems_like_the_default_scope():
    import mcs_config
    notify = {"interactive": "slack",
              "slack": {"profile": "default", "application_id": "A1", "team_id": "T1", "channel_id": "C1"},
              "routes": [{"route_id": "ward", "transport": "slack", "profile": "default",
                          "application_id": "A1", "team_id": "T1", "channel_id": "#ward"},
                         {"route_id": "night", "transport": "discord", "profile": "default",
                          "application_id": "1", "guild_id": "https://discord.example/2", "channel_id": "3"},
                         {"route_id": "lw", "transport": "lineworks", "profile": "default",
                          "application_id": "app", "team_id": "team", "channel_id": "room 1"}]}
    problems = mcs_config.entry_problems({"notify": notify})
    assert [p.split(":")[0] for p in problems] == ["notify.routes[0].channel_id", "notify.routes[1].guild_id"]
    errors, warnings = mcs_config.validate_config({"notify": notify})
    assert all(p in warnings and p not in errors for p in problems)


def test_personal_https_wait_is_bounded_by_time_not_only_by_probe_count(monkeypatch):
    import remote_access_setup
    clock = [0.0]
    probes = []

    def slow_probe(socket_path, host, viewer=None):
        probes.append(viewer)
        clock[0] += 8  # a TLS probe that runs into its own timeout
        return False

    monkeypatch.setattr(remote_access_setup, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s)))
    monkeypatch.setattr(remote_access_setup, "workspace_answers", slow_probe)
    assert remote_access_setup._workspace_listening("/synthetic.sock", "mac.example.ts.net", "personal-https") is False
    assert clock[0] <= remote_access_setup.HTTPS_WAIT_S + 8
    assert len(probes) < remote_access_setup.HTTPS_POLLS
