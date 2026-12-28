"""Save confirmation uses selected synthetic settings before any setup writer."""
import copy
import json

import pytest

import lifecycle_io
import mcs_setup
import mcs_tenant
import tenant_enrollment
import setup_wizard
from test_mcs_setup import _init_env


def _assert_tenant_scope(output, *, registered=True):
    for line in ("1台のMacに登録できるのは1テナントです", "現在のテナント種別は「薬局」のみです",
                 "登録後はテナント種別・事業所・共有MCSアカウントを変更できません"):
        assert output.count(line) == 1
    assert "このMacは1つの薬局専用" not in output
    assert "事業所も職種も変更できません" not in output
    if registered:
        assert output.count("同じ職員の認証情報の更新も職員交代もできます") == 1
        assert "今回の設定変更では登録しません" not in output
    else:
        assert "未登録" in output and "今回の設定変更では登録しません" in output
        assert "未登録でも共有MCSアカウントは切り替えられません" in output
        assert "mcs setup init --register-device" in output
        assert "同じ職員の認証情報の更新も職員交代もできます" not in output


@pytest.mark.parametrize("answer,expected", [("", False), ("2", False), ("いいえ", False),
                                           ("1", True), ("はい", True)])
def test_save_requires_explicit_consent(monkeypatch, capsys, answer, expected):
    cfg = {"runtime_mode": "hermes", "notify_target": "slack:C12345678", "notify_system_target": "slack:C87654321",
           "notify": {"interactive": "slack", "slack": {"profile": "cards", "channel_id": "C11111111"}},
           "daily_digest": {"enabled": True, "include_names": False},
           "semantic": {"mode": "shadow", "project_ids": [101]},
           "unrelated_secret": "synthetic-secret-must-not-print"}
    before = copy.deepcopy(cfg)
    monkeypatch.setattr("builtins.input", lambda prompt: answer)
    assert setup_wizard.confirm_save(cfg, plugin_profile="serving-profile") is expected
    output = capsys.readouterr().out
    _assert_tenant_scope(output)
    for value in ("slack:C12345678", "slack:C87654321", "cards", "C11111111", "serving-profile", "Jev", "101",
                  "Keychain", ".env", "患者名", "投稿本文", "添付", "既読", "スタンプ", "空欄"):
        assert value in output
    sections = ["1. 実行方法と通知先", "2. 機能ごとの設定", "3. このMacでの処理と外部送信", "4. MCSへの操作"]
    assert [output.index(title) for title in sections] == sorted(output.index(title) for title in sections)
    assert "通知プレビュー: 患者名・発信者名を表示" in output
    assert "synthetic-secret-must-not-print" not in output
    assert "一覧の患者名: 表示しない" in output
    assert cfg == before


@pytest.mark.parametrize("profile,label", [(None, "未確定"), ("", "既定"), ("named", "named")])
def test_profile_unknown_is_distinct_from_explicit_default(monkeypatch, capsys, profile, label):
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack"}}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    assert setup_wizard.confirm_save(cfg, plugin_profile=profile) is False
    assert "Hermesへの接続設定・認証情報の保存先: " + label in capsys.readouterr().out


def test_slack_summary_without_system_target_shows_no_operational_target(monkeypatch, capsys):
    import environment_diagnostics
    cfg = {"notify_target": "discord:123456789012345678",
           "periodic_summary": {"enabled": True, "target": "slack:C12345678"}}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile=None)
    assert "動作状況・エラー通知先: なし" in capsys.readouterr().out
    assert any("運用通知は送られません" in warning
               for warning in environment_diagnostics.system_alert_target_warnings(cfg))
    assert environment_diagnostics.system_alert_target_warnings(
        {**cfg, "notify_system_target": "slack:C87654321"}) == []


