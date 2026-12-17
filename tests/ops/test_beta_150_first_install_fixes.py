"""Synthetic first-install regression tests for v1.5.0 beta readiness."""
from __future__ import annotations

import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest

import account_setup
import browser_setup
import environment_diagnostics
import ledger
import local_llm
import mcs_config
import mcs_setup
import patient_context_refresh_readiness as readiness
import remote_access_setup
import setup_integration
import setup_wizard
import slack_channel_setup
from mcs_standalone import __main__ as standalone_cli


def test_empty_attachment_message_ready_when_ocr_unset_or_disabled(tmp_path):
    store = ledger.Ledger(str(tmp_path / "synthetic.db"))
    try:
        store.ensure_patient(1)
        body_html = ""
        content_hash = hashlib.sha256(body_html.encode("utf-8")).hexdigest()
        with store.db:
            store.db.execute(
                "INSERT INTO messages(message_id,project_id,parent_id,sender_name,body_html,body_text,"
                "body_state,content_hash,created_at,fetched_at) VALUES(10,1,NULL,'合成','', '', 'full', ?, 100, 100)",
                (content_hash,),
            )
            store.db.execute(
                "INSERT INTO attachments(attachment_id,message_id,project_id,filename,state) "
                "VALUES('att-1',10,1,'synthetic.pdf','pending')"
            )
        row = store.db.execute("SELECT * FROM messages WHERE message_id=10").fetchone()
        policy = {"mode": "off", "summary_mode": "off"}
        deadline = readiness.patient_context_refresh_state.time.monotonic() + 60.0
        for cfg in ({}, {"attachment_ocr": {"enabled": False}}):
            assert readiness._message_ready_scoped(
                store, row, cfg, policy, deadline=deadline, attachment_mode="off", material=False
            ) is True
        assert readiness._message_ready_scoped(
            store, row, {"attachment_ocr": {"enabled": True}}, policy,
            deadline=deadline, attachment_mode="off", material=False,
        ) is False
        assert readiness._message_ready_scoped(
            store, row, {"attachment_ocr": "corrupt"}, policy,
            deadline=deadline, attachment_mode="invalid", material=False,
        ) is False
    finally:
        store.close()


def test_local_llm_chat_sends_zero_presence_penalty_by_default():
    captured = {}

    def fake_request(endpoint, method, body, timeout, deadline=None):
        captured.update(body)
        return 200, {}, json.dumps({"choices": [{"message": {"content": '{"ok":true}'}}]}).encode("utf-8")

    reply = local_llm.chat(
        "synthetic prompt",
        endpoint="http://127.0.0.1:8080/v1/chat/completions",
        model="Qwen4-35B-A3B-UD-IQ4_XS",
        timeout=5,
        request_fn=fake_request,
    )
    assert reply == '{"ok":true}'
    assert captured["presence_penalty"] == 0.0
    assert captured["temperature"] == 0


def test_multi_user_cdp_warnings_only_warn_on_darwin_with_other_users(monkeypatch):
    import mcs_authentication

    monkeypatch.setattr(mcs_authentication, "_other_login_accounts", lambda: 2)
    assert environment_diagnostics.multi_user_cdp_warnings(platform="linux") == []
    warnings = environment_diagnostics.multi_user_cdp_warnings(platform="darwin")
    assert len(warnings) == 1 and "manual_required:multi_user_host" in warnings[0] and "2件" in warnings[0]
    monkeypatch.setattr(mcs_authentication, "_other_login_accounts", lambda: 0)
    assert environment_diagnostics.multi_user_cdp_warnings(platform="darwin") == []


def test_direct_https_allows_route_settings_while_readonly_viewers_reject_it():
    host = "mac-mini.example.ts.net"
    base = {"mcs_login_id": "synthetic", "notify_target": "off"}
    direct = {"tailnet_host": host, "viewer": "personal", "https_identity": "a" * 64,
              "route_settings": "/private/route.json"}
    assert not any(
        e.startswith("remote_access")
        for e in mcs_config.validate_config({**base, "remote_access": direct})[0]
    )
    for readonly in (
        {"tailnet_host": host, "viewer": "personal", "route_settings": "/private/route.json"},
        {"tailnet_host": host, "viewer": "staff", "route_settings": "/private/route.json"},
    ):
        assert any(
            e.startswith("remote_access")
            for e in mcs_config.validate_config({**base, "remote_access": readonly})[0]
        )
    import tailnet_https
    assert remote_access_setup.HTTPS_POLLS * remote_access_setup.POLL_S > tailnet_https.CERT_TIMEOUT_S


def test_validate_notify_and_system_target_reject_common_human_id_mistakes():
    bad_slack = {
        "interactive": "slack",
        "slack": {
            "profile": "default",
            "application_id": "A123",
            "team_id": "T123",
            "channel_id": "#mcs-notify",
            "allowed_user_ids": ["@yamada"],
        },
    }
    errs = mcs_config.validate_notify(bad_slack)
    assert any("notify.slack.channel_id" in e for e in errs)
    assert any("notify.slack.allowed_user_ids" in e for e in errs)

    dm_system = {
        "runtime_mode": "standalone",
        "notify_target": "slack:C00000001",
        "notify_system_target": "slack:D00000002",
    }
    assert any("notify_system_target" in e for e in mcs_config.validate_standalone(dm_system))
    assert mcs_config.validate_standalone({"runtime_mode": "standalone", "notify_target": "slack:D00000002"}) == []


