"""Exercise selected setup through init and its real config publication, with synthetic destinations."""
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

import api_key_setup
import external_transfer
import lifecycle_io
import mcs_setup
import mcs_tenant
import tenant_enrollment
import mcs_util
import notify_spool
import service_management
import setup_wizard
import slack_channel_setup
import slack_summary_channel
from mcs_setup_testkit import _init_env


def _connected():
    return {"runtime_mode": "standalone", "mcs_login_id": "synthetic-login", "mcs_account_user_id": 77,
            "notify_target": "slack:C000000098", "notify_system_target": "slack:C000000099",
            "notify": {"interactive": "slack", "slack": {
                "profile": "synthetic", "application_id": "A000000001", "team_id": "T000000001",
                "channel_id": "C000000098", "allowed_user_ids": ["U000000001"], "project_ids": [1]}},
            "optional_features": {"csdc": True}, "trickle_pages": 7}


def _select(monkeypatch, tmp_path, cfg, *sections, answer="はい", through_menu=False):
    """Use the real save prompt and isolate interactive follow-ups from the host."""
    _init_env(monkeypatch, tmp_path, cfg or {})
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    path = tmp_path / "c.json"
    if cfg is None:
        path.unlink()
    for name, _label in api_key_setup.KEYS:
        monkeypatch.delenv(name, raising=False)

    def select(draft):
        if cfg is None:
            draft.update(mcs_login_id="synthetic-login", notify_target="off")
        if "collection" in sections:
            draft["trickle_pages"] = 9
        return setup_wizard.Selection(step=1, sections=frozenset(sections))

    def confirm(prompt):
        if "setup.save" in prompt:
            return answer
        assert through_menu
        name = prompt.split("設定項目: ", 1)[1].split()[0].rstrip(":")
        if name == "setup_detail":
            return "3"
        if name == "setup_sections":
            return ",".join(str(tuple(setup_wizard.SECTIONS).index(section) + 1) for section in sections)
        assert name in setup_wizard.SECTIONS["collection"][1]
        return "9" if name == "trickle_pages" else ""

    if not through_menu:
        monkeypatch.setattr(setup_wizard, "wizard", select)
    monkeypatch.setattr("builtins.input", confirm)
    monkeypatch.setattr(mcs_setup.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(mcs_setup.sys.stdout, "isatty", lambda: True)
    for module, names in (
        (setup_wizard, ("wizard_drug_map", "wizard_optional_features", "offer_sdc_enrollment")),
        (mcs_setup.getpass, ("getpass",)),
        (lifecycle_io, ("store_keychain",)),
        (api_key_setup, ("run",)),
        (slack_channel_setup, ("run_setup", "stage_config", "applied", "finish_runtime")),
        (slack_summary_channel, ("run_setup", "applied")),
        (mcs_setup, ("_apply_plugin_integration", "_init_standalone_connectors", "_finish_summary_channel",
                     "_offer_browser_sign_in", "_offer_account_flow", "cmd_accounts", "cmd_browser")),
        (notify_spool, ("publish_flags",)),
        (service_management, ("sync_gateway",)),
    ):
        for name in names:
            monkeypatch.setattr(module, name, Mock(side_effect=AssertionError(f"unexpected {name} during selected init")))
    return path


@pytest.mark.parametrize("mode, environment, registered", [
    ("standalone", False, False), ("standalone", True, False), ("standalone", True, True), ("hermes", True, False)])
def test_collection_keeps_connected_slack_and_existing_credentials(
        monkeypatch, tmp_path, capsys, mode, environment, registered):
    cfg = _connected()
    cfg.update(runtime_mode=mode, self_posts=False, clinical_metadata=False, deep_history=True, discover_archived=False)
    path = _select(monkeypatch, tmp_path, cfg, "collection", through_menu=True)
    if mode == "hermes":
        monkeypatch.setattr(mcs_util, "hermes_exe", lambda cfg: "synthetic-hermes")
        monkeypatch.setattr(mcs_setup.runtime_inspection, "executable_available", lambda exe: True)
    if registered:
        tenant_enrollment.enroll(tmp_path, cfg)
    tenant = mcs_tenant.tenant_id(tmp_path)
    env = tmp_path / ".env"
    original = b"MCS_PASSWORD=synthetic-saved\nTYPESAFE_API_KEY=synthetic-saved-key\n"
    env.write_bytes(original)
    env.chmod(0o600)
    if environment:
        monkeypatch.setenv("MCS_SETUP_PASSWORD", "synthetic-new-password")
        for name, _label in api_key_setup.KEYS:
            monkeypatch.setenv(name, "synthetic-new-key")
    assert mcs_setup.main(["init"]) == 0
    assert json.loads(path.read_text()) == {**cfg, "trickle_pages": 9}
    assert env.read_bytes() == original
    assert mcs_tenant.tenant_id(tmp_path) == tenant
    output = capsys.readouterr().out
    assert "mcs setup guide" in output and "mcs setup postinstall" in output
    assert "mcs setup browser" not in output and "synthetic-new" not in output


@pytest.mark.parametrize("confirmed,sections", [
    (False, ("collection",)), (True, ("collection",)), (True, ("collection", "keys"))])
def test_first_login_only_stores_the_confirmed_password(monkeypatch, tmp_path, capsys, confirmed, sections):
    path = _select(monkeypatch, tmp_path, None, *sections)
    if "keys" in sections:
        def keep_keys(home, *, admission):
            assert external_transfer.status(home) == external_transfer.PENDING
            assert admission()
            return 0
        monkeypatch.setattr(api_key_setup, "run", keep_keys)
    monkeypatch.setenv("TYPESAFE_API_KEY", "invalid unselected key")
    monkeypatch.setenv("MCS_OPENAI_API_KEY", "synthetic-new-key")
    password = Mock(return_value="synthetic-password")
    keychain = Mock(return_value=True)
    monkeypatch.setattr(setup_wizard, "confirm_login_id", lambda login: confirmed)
    monkeypatch.setattr(mcs_setup.getpass, "getpass", password)
    monkeypatch.setattr(lifecycle_io, "store_keychain", keychain)
    result = mcs_setup.main(["init"])
    output = capsys.readouterr().out
    assert "synthetic-password" not in output and "synthetic-new-key" not in output
    env = tmp_path / ".env"
    if not confirmed:
        assert result == 1 and not path.exists() and not env.exists()
        assert not mcs_tenant.registration_started(tmp_path)
        password.assert_not_called()
        keychain.assert_not_called()
        return
    assert result == 0 and mcs_tenant.binding_required(tmp_path)
    assert json.loads(path.read_text())["trickle_pages"] == 9
    password.assert_called_once()
    keychain.assert_called_once_with("synthetic-login", "synthetic-password")
    assert mcs_util.env_value("MCS_PASSWORD", paths=[env], check_env=False) == "synthetic-password"
    assert all(name not in env.read_text() for name, _label in api_key_setup.KEYS)
    assert "mcs setup browser" in output


@pytest.mark.parametrize("section", ["dictionary", "keys", "guidance", "notifications"])
def test_only_selected_follow_up_runs(monkeypatch, tmp_path, capsys, section):
    cfg = _connected()
    cfg["install_args"] = ["--with-tailscale"]
    path = _select(monkeypatch, tmp_path, cfg, "collection", section)
    monkeypatch.setenv("MCS_OPENAI_API_KEY", "synthetic-new-key")
    action = Mock(return_value=0)
    if section == "dictionary":
        monkeypatch.setattr(setup_wizard, "wizard_drug_map", action)
    elif section == "keys":
        monkeypatch.setattr(api_key_setup, "run", action)
    elif section == "guidance":
        monkeypatch.setattr(setup_wizard, "wizard_optional_features", Mock())
        monkeypatch.setattr(setup_wizard, "offer_sdc_enrollment", action)
    else:
        monkeypatch.setattr(slack_channel_setup, "run_setup", Mock(side_effect=lambda home, draft, args: draft))
        for name in ("stage_config", "applied", "finish_runtime"):
            monkeypatch.setattr(slack_channel_setup, name, Mock())
        monkeypatch.setattr(mcs_setup, "_apply_plugin_integration", lambda cfg, args: True)
        action.return_value = True
        monkeypatch.setattr(mcs_setup, "_init_standalone_connectors", action)
        monkeypatch.setattr(notify_spool, "publish_flags", Mock())
    assert mcs_setup.main(["init"]) == 0
    action.assert_called_once()
    if section == "guidance":
        setup_wizard.wizard_optional_features.assert_called_once()
    if section == "notifications":
        slack_channel_setup.run_setup.assert_called_once()
        slack_channel_setup.finish_runtime.assert_called_once()
        notify_spool.publish_flags.assert_called_once()
    assert json.loads(path.read_text()) == {**cfg, "trickle_pages": 9}
    assert "mcs setup accounts" in capsys.readouterr().out.partition("設定ファイルを保存しました")[2]
    assert not (tmp_path / ".env").exists()


@pytest.mark.parametrize("answers,status,saved", [
    (["2", "2", "2"], 0, False),
    (["1", "0"], 0, False),
    (["1", "2", "2", "2"], 0, False),
    (["1", "2", "2", KeyboardInterrupt()], 130, False),
    (["1", "2", "2", "1"], 0, True),
])
def test_selected_keys_only_save_confirmed_provider_input(monkeypatch, tmp_path, capsys, answers, status, saved):
    cfg = _connected()
    run = api_key_setup.run
    path = _select(monkeypatch, tmp_path, cfg, "keys")
    monkeypatch.setattr(api_key_setup, "run", run)
    env = tmp_path / ".env"
    original = (b"MCS_PASSWORD=synthetic-password\nMCS_OPENAI_API_KEY=synthetic-retained\n"
                b"TYPESAFE_API_KEY=synthetic-original\n")
    env.write_bytes(original)
    env.chmod(0o600)
    for name, _label in api_key_setup.KEYS:
        monkeypatch.setenv(name, "synthetic-ambient")
    monkeypatch.setattr("builtins.input", Mock(side_effect=["はい", *answers]))
    monkeypatch.setattr(api_key_setup.getpass, "getpass", Mock(return_value="synthetic-entered"))
    assert mcs_setup.main(["init", "--sections", "keys"]) == status
    assert json.loads(path.read_text()) == cfg
    assert env.read_bytes() == (original.replace(b"synthetic-original", b"synthetic-entered") if saved else original)
    out = capsys.readouterr().out
    assert "AI利用先: openai" in out and "環境変数のAPIキーは取り込みません" in out
    for secret in ("synthetic-original", "synthetic-retained", "synthetic-ambient", "synthetic-entered"):
        assert secret not in out


@pytest.mark.parametrize("when", ["confirmation", "after_publication"])
def test_facility_approval_after_preview_cannot_authorize_selected_keys(monkeypatch, tmp_path, capsys, when):
    cfg = _connected()
    path = _select(monkeypatch, tmp_path, cfg, "collection", "keys")
    before = path.read_bytes()
    env = tmp_path / ".env"
    original = b"MCS_OPENAI_API_KEY=synthetic-original\n"
    env.write_bytes(original)
    env.chmod(0o600)
    external_transfer.require(tmp_path)

    def approve():
        external_transfer.acknowledge(by="synthetic-reviewer", reason="synthetic-review", services=["openai"],
                                      confirm_human=True, root=tmp_path)

    if when == "confirmation":
        def confirm(prompt):
            assert "setup.save" in prompt
            approve()
            return "はい"
        monkeypatch.setattr("builtins.input", confirm)
    else:
        save = mcs_setup._init_save_config
        def approve_after_save(*args, **kwargs):
            save(*args, **kwargs)
            approve()
        monkeypatch.setattr(mcs_setup, "_init_save_config", approve_after_save)

    assert mcs_setup.main(["init"]) == 1
    out = capsys.readouterr().out
    assert external_transfer.HOLD_CODE in out and "synthetic-review" not in out
    assert env.read_bytes() == original and "synthetic-original" not in out
    if when == "confirmation":
        assert path.read_bytes() == before
        assert "設定・辞書・認証情報は保存していません" in out
    else:
        assert json.loads(path.read_text()) == {**cfg, "trickle_pages": 9}
        assert "APIキーは保存していません" in out
        assert "mcs setup init --sections collection,keys" in out


@pytest.mark.parametrize("change", ["before_prompt", "during_input", "facility_review", "after_replace"])
def test_selected_keys_stay_bound_to_the_saved_settings(monkeypatch, tmp_path, capsys, change):
    cfg = _connected()
    run = api_key_setup.run
    path = _select(monkeypatch, tmp_path, cfg, "keys")
    monkeypatch.setattr(api_key_setup, "run", run)
    env = tmp_path / ".env"
    original = b"TYPESAFE_API_KEY=synthetic-original\n"
    env.write_bytes(original)
    env.chmod(0o600)
    changed = {**cfg, "cloud_llm": {"provider": "openai", "project_ids": [2], "daily_cost_limit_usd": 3}}

    if change == "before_prompt":
        save = mcs_setup._init_save_config
        def replace_config(*args, **kwargs):
            save(*args, **kwargs)
            path.write_text(json.dumps(changed))
        monkeypatch.setattr(mcs_setup, "_init_save_config", replace_config)
    if change == "after_replace":
        write = api_key_setup.safe_io.atomic_write
        def change_after_write(destination, *args, **kwargs):
            write(destination, *args, **kwargs)
            if str(destination) == str(env):
                path.write_text(json.dumps(changed))
        monkeypatch.setattr(api_key_setup.safe_io, "atomic_write", change_after_write)

    def enter(_):
        assert change != "before_prompt"
        if change == "during_input":
            path.write_text(json.dumps(changed))
        if change == "facility_review":
            external_transfer.require(tmp_path)
        return "synthetic-entered"

    monkeypatch.setattr("builtins.input", Mock(side_effect=["はい", "1", "2", "2", "1"]))
    monkeypatch.setattr(api_key_setup.getpass, "getpass", enter)
    assert mcs_setup.main(["init", "--sections", "keys"]) == 1
    assert json.loads(path.read_text()) == (cfg if change == "facility_review" else changed)
    out = capsys.readouterr().out
    assert "synthetic-entered" not in out and "synthetic-original" not in out
    if change == "after_replace":
        assert env.read_bytes() == b"TYPESAFE_API_KEY=synthetic-entered\n"
        assert "保存結果を確認できません" in out and "APIキーは保存していません" not in out
    else:
        assert env.read_bytes() == original
        assert "APIキーは保存していません" in out and "保存結果を確認できません" not in out


@pytest.mark.parametrize("stream", ["stdin", "stdout"])
@pytest.mark.parametrize("via_menu", [False, True])
def test_selected_save_requires_interactive_input_and_output(monkeypatch, tmp_path, capsys, stream, via_menu):
    cfg = {**_connected(), "care_team_metadata": True}
    path = _select(monkeypatch, tmp_path, cfg, "team", through_menu=True)
    before = path.read_bytes()
    monkeypatch.setattr(getattr(mcs_setup.sys, stream), "isatty", lambda: False)
    # The menu answers select course 3, team, off and save. The handoff only needs save.
    monkeypatch.setattr("builtins.input", Mock(side_effect=["3", "2", "2", "1"] if via_menu else ["1"]))
    args = [] if via_menu else ["--sections", "team", "--set", "care_team_metadata=false"]
    assert mcs_setup.main(["init", *args]) == 1
    out = capsys.readouterr().out
    assert "本人のターミナル" in out and "保存前の確認" not in out
    assert path.read_bytes() == before and not (tmp_path / ".env").exists()


@pytest.mark.parametrize("flags", [[], ["--notify-target", "off"], ["--set", "notify.slack.project_ids=[2]"]])
def test_notification_changes_require_selecting_notifications(monkeypatch, tmp_path, capsys, flags):
    cfg = _connected()
    if not flags:
        del cfg["notify_system_target"]  # Slack must create a separate operations channel.
    path = _select(monkeypatch, tmp_path, cfg, "collection")
    before = path.read_bytes()
    assert mcs_setup.main(["init", *flags]) == 1
    output = capsys.readouterr().out
    assert "外部通知" in output and "保存前の確認" not in output
    assert path.read_bytes() == before and not (tmp_path / ".env").exists()


def test_declining_save_cancels_even_selected_steps(monkeypatch, tmp_path):
    path = _select(monkeypatch, tmp_path, _connected(), "collection", "keys", "dictionary", "notifications", answer="")
    before = path.read_bytes()
    monkeypatch.setenv("MCS_OPENAI_API_KEY", "synthetic-new-key")
    assert mcs_setup.main(["init"]) == 130
    assert path.read_bytes() == before and not (tmp_path / ".env").exists()


def test_selected_init_cannot_switch_existing_login(monkeypatch, tmp_path, capsys):
    path = _select(monkeypatch, tmp_path, _connected(), "collection")
    before = path.read_bytes()
    assert mcs_setup.main(["init", "--login-id", "synthetic-other-login"]) == 1
    assert path.read_bytes() == before and not (tmp_path / ".env").exists()
    assert "保存前の確認" not in capsys.readouterr().out


@pytest.mark.parametrize("status", [1, 130])
def test_stopping_at_the_key_prompt_preserves_the_already_saved_config(monkeypatch, tmp_path, capsys, status):
    cfg = _connected()
    path = _select(monkeypatch, tmp_path, cfg, "collection", "keys", "notifications")
    for name in ("stage_config", "applied"):
        monkeypatch.setattr(slack_channel_setup, name, Mock())
    monkeypatch.setattr(slack_channel_setup, "run_setup", lambda home, draft, args: draft)
    def stop(home, *, admission):
        assert admission()
        return status
    monkeypatch.setattr(api_key_setup, "run", stop)
    assert mcs_setup.main(["init"]) == status
    assert json.loads(path.read_text()) == {**cfg, "trickle_pages": 9}
    assert not (tmp_path / ".env").exists()
    out = capsys.readouterr().out
    assert "外部通知の接続設定には進んでいません" in out and "初期設定は途中です" in out
    assert "mcs setup init --sections collection,notifications,keys" in out
    assert "APIキーの登録状況だけ" in out and "mcs setup api-keys" in out


def test_key_stop_never_offers_to_resume_without_the_original_grants(monkeypatch, tmp_path, capsys):
    cfg = {**_connected(), "runtime_mode": "hermes"}
    _select(monkeypatch, tmp_path, cfg, "notifications", "keys")
    monkeypatch.setattr(mcs_util, "hermes_exe", lambda cfg: "synthetic-hermes")
    monkeypatch.setattr(mcs_setup.runtime_inspection, "executable_available", lambda exe: True)
    monkeypatch.setattr(slack_channel_setup, "run_setup", lambda home, draft, args: draft)
    for name in ("stage_config", "applied"):
        monkeypatch.setattr(slack_channel_setup, name, Mock())
    monkeypatch.setattr(api_key_setup, "run", Mock(return_value=130))
    # Hermes would apply these only in the notification step that did not run.
    flags = ["--plugin-user-ids", "U000000777", "--plugin-project-ids", "9753108642"]
    assert mcs_setup.main(["init", *flags]) == 130
    report = capsys.readouterr().out.partition("設定ファイルを保存しました")[2]
    assert "mcs setup init --sections" not in report
    assert "--sections notifications,keys" in report and "元と同じ値" in report
    assert all(option in report for option in flags[::2])
    assert all(value not in report for value in flags[1::2])
    assert "--plugin-profile" not in report  # inferred by setup, not supplied by the operator
    assert "全患者" in report and "再開しないでください" in report


@pytest.mark.parametrize("runtime, explicit_users", [("standalone", True), ("hermes", True), ("hermes", False)])
def test_key_stop_preserves_grants_narrowed_in_the_wizard(
        monkeypatch, tmp_path, capsys, runtime, explicit_users):
    cfg = {**_connected(), "runtime_mode": runtime}
    users = ["U000000001", "U000000002"]
    cfg["notify"]["slack"]["allowed_user_ids"] = users
    path = _select(monkeypatch, tmp_path, cfg, "notifications", "keys")
    monkeypatch.setattr(mcs_util, "hermes_exe", lambda cfg: "synthetic-hermes")
    monkeypatch.setattr(mcs_setup.runtime_inspection, "executable_available", lambda exe: True)
    monkeypatch.setattr(slack_channel_setup, "run_setup", lambda home, draft, args: draft)
    for name in ("stage_config", "applied"):
        monkeypatch.setattr(slack_channel_setup, name, Mock())
    monkeypatch.setattr(api_key_setup, "run", Mock(return_value=130))
    answers = {"notify.slack.project_ids": "1", "notify.slack.allowed_user_ids": users[0]}

    def answer(prompt):
        if "setup.save" in prompt:
            return "はい"
        key = prompt.split("設定項目: ", 1)[1].split()[0].rstrip(":")
        return answers.pop(key, "")

    monkeypatch.setattr("builtins.input", answer)
    resume = ["init", "--sections", "notifications,keys"]
    flags = ["--plugin-project-ids", "1,2"]
    if explicit_users:
        flags += ["--plugin-user-ids", ",".join(users)]
    assert mcs_setup.main(resume + flags) == 130
    report = capsys.readouterr().out.partition("設定ファイルを保存しました")[2]
    assert all(value not in report for value in (*users, "1,2"))
    saved = json.loads(path.read_text())["notify"]["slack"]
    assert saved["allowed_user_ids"] == users[:1]
    if runtime == "hermes":
        assert answers == {"notify.slack.project_ids": "1"}
        assert "--plugin-project-ids（元と同じ値を指定）" in report
        assert "--plugin-user-ids（保存時に確認したSlackの操作担当者だけを指定" in report
        assert "mcs setup init --sections" not in report
        return
    assert not answers and saved["project_ids"] == [1] and saved["project_ids_auto"] is False
    assert "権限オプションを付けずに" in report and "--plugin-" not in report
    assert "mcs setup init --sections notifications,keys" in report
    # Reopen the real questions with the suggested command and keep every current value.
    assert mcs_setup.main(resume) == 130
    assert json.loads(path.read_text())["notify"]["slack"] == saved


@pytest.mark.parametrize("channels", ["regular", "summary", "both"])
def test_key_stop_distinguishes_prepared_slack_channels_from_later_steps(
        monkeypatch, tmp_path, capsys, channels):
    cfg = _connected()
    del cfg["notify_system_target"]
    del cfg["notify"]["slack"]["channel_id"]
    cfg["notify_target"] = "slack:new"
    if channels == "summary":
        cfg["notify"]["interactive"] = "off"
        cfg["notify_target"] = "off"
    if channels != "regular":
        cfg["periodic_summary"] = {"enabled": True, "target": "slack:new"}
    path = _select(monkeypatch, tmp_path, cfg, "notifications", "periodic", "keys")

    def prepare(home, draft, args):
        saved = deepcopy(draft)
        saved["notify"]["slack"]["channel_id"] = "C000000098"
        if channels == "summary":
            saved["periodic_summary"]["target"] = "slack:C000000098"
        else:
            saved.update(notify_target="slack:C000000098", notify_system_target="slack:C000000099")
            args.plugin_user_ids = "U000000001"
        return saved

    if channels == "summary":
        monkeypatch.setattr(slack_channel_setup, "run_setup", lambda home, draft, args: draft)
    owner = slack_summary_channel if channels == "summary" else slack_channel_setup
    monkeypatch.setattr(owner, "run_setup", prepare)
    monkeypatch.setattr(owner, "applied", Mock())
    monkeypatch.setattr(slack_channel_setup, "stage_config", Mock())
    monkeypatch.setattr(api_key_setup, "run", Mock(return_value=1))
    assert mcs_setup.main(["init"]) == 1
    owner.applied.assert_called_once()
    assert json.loads(path.read_text())["notify"]["slack"]["channel_id"] == "C000000098"
    report = capsys.readouterr().out.partition("設定ファイルを保存しました")[2]
    assert "Slackの認証情報の保存" in report and "チャンネルの作成、メンバーの招待" in report
    assert "新規作成を繰り返さない" in report and "通知設定の反映には進んでいません" in report
    assert ("まとめ配信用のSlackチャンネルの作成には進んでいません" in report) is (channels == "both")
    assert "外部通知の接続設定には進んでいません" not in report
    assert "mcs setup init --sections notifications,periodic,keys" in report
    assert "slack:new" not in report and "--plugin-user-ids" not in report