def test_disabled_features_and_stamp_conditions_are_not_invented(monkeypatch, capsys):
    cfg = {"runtime_mode": "standalone", "notify_target": "slack:C123",
           "notify": {"interactive": "off"}, "drug_info_watch": False,
           "stamps": {"enabled": False}}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile="unused", key_presence={})
    output = capsys.readouterr().out
    for value in ("朝のまとめ通知: 無効", "意味解析: 対象プロジェクト 全対象", "意味解析判定器: local",
                  "このMacのAIで評価します。TypeSafeへは送りません。", "定期的な薬情報更新確認: 無効",
                  "MCSスタンプ送信: 現在の設定では無効", "独立接続"):
        assert value in output
    assert "外部Jevは未導入" in output and "意味解析はこのMacで継続します" in output
    assert "Jev APIへ送ります" not in output
    assert "外部Jev追加解析:" not in output
    assert "Hermesへの接続設定" not in output
    assert "この確認は個別のスタンプ操作の承認" in output


def test_explicit_jev_without_a_key_shows_local_processing_and_no_external_send(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save({"semantic": {"judge": "jev"}}, plugin_profile=None, key_presence={})
    output = capsys.readouterr().out
    assert "外部Jev追加解析: 未導入" in output and "意味解析はこのMacで継続します" in output


def test_stamp_availability_reuses_existing_gate(monkeypatch, capsys):
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack"},
           "stamps": {"operator": "slack:cards:U123", "account_user_id": 123}}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile="named")
    assert "設定上は利用可能。操作者の個別操作と承認記録" in capsys.readouterr().out


@pytest.mark.parametrize("viewer", [{}, {"viewer": "personal", "https_identity": "a" * 64}])
def test_save_preview_distinguishes_board_only_stamp_sending(monkeypatch, capsys, viewer):
    cfg = {"notify_target": "off", "notify": {"interactive": "off"}, "mcs_account_user_id": 123,
           "remote_access": {"tailnet_host": "synthetic.example.ts.net", **viewer},
           "stamps": {"operators": ["homecare:987"]}}
    before = copy.deepcopy(cfg)
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    assert not setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={})
    output = capsys.readouterr().out
    assert "まちそい: 設定上は利用可能" in output and "通知カード: カード通知を使用しません" in output
    assert "stamps.operators" in output and "homecare:<職員ID>" in output
    assert "homecare:987" not in output and "MCSスタンプ送信: 現在の設定では無効" not in output
    assert cfg == before


def test_stamp_summary_does_not_grant_board_access_to_card_users_or_readers():
    cfg = {"notify": {"interactive": "slack"}, "mcs_account_user_id": 123,
           "remote_access": {"tailnet_host": "synthetic.example.ts.net"},
           "stamps": {"operators": ["slack:T1:U1"]}}
    text = setup_wizard._stamp_summary(cfg)
    assert "通知カード: 設定上は利用可能" in text and "まちそい: 操作者の職員が未登録" in text
    cfg["stamps"]["operators"].append("homecare:8")
    assert setup_wizard._stamp_summary(cfg).count("設定上は利用可能") == 2
    for viewer in ("personal", "staff"):
        cfg["remote_access"]["viewer"] = viewer
        assert "まちそい: 閲覧専用" in setup_wizard._stamp_summary(cfg)
    del cfg["remote_access"]
    assert "書き込み可能な固定URLの設定が必要" in setup_wizard._stamp_summary(cfg)
    cfg["stamps"]["enabled"] = False
    assert "設定上は利用可能" not in setup_wizard._stamp_summary(cfg)


def test_lineworks_credentials_are_initialized_like_other_connectors(monkeypatch, capsys):
    cfg = {"runtime_mode": "standalone", "notify_target": "lineworks:synthetic-room",
           "notify": {"interactive": "lineworks"}}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile=None)
    output = capsys.readouterr().out
    assert "この手順では保存・初期化しません" not in output
    assert "Slack・Discord・LINE WORKSの認証情報と接続設定" in output


@pytest.mark.parametrize("budget,expected", [(0, "外部Jev追加解析: 無効"), (1, "機能ごとの許可条件がそろった場合")])
def test_jev_display_includes_qc_only_mode_and_budget(monkeypatch, capsys, budget, expected):
    cfg = {"notify_target": "slack:C123", "semantic": {
        "mode": "assist", "extract_qc": "annotate", "daily_request_budget": budget, "project_ids": [101]}}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={"jev": True})
    assert expected in capsys.readouterr().out