def test_wizard_defaults_and_hermes_auto_project_ids(monkeypatch):
    items = {key: default for _, group in setup_wizard.WIZARD for key, _, default, *_ in group}
    assert items["notify.slack.profile"] == "default"
    assert items["notify.discord.profile"] == "default"
    assert items["notify.slack.project_ids_auto"] is True
    assert items["notify.discord.project_ids_auto"] is True

    written = []
    monkeypatch.setattr("mcs_util.hermes_exe", lambda cfg: "/synthetic/hermes")
    monkeypatch.setattr("runtime_inspection.executable_available", lambda exe: True)
    monkeypatch.setattr(setup_integration, "_hermes_config_get", lambda *a, **k: "")
    monkeypatch.setattr(setup_integration, "_hermes_config_set",
                        lambda exe, prof, k, v: written.append((prof, k, v)) or True)
    monkeypatch.setattr(setup_integration, "_plugin_store_tokens", lambda *a, **k: False)
    answers = iter(["default", "U00000001", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    cfg = {"notify": {"interactive": "slack", "slack": {
        "profile": "default", "application_id": "A1", "team_id": "T1", "channel_id": "C1"}}}
    args = SimpleNamespace(yes=False, plugin_profile=None, plugin_user_ids=None,
                           plugin_chat_ids=None, plugin_role_ids=None, plugin_project_ids=None)
    assert setup_integration._apply_plugin_integration(cfg, args) is True
    assert ("default", f"{mcs_setup.PLUGIN_SETTINGS}.project_ids_auto", "true") in written
    assert ("default", f"{mcs_setup.PLUGIN_SETTINGS}.project_ids", "[]") in written


def test_fresh_standalone_credentials_skip_duplicate_confirm_prompt(monkeypatch):
    calls = []
    monkeypatch.setattr(
        setup_integration.subprocess, "run",
        lambda argv, **kw: calls.append((argv, kw)) or SimpleNamespace(returncode=0),
    )
    cfg = {"runtime_mode": "standalone", "notify_target": "slack:C00000001", "notify": {"interactive": "slack"}}
    args = SimpleNamespace(yes=False, _fresh_standalone_credentials={"slack"})
    assert setup_integration._init_standalone_connectors(cfg, args, True) is True
    assert len(calls) == 1
    assert "--yes" in calls[0][0]
    assert calls[0][1]["stdin"] == subprocess.DEVNULL


def test_slack_setup_worker_pending_gives_worker_guidance(capsys):
    assert slack_channel_setup.report_problem(ValueError("slack_setup_worker_pending")) == 1
    out = capsys.readouterr().out
    assert "slack_setup_worker_pending" in out
    assert "--discard-hold" not in out


def test_browser_setup_accepts_japanese_yes_and_triggers_initial_check(tmp_path, monkeypatch, capsys):
    import mcs_util

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"mcs_login_id": "synthetic", "notify_target": "off",
                                    "install_args": ["--with-tailscale"]}))
    cfg_path.chmod(0o600)
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_util, "CONF_PATH", str(cfg_path))
    monkeypatch.setattr("config_edit.mcs_util.CONF_PATH", str(cfg_path))
    chrome = tmp_path / "chrome"
    chrome.write_text("")
    triggered = []

    class StubAdapter:
        def open_browser_session(self, profile_dir, chrome_bin):
            return "ok"

        def self_profile(self):
            return {"sender_id": 77, "name": "合成薬局", "organizations": ["合成薬局"]}

    answers = iter(["invalid", "はい"])
    rc = browser_setup.run(
        adapter=StubAdapter(),
        ask=lambda _p: next(answers),
        platform="darwin",
        chrome_bin=str(chrome),
        profile_dir=str(tmp_path / "profile"),
        start_initial_check=lambda home: triggered.append(home) or True,
    )
    assert rc == 0
    assert json.loads(cfg_path.read_text())["mcs_account_user_id"] == 77
    assert triggered == [str(tmp_path)]
    assert "初回のデータ収集をバックグラウンドで開始しました" in capsys.readouterr().out


def test_account_setup_admin_self_connect_failure_offers_qr_fallback(tmp_path, monkeypatch):
    calls = []
    remote = {"tailnet_host": "mac-mini.example.ts.net", "viewer": "personal", "https_identity": "b" * 64}
    states = iter(["empty", "ready"])
    monkeypatch.setattr(account_setup, "_administrator_state", lambda *a, **k: next(states))

    def fake_enroll(**kw):
        calls.append(kw)
        return 1 if kw.get("open_here") else 0

    answers = iter(["1", "1", ""])
    rc = account_setup._setup_administrator(
        tmp_path, remote,
        owner=lambda _h: "admin@example.invalid",
        reload_cfg=lambda: {"remote_access": remote},
        enroll=fake_enroll,
        ask=lambda _p: next(answers),
        out=lambda _m: None,
    )
    assert rc == 0
    assert len(calls) == 2
    assert calls[0]["open_here"] is True and calls[0]["qr"] is False
    assert calls[1]["open_here"] is False and calls[1]["qr"] is True


def test_standalone_check_allows_missing_tokens_only_when_not_required(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    (tmp_path / "data").mkdir(mode=0o700)
    cfg = {
        "runtime_mode": "standalone",
        "mcs_login_id": "synthetic",
        "notify_target": "slack:C00000001",
        "notify": {
            "interactive": "slack",
            "slack": {
                "profile": "default",
                "application_id": "A00000001",
                "team_id": "T00000001",
                "channel_id": "C00000001",
                "allowed_user_ids": ["U00000001"],
                "project_ids_auto": True,
                "project_ids": [],
            },
        },
    }
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg))
    cfg_path.chmod(0o600)
    monkeypatch.setattr(standalone_cli, "_sdk_problem", lambda: None)
    assert standalone_cli.check(str(tmp_path), require_credentials=False) == 0
    with pytest.raises(standalone_cli.config.ConfigError, match="credentials_missing"):
        standalone_cli.check(str(tmp_path), require_credentials=True)