def test_jev_display_stays_disabled_when_semantic_mode_is_off(monkeypatch, capsys):
    cfg = {"notify_target": "slack:C123", "semantic": {
        "mode": "off", "extract_qc": "annotate", "daily_request_budget": 1, "project_ids": [101]}}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile=None)
    assert "外部Jev追加解析: 無効" in capsys.readouterr().out


@pytest.mark.parametrize("block,daily,monthly", [
    ({}, "40 USD", "360 USD"),
    ({"mode": "off", "daily_cost_limit_usd": 0, "monthly_cost_limit_usd": 2}, "0 USD", "2 USD"),
    ({"daily_cost_limit_usd": None, "monthly_cost_limit_usd": None}, "上限なし", "上限なし"),
])
def test_save_confirmation_shows_effective_provider_defaults_without_pinning(monkeypatch, capsys, block, daily, monthly):
    cfg = {"notify_target": "slack:C123", "cloud_llm": block}
    before = copy.deepcopy(cfg)
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    assert setup_wizard.confirm_save(cfg, plugin_profile=None,
                                     key_presence={"jev": True, "anthropic": True}) is False
    output = capsys.readouterr().out
    assert f"外部AI合計費用上限: 1日 {daily} / 1か月 {monthly}" in output
    assert "Jev設定: mode=assist" in output and "1日の外部Jev要求上限 10000" in output
    assert cfg == before


def _existing_slack_settings():
    # Already-separated text destinations need no provisioning or credential lookup.
    return {"mcs_login_id": "synthetic", "notify_target": "slack:C12345678",
            "notify_system_target": "slack:C87654321", "trickle_pages": 7,
            "notify": {"interactive": "off", "slack": {
                "profile": "synthetic", "application_id": "A12345678", "team_id": "T12345678",
                "channel_id": "C12345678", "allowed_user_ids": ["U12345678"]}}}


def test_wizard_only_collects_settings_and_returns_dictionary_step(monkeypatch, tmp_path):
    cfg = _existing_slack_settings()
    prompts = set()

    def keep_once(prompt):
        assert prompt not in prompts, "wizard repeated a prompt without a usable default"
        prompts.add(prompt)
        return ""

    monkeypatch.setattr("builtins.input", keep_once)
    monkeypatch.setattr(setup_wizard, "wizard_drug_map", lambda *a, **k: pytest.fail("dictionary write"))
    step = setup_wizard.wizard(cfg)
    assert type(step) is int and step > 1
    assert cfg["trickle_pages"] == 7
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("answer", ["", "2", "q", EOFError, KeyboardInterrupt])
def test_decline_or_interrupt_precedes_all_writers(monkeypatch, tmp_path, answer):
    cfg = _existing_slack_settings()
    _init_env(monkeypatch, tmp_path, cfg)
    original = json.dumps(cfg).encode()
    config = tmp_path / "c.json"
    config.write_bytes(original)
    env = tmp_path / ".env"
    env.write_bytes(b"SYNTHETIC=keep\n")
    monkeypatch.setattr(setup_wizard, "wizard", lambda cfg, **kwargs: cfg.update(trickle_pages=2) or 4)

    def respond(prompt):
        if isinstance(answer, type):
            raise answer
        return answer

    monkeypatch.setattr("builtins.input", respond)
    monkeypatch.setattr(setup_wizard, "wizard_drug_map", lambda *a, **k: pytest.fail("dictionary write"))
    monkeypatch.setattr(mcs_setup, "_init_store_secrets", lambda *a: pytest.fail("secret write"))
    monkeypatch.setattr(lifecycle_io, "store_keychain", lambda *a: pytest.fail("keychain write"))
    monkeypatch.setattr(lifecycle_io, "write_env", lambda *a: pytest.fail("env write"))
    monkeypatch.setattr(tenant_enrollment, "enroll", lambda *a: pytest.fail("tenant enrollment"))
    monkeypatch.setattr(mcs_setup, "_init_save_config", lambda *a: pytest.fail("config write"))
    monkeypatch.setattr(mcs_setup, "_apply_plugin_integration", lambda *a: pytest.fail("Hermes write"))
    assert mcs_setup.main(["init"]) == 130
    assert config.read_bytes() == original
    assert env.read_bytes() == b"SYNTHETIC=keep\n"
    assert not (tmp_path / "data").exists()


def test_consent_precedes_dictionary_secrets_config_and_integration(monkeypatch, tmp_path):
    cfg = _existing_slack_settings()
    _init_env(monkeypatch, tmp_path, cfg)
    order = []
    monkeypatch.setattr(setup_wizard, "wizard", lambda cfg, **kwargs: 4)
    monkeypatch.setattr(setup_wizard, "confirm_save", lambda *a, **k: order.append("confirm") or True)
    monkeypatch.setattr(setup_wizard, "wizard_drug_map", lambda *a, **k: order.append("dictionary"))
    monkeypatch.setattr(mcs_setup, "_init_store_secrets", lambda *a: order.append("secrets"))
    original_write = mcs_setup._init_save_config

    def save(*args, **kwargs):
        order.append("config")
        return original_write(*args, **kwargs)

    monkeypatch.setattr(mcs_setup, "_init_save_config", save)
    monkeypatch.setattr(mcs_setup, "_apply_plugin_integration", lambda *a: order.append("integration") or True)
    assert mcs_setup.main(["init"]) == 0
    assert order == ["confirm", "dictionary", "secrets", "config", "integration"]
    assert json.loads((tmp_path / "c.json").read_text())["trickle_pages"] == 7


@pytest.mark.parametrize("register", [False, True])
def test_yes_preserves_no_new_questions_contract(monkeypatch, tmp_path, capsys, register):
    _init_env(monkeypatch, tmp_path, _existing_slack_settings())
    monkeypatch.setattr(setup_wizard, "wizard", lambda *a, **k: pytest.fail("wizard question"))
    monkeypatch.setattr(setup_wizard, "confirm_save", lambda *a, **k: pytest.fail("new consent question"))
    monkeypatch.setattr(setup_wizard, "wizard_drug_map", lambda *a, **k: pytest.fail("dictionary question"))
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("input question"))
    flags = ["--register-device"] if register else []
    assert mcs_setup.main(["init", "--yes", *flags]) == 0
    assert mcs_tenant.binding_required(tmp_path) is register
    _assert_tenant_scope(capsys.readouterr().out, registered=register)


def test_device_registration_cannot_be_abbreviated(capsys):
    with pytest.raises(SystemExit) as error:
        mcs_setup.build_parser().parse_args(["init", "--yes", "--register"])
    assert error.value.code == 2
    assert "認識できない引数" in capsys.readouterr().err


@pytest.mark.parametrize("case", ["new", "mismatch", "recover", "wrong-recovery", "legacy", "register"])
def test_interactive_initial_login_and_legacy_registration(monkeypatch, tmp_path, capsys, case):
    import api_key_setup

    login = "synthetic-private-login"
    cfg = {"mcs_login_id": login, "mcs_account_user_id": 434521, "notify_target": "local"}
    _init_env(monkeypatch, tmp_path, cfg)
    path = tmp_path / "c.json"
    if case in ("recover", "wrong-recovery"):
        tenant_enrollment.enroll(tmp_path, cfg)
    if case not in ("legacy", "register"):
        path.unlink()
    previous = mcs_tenant.tenant_id(tmp_path)
    prompts, writes = [], []

    def hidden(prompt):
        assert login not in prompt
        confirm = "setup.confirm_login_id" in prompt
        assert confirm or "mcs_login_id" in prompt
        prompts.append("confirm" if confirm else "login")
        if case == "wrong-recovery" or case == "mismatch" and confirm:
            return "synthetic-wrong-login"
        return "" if case in ("legacy", "register") else login

    def answer(prompt):
        assert "ログインID" not in prompt and login not in prompt
        if "setup.save" in prompt:
            prompts.append("save")
            return "はい"
        return ""

    monkeypatch.setattr(mcs_setup.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(mcs_setup.getpass, "getpass", hidden)
    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(setup_wizard, "wizard_optional_features", lambda _: None)
    monkeypatch.setattr(setup_wizard, "wizard_drug_map", lambda *a, **k: writes.append("dictionary"))
    monkeypatch.setattr(mcs_setup, "_init_store_secrets", lambda *_: writes.append("credentials"))
    monkeypatch.setattr(api_key_setup, "is_terminal", lambda: False)
    monkeypatch.setattr(mcs_setup, "_offer_browser_sign_in", lambda: None)
    monkeypatch.setattr(mcs_setup, "_offer_account_flow", lambda cfg: None)
    flags = ["--register-device"] if case == "register" else []
    result = mcs_setup.main(["init", "--set", "self_posts=true", *flags])
    output = capsys.readouterr().out
    assert not any(private in output for private in (login, "synthetic-wrong-login", "434521"))
    if case in ("mismatch", "wrong-recovery"):
        assert result == 1 and not writes and not path.exists()
        assert "保存していません" in output
        assert prompts == (["login", "confirm"] if case == "mismatch" else ["login"])
        assert mcs_tenant.tenant_id(tmp_path) == previous
        return
    assert result == 0 and writes == ["dictionary", "credentials"]
    assert prompts == (["login", "confirm", "save"] if case == "new" else ["login", "save"])
    saved = json.loads(path.read_text())
    assert saved["mcs_login_id"] == login and saved["self_posts"] is True
    assert mcs_tenant.binding_required(tmp_path) is (case != "legacy")
    _assert_tenant_scope(output, registered=case != "legacy")
    if case == "recover":
        assert saved["mcs_account_user_id"] == 434521
        assert mcs_tenant.tenant_id(tmp_path) == previous


@pytest.mark.parametrize("flags", [
    None,
    ["--login-id", "synthetic-other-login"],
    ["--register-device", "--login-id", "synthetic-other-login"],
    ["--register-device", "--set", "mcs_account_user_id=434522"],
    ["--set", 'mcs_login_id="synthetic-other-login"'],
    ["--set", "mcs_login_id=null"],
    ["--set", "mcs_account_user_id=434522"],
    ["--set", "mcs_account_user_id=null"],
])
def test_init_cannot_replace_or_clear_shared_account(monkeypatch, tmp_path, capsys, flags):
    cfg = {"mcs_login_id": "synthetic-registered-login", "mcs_account_user_id": 434521,
           "notify_target": "local"}
    _init_env(monkeypatch, tmp_path, cfg)
    monkeypatch.setattr(mcs_setup, "_init_store_secrets", lambda *_: pytest.fail("secret write"))
    monkeypatch.setattr(tenant_enrollment, "enroll", lambda *_: pytest.fail("tenant enrollment"))
    if flags is None:
        def answer(prompt):
            assert "setup.save" not in prompt and cfg["mcs_login_id"] not in prompt
            return "synthetic-other-login" if "mcs_login_id" in prompt else ""

        monkeypatch.setattr("builtins.input", answer)
        monkeypatch.setattr(setup_wizard, "wizard_optional_features", lambda *_: None)
        argv = ["init"]
    else:
        argv = ["init", "--yes", *flags]
    assert mcs_setup.main(argv) == 1
    assert json.loads((tmp_path / "c.json").read_text()) == cfg
    output = capsys.readouterr().out
    assert "保存していません" in output
    assert all(value not in output for value in ("synthetic-registered-login", "synthetic-other-login",
                                                 "434521", "434522"))


def test_init_checks_original_settings_before_consent_and_writes(monkeypatch, tmp_path, capsys):
    cfg = {"mcs_login_id": "synthetic-login", "notify_target": "local", "semantic": {"mode": "off"}}
    _init_env(monkeypatch, tmp_path, cfg)

    def edit(current):
        current["semantic"]["summary_mode"] = "off"
        return 1

    def refuse(root, before, after):
        assert str(root) == str(tmp_path)
        assert before == cfg and after["semantic"] == {"mode": "off", "summary_mode": "off"}
        raise mcs_tenant.TenantError("登録済みの事業所を確認できません。")

    monkeypatch.setattr(setup_wizard, "wizard", edit)
    monkeypatch.setattr(setup_wizard, "wizard_optional_features", lambda *_: None)
    monkeypatch.setattr(mcs_tenant, "validate_change", refuse)
    monkeypatch.setattr(setup_wizard, "confirm_save", lambda *a, **k: pytest.fail("save prompt"))
    monkeypatch.setattr(setup_wizard, "wizard_drug_map", lambda *a, **k: pytest.fail("dictionary write"))
    monkeypatch.setattr(mcs_setup, "_init_store_secrets", lambda *_: pytest.fail("secret write"))
    assert mcs_setup.main(["init"]) == 1
    assert json.loads((tmp_path / "c.json").read_text()) == cfg
    assert "登録済みの事業所を確認できません" in capsys.readouterr().out


@pytest.mark.parametrize("interruption", [EOFError, KeyboardInterrupt])
def test_after_save_interruption_keeps_partial_configuration(monkeypatch, tmp_path, capsys, interruption):
    _init_env(monkeypatch, tmp_path, _existing_slack_settings())
    monkeypatch.setattr(setup_wizard, "wizard", lambda cfg, **kwargs: cfg.update(trickle_pages=2) or 4)
    monkeypatch.setattr(setup_wizard, "confirm_save", lambda *a, **k: True)
    monkeypatch.setattr(setup_wizard, "wizard_drug_map", lambda *a, **k: None)
    monkeypatch.setattr(mcs_setup, "_init_store_secrets", lambda *a: None)

    def interrupt(*args):
        raise interruption

    monkeypatch.setattr(mcs_setup, "_apply_plugin_integration", interrupt)
    assert mcs_setup.main(["init"]) == 130
    assert json.loads((tmp_path / "c.json").read_text())["trickle_pages"] == 2
    assert "途中まで保存した設定は残っています" in capsys.readouterr().out


def test_preview_names_the_approved_auto_provider(monkeypatch, capsys, tmp_path):
    import external_transfer
    import mcs_util
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    external_transfer.require(tmp_path)
    external_transfer.acknowledge(by="管理者", reason="契約確認", services=["openai"],
                                  confirm_human=True, root=tmp_path, command_id="o")
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    keys = {"anthropic": True, "openai": True, "jev": False}
    setup_wizard.confirm_save({"notify_target": "slack:C123"}, plugin_profile=None, key_presence=keys)
    output = capsys.readouterr().out
    assert "AI利用先: openai" in output
    assert "外部AI追加処理: on" in output and "OpenAIのAPIへ送信" in output
    external_transfer.acknowledge(by="管理者", reason="取消", services=["jev"],
                                  confirm_human=True, root=tmp_path, command_id="j")
    setup_wizard.confirm_save({"notify_target": "slack:C123"}, plugin_profile=None, key_presence=keys)
    output = capsys.readouterr().out
    assert "AI利用先: anthropic" in output and "外部AI追加処理: off" in output


def test_first_save_previews_the_pending_review_it_writes(monkeypatch, capsys, tmp_path):
    import external_transfer
    import mcs_util
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    keys = {"anthropic": True, "openai": False, "jev": True}
    cfg = {"notify_target": "slack:C123"}
    # An existing installation without the record keeps sending on a key alone.
    setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence=keys)
    output = capsys.readouterr().out
    assert "外部AI追加処理: on" in output and external_transfer.HOLD_CODE not in output
    # The first config is published together with the pending review record.
    setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence=keys, new_installation=True)
    output = capsys.readouterr().out
    assert "外部AI追加処理: off" in output
    assert external_transfer.hold_message("Anthropic", external_transfer.PENDING) in output
    assert "外部Jev追加解析: 無効。" + external_transfer.hold_message("Jev", external_transfer.PENDING) in output
    assert not (tmp_path / external_transfer.FILE_NAME).exists()     # the preview writes nothing
    # A record that already exists is what the save keeps, so the preview reads it.
    external_transfer.require(tmp_path)
    external_transfer.acknowledge(by="管理者", reason="契約確認", services=["anthropic", "jev"],
                                  confirm_human=True, root=tmp_path, command_id="a")
    setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence=keys, new_installation=True)
    output = capsys.readouterr().out
    assert "外部AI追加処理: on" in output and external_transfer.HOLD_CODE not in output


def test_preview_reports_an_explicit_mode_the_review_holds(monkeypatch, capsys, tmp_path):
    import external_transfer
    import mcs_util
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    external_transfer.require(tmp_path)
    external_transfer.acknowledge(by="管理者", reason="契約確認", services=["openai"],
                                  confirm_human=True, root=tmp_path, command_id="o")
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    cfg = {"notify_target": "slack:C123",
           "cloud_llm": {"mode": "on", "provider": "anthropic", "project_ids": [1]}}
    setup_wizard.confirm_save(cfg, plugin_profile=None,
                              key_presence={"anthropic": True, "openai": True, "jev": False})
    output = capsys.readouterr().out
    assert "外部AI追加処理: off" in output
    assert external_transfer.hold_message("Anthropic", external_transfer.status(tmp_path)) in output
    assert "開始時の提供元がOpenAI" in output
    assert "次の処理回でクラウド送信は再開しません" in output


def test_save_names_a_continuing_provider_even_without_the_configured_key(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    cfg = {"notify_target": "slack:C123", "cloud_llm": {"provider": "anthropic"}}
    setup_wizard.confirm_save(cfg, plugin_profile=None,
                              key_presence={"anthropic": False, "openai": True, "jev": False})
    output = capsys.readouterr().out
    assert "新規処理では送信しません" in output
    assert "開始時の提供元がOpenAI" in output
    assert "次の処理回でクラウド送信は再開しません" in output
    assert "外部へ送りません" not in output


def test_public_drug_lookup_names_only_the_gateway_that_exists(monkeypatch, capsys):
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack"}}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile="named")
    output = capsys.readouterr().out
    assert "TinyFish" in output and "Exa" not in output


def test_save_explains_initial_previews_and_missing_key_separately(monkeypatch, capsys):
    import external_transfer
    monkeypatch.setattr(external_transfer, "status", lambda: {"state": "not_required", "auto_enable": True})
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack", "preview_privacy": "initial"},
           "cloud_llm": {"mode": "on", "provider": "openai", "project_ids": [1]}}
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    assert not setup_wizard.confirm_save(cfg, plugin_profile="named", key_presence={})
    output = capsys.readouterr().out
    assert "本文中の氏名は伏せません" in output and "カードの本文は変わりません" in output
    assert "外部AI追加処理: on / 選択したサービスのキーを確認できないため、現在は外部へ送りません" in output


def test_open_backlog_window_is_named_instead_of_saying_no_post_is_sent(monkeypatch, capsys):
    block = {"mode": "on", "project_ids": [1], "provider": "anthropic",
             "reextract_backlog_until": "2999-01-01T00:00:00+09:00", "semantic_backlog_until": None,
             "daily_cost_limit_usd": 30, "monthly_cost_limit_usd": 300,
             "provider_budgets": {"anthropic": {"daily_cost_limit_usd": 15, "monthly_cost_limit_usd": 150}}}
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack"}, "cloud_llm": block}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile="named", key_presence={"anthropic": True, "jev": True})
    output = capsys.readouterr().out
    assert "保存済み投稿の再抽出 2999-01-01T00:00:00+09:00 まで" in output
    assert "API別上限: anthropic 1日 15 USD・1か月 150 USD" in output
    assert "意味解析の滞留分" not in output and "個別の投稿・添付OCR・意味解析の新規送信は行いません" not in output


@pytest.mark.parametrize("jev_key", [True, False])
def test_omitted_backlog_ends_are_shown_open_without_an_end_under_spending_caps(monkeypatch, capsys, jev_key):
    block = {"mode": "on", "project_ids": [1], "provider": "anthropic",
             "daily_cost_limit_usd": 30, "monthly_cost_limit_usd": 300,
             "provider_budgets": {"anthropic": {"daily_cost_limit_usd": 15, "monthly_cost_limit_usd": 150}}}
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack"}, "cloud_llm": block}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile="named", key_presence={"anthropic": True, "jev": jev_key})
    output = capsys.readouterr().out
    assert "保存済み投稿の再抽出（期限なし）" in output
    assert ("意味解析の滞留分（期限なし）" in output) is jev_key
    assert ("意味解析判定器: local" in output) is not jev_key
    assert "個別の投稿・添付OCR・意味解析の新規送信は行いません" not in output


@pytest.mark.parametrize("change,reextract,semantic", [
    ("mode_off", False, False), ("no_key", False, False), ("local_judge", True, False),
    ("no_jev_key", True, False),
    ("semantic_off", True, False), ("semantic_elsewhere", True, False),
    ("context_route_only", False, False), ("no_projects", False, False)])
def test_backlog_display_follows_mode_key_and_local_judge(monkeypatch, capsys, change, reextract, semantic):
    block = {"mode": "off" if change == "mode_off" else "on", "project_ids": [1], "provider": "anthropic",
             "daily_cost_limit_usd": 30, "monthly_cost_limit_usd": 300,
             "provider_budgets": {"anthropic": {"daily_cost_limit_usd": 15, "monthly_cost_limit_usd": 150}}}
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack"}, "cloud_llm": block}
    if change == "local_judge":
        cfg["semantic"] = {"judge": "local"}
    if change == "semantic_off":
        cfg["semantic"] = {"mode": "off"}
    if change == "semantic_elsewhere":
        cfg["semantic"] = {"project_ids": [2]}
    if change == "context_route_only":
        block["routes"] = ["patient_context"]
    if change == "no_projects":
        block["project_ids"] = []
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile="named",
                              key_presence={"anthropic": change != "no_key", "jev": change != "no_jev_key"})
    output = capsys.readouterr().out
    assert ("保存済み投稿の再抽出（期限なし）" in output) is reextract
    assert ("意味解析の滞留分（期限なし）" in output) is semantic
    assert ("個別の投稿・添付OCR・意味解析の新規送信は行いません" in output) is not reextract

def test_closed_backlog_window_keeps_the_no_new_post_sends_statement(monkeypatch, capsys):
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack"}}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile="named")
    assert "個別の投稿・添付OCR・意味解析の新規送信は行いません" in capsys.readouterr().out


def test_expired_cloud_until_closes_every_backlog_window_in_the_save_preview(monkeypatch, capsys):
    block = {"mode": "on", "project_ids": [1], "provider": "anthropic",
             "until": "2020-01-01T00:00:00+09:00",
             "daily_cost_limit_usd": 30, "monthly_cost_limit_usd": 300,
             "provider_budgets": {"anthropic": {"daily_cost_limit_usd": 15, "monthly_cost_limit_usd": 150}}}
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack"}, "cloud_llm": block}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile="named", key_presence={"anthropic": True, "jev": True})
    output = capsys.readouterr().out
    assert "保存済み投稿の再抽出（期限なし）" not in output
    assert "意味解析の滞留分（期限なし）" not in output
    assert "個別の投稿・添付OCR・意味解析の新規送信は行いません" in output


def test_future_cloud_until_keeps_the_open_backlog_windows(monkeypatch, capsys):
    block = {"mode": "on", "project_ids": [1], "provider": "anthropic",
             "until": "2999-01-01T00:00:00+09:00",
             "daily_cost_limit_usd": 30, "monthly_cost_limit_usd": 300,
             "provider_budgets": {"anthropic": {"daily_cost_limit_usd": 15, "monthly_cost_limit_usd": 150}}}
    cfg = {"notify_target": "slack:C123", "notify": {"interactive": "slack"}, "cloud_llm": block}
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    setup_wizard.confirm_save(cfg, plugin_profile="named", key_presence={"anthropic": True, "jev": True})
    output = capsys.readouterr().out
    assert "保存済み投稿の再抽出（期限なし）" in output and "意味解析の滞留分（期限なし）" in output
