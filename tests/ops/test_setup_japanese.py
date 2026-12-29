"""Japanese guided setup preserves stored values and validates every answer."""
import re
import subprocess

import setup_integration
import setup_wizard
import pytest

import mcs_setup
import semantic_policy


@pytest.mark.parametrize("raw, expected", [("はい", True), ("いいえ", False),
                                           ("y", True), ("n", False), ("2", False)])
def test_japanese_yes_no_keeps_boolean_storage(raw, expected):
    assert setup_wizard.parse_answer("bool", raw) == (True, expected)


@pytest.mark.parametrize("kind, raw, expected", [
    ("choice:hermes,standalone", "1", "hermes"),
    ("choice:hermes,standalone", "2", "standalone"),
    ("choice:hermes,standalone", "hermes", "hermes"),
    ("choice:hermes,standalone", "standalone", "standalone"),
    ("choice:off,slack,discord,lineworks", "2", "slack"),
])
def test_numbered_choices_keep_existing_config_values(kind, raw, expected):
    assert setup_wizard.parse_answer(kind, raw) == (True, expected)


def test_invalid_choice_reprompts_and_enter_keeps_existing_value(monkeypatch, capsys):
    answers = iter(["3", ""])
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    assert setup_wizard.ask("runtime_mode", "choice:hermes,standalone", "hermes",
                          "どの方法で使いますか？", "standalone", present=True) == "standalone"
    assert len(prompts) == 2
    output = capsys.readouterr().out
    assert output.index("どの方法") < output.index("2. MCS だけで動かす")
    assert prompts[0].index("番号を選んでください") < prompts[0].index("runtime_mode")
    assert "現在: standalone" in prompts[0]
    assert "（現在の設定・Enter で保持）" in output


@pytest.mark.parametrize("cur, default, label, expected", [
    (None, False, "推奨: いいえ", False), (None, True, "推奨: はい", True),
    (False, True, "現在: いいえ", False), (True, False, "現在: はい", True),
])
def test_boolean_question_labels_keep_current_or_recommended_value(
        monkeypatch, cur, default, label, expected):
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "")
    assert setup_wizard.ask("synthetic", "bool", default, "使いますか？", cur) is expected
    assert label in prompts[0]


def test_enter_keeps_registration_without_echoing_login_or_terminal_controls(monkeypatch):
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "")
    for key, kind, value in [("mcs_login_id", "req", "dummy-login"),
                             ("notify_bot_profile", "opt", "profile\n\x1b[31m\u202etest")]:
        assert setup_wizard.ask(key, kind, None, "設定", value, present=True) == value
        assert "Enter で保持" in prompts[-1]
        assert value not in prompts[-1]
    assert "入力済み（非表示）" in prompts[0]
    assert "\x1b" not in prompts[1] and "\u202e" not in prompts[1]


def test_hidden_login_is_not_an_answer_or_error_for_the_general_parser(monkeypatch, capsys):
    answers = iter(["?", "", "  synthetic-login  ", "戻る", "q", ""])
    prompts = []
    monkeypatch.setattr(setup_wizard, "_login_input", lambda prompt: prompts.append(prompt) or next(answers))
    monkeypatch.setattr(setup_wizard, "parse_answer", lambda *_: pytest.fail("general answer parser"))

    def ask_login(default=None):
        return setup_wizard.ask("mcs_login_id", "req", default, "ログインID", None, allow_back=True)

    assert ask_login() == "synthetic-login"
    assert ask_login() is setup_wizard.BACK
    with pytest.raises(KeyboardInterrupt):
        ask_login()
    assert ask_login("synthetic-login") == "synthetic-login"
    out, err = capsys.readouterr()
    assert "必須項目" in out and "管理者に確認" in out
    assert "synthetic-login" not in out + err + "".join(prompts)


def test_login_never_falls_back_to_visible_terminal_input(monkeypatch, capsys):
    import getpass
    import sys
    import warnings

    def unsafe(_):
        warnings.warn("synthetic", getpass.GetPassWarning)
        pytest.fail("visible login")

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(getpass, "getpass", unsafe)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("visible login"))
    with pytest.raises(EOFError):
        setup_wizard.ask("mcs_login_id", "req", None, "ログインID", "synthetic-login")
    with pytest.raises(EOFError):
        setup_wizard.confirm_login_id("synthetic-login")
    out = capsys.readouterr().out
    assert "非表示で入力できません" in out and "synthetic-login" not in out


def test_terminal_wraps_the_question_and_retains_the_answer_contract(monkeypatch):
    import io
    import sys
    import unicodedata
    terminal = io.StringIO()
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdout", terminal)
    monkeypatch.setenv("COLUMNS", "54")
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "2")
    assert setup_wizard.ask("notify.preview_privacy", "choice:full,initial,minimal",
                            "full", "通知プレビュー", None) == "initial"
    screen = terminal.getvalue() + prompts[0]
    assert "本文中の氏名は伏せません" in "".join(screen.split())
    assert "設定項目: notify.preview_privacy" in screen
    for line in screen.splitlines():
        assert sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line) <= 54


def test_unused_connectors_have_no_empty_steps(monkeypatch, capsys):
    cfg = {"mcs_login_id": "synthetic", "notify_target": "local"}
    seen = set()

    def answer(prompt):
        key = prompt.split("設定項目: ", 1)[1].split()[0].rstrip(":")
        assert key not in seen, f"fixture answer was rejected: {key}"
        seen.add(key)
        return "いいえ" if key == "drug_map.bundled" else ""

    monkeypatch.setattr("builtins.input", answer)
    setup_wizard.wizard(cfg)
    output = capsys.readouterr().out
    assert "【手順 1】" in output
    assert "【手順 4】朝のまとめ通知" in output and "［朝のまとめ通知］毎朝1回" in output
    assert "このMacで動くAI" not in output
    assert "確認が必要な内容の通知" not in output  # the candidates are shown on cards only
    assert "【手順 6】更新と保守" in output
    assert "【手順 7】外部サービスによる追加解析（現在の選択では全7段階）" in output
    assert "Slackの接続先と操作できる人" not in output
    assert "Discordの接続先と操作できる人" not in output
    assert "LINE WORKSの接続先と操作できる人" not in output
    assert cfg["notify"]["interactive"] == "off"
    assert "mode" not in cfg.get("semantic", {})
    assert semantic_policy.semantic_config(cfg, key_present=False)[0]["mode"] == "assist"
    assert semantic_policy.semantic_config(cfg, key_present=True)[0]["mode"] == "assist"
    assert cfg["deep_history"] is True


def test_notification_format_is_selected_before_destinations_and_keeps_existing_mode(monkeypatch, capsys):
    cfg = {"runtime_mode": "standalone", "mcs_login_id": "synthetic",
           "notify_target": "local", "semantic": {"mode": "off"}}
    seen = []

    def keep(key, kind, default, desc, cur, present=False, *, allow_back=False):
        seen.append(key)
        if key == "setup_detail":
            return "recommended"
        return cur if present else default if default is not None else setup_wizard.UNSET

    monkeypatch.setattr(setup_wizard, "ask", keep)
    assert setup_wizard.wizard(cfg) == 7
    assert seen.index("notify.interactive") < seen.index("notify_target") < seen.index("notify_system_target")
    assert cfg["runtime_mode"] == "standalone" and cfg["semantic"]["mode"] == "off"
    output = capsys.readouterr().out
    assert "総数はここで入力する設定項目の質問部分だけの段階数です" in output
    assert "この後にも追加機能の選択、保存前の確認、必要に応じた辞書・接続設定、診断があります" in output
    headings = [line for line in output.splitlines() if line.startswith("【手順 ")]
    assert len(headings) == 6
    assert headings[-1] == "【手順 6】更新と保守（現在の選択では全6段階）"


def test_detailed_questions_can_enable_later_fields_in_the_same_step(monkeypatch, capsys):
    monkeypatch.setattr(setup_wizard, "WIZARD", [("朝のまとめ通知", [
        ("daily_digest.enabled", "bool", False, "有効化", None),
        ("daily_digest.hour_jst", "int", 8, "時刻", setup_wizard._digest_on),
    ])])
    seen = []

    def answer(key, kind, default, desc, cur, present=False, *, allow_back=False):
        seen.append(key)
        return "detailed" if key == "setup_detail" else True if key.endswith("enabled") else 9

    monkeypatch.setattr(setup_wizard, "ask", answer)
    cfg = {}
    assert setup_wizard.wizard(cfg) == 2
    assert seen == ["setup_detail", "daily_digest.enabled", "daily_digest.hour_jst"]
    assert cfg["daily_digest"] == {"enabled": True, "hour_jst": 9}
    assert "【手順 1】朝のまとめ通知（現在の選択では全1段階）" in capsys.readouterr().out


def test_step_total_tracks_a_newly_selected_connector(monkeypatch, capsys):
    monkeypatch.setattr(setup_wizard, "WIZARD", [
        ("通知形式", [("notify.interactive", "choice:off,slack", "off", "形式", None)]),
        ("Slack接続", [("notify.slack.application_id", "req", None, "ID", setup_wizard._slack_on)]),
    ])
    answers = {"setup_detail": "recommended", "notify.interactive": "slack",
               "notify.slack.application_id": "A1234567890"}
    monkeypatch.setattr(setup_wizard, "ask", lambda key, *a, **k: answers[key])
    cfg = {}
    assert setup_wizard.wizard(cfg) == 3
    output = capsys.readouterr().out
    assert "【手順 1】通知形式（現在の選択では全1段階）" in output
    assert "【手順 2】Slack接続（現在の選択では全2段階）" in output
    assert cfg["notify"]["slack"]["application_id"] == "A1234567890"


def test_llm_url_question_contains_the_complete_post_endpoint():
    from local_llm import ENDPOINT

    question = next(desc for _, rows in setup_wizard.WIZARD
                    for key, _, _, desc, _ in rows if key == "local_llm.url")
    assert ENDPOINT in question
    assert "/v1/chat/completions まで入力" in question


@pytest.mark.parametrize("columns", [40, 80])
def test_noninteractive_help_explains_hidden_password_environment(capsys, monkeypatch, tmp_path, columns):
    monkeypatch.setenv("COLUMNS", str(columns))
    with pytest.raises(SystemExit) as stopped:
        mcs_setup.main(["init", "--help"])
    assert stopped.value.code == 0
    output = capsys.readouterr().out
    assert "read -r -s MCS_SETUP_PASSWORD" in output
    assert "export MCS_SETUP_PASSWORD" in output
    assert "unset MCS_SETUP_PASSWORD" in output
    assert "パスワードをコマンドへ直接書かず" in output.replace("\n", "")
    assert "read -r -s MCS_SETUP_LOGIN_ID" in output and '--login-id "$MCS_SETUP_LOGIN_ID"' in output
    assert 'read -r -s MCS_SETUP_LOGIN_CHECK' in output
    script = output[output.index("\n(\n"):output.index("\n)\n") + 2]
    assert '"$MCS_SETUP_LOGIN_ID" != "$MCS_SETUP_LOGIN_CHECK"' in re.sub(r"\\\n[ \t]*", "", script)
    assert "--notify-target off" in output and "元と同じ共有MCSログインID" in output
    assert "--register-device" in output
    help_text = "".join(output.split())
    assert "現在のテナント種別は「薬局」のみです" in help_text
    assert "登録後はテナント種別・事業所・共有MCSアカウントを変更できません" in help_text

    # Run the actual wrapped text. An unintended newline can break a test or
    # turn the rest of a command into a separate command when pasted.
    stub = tmp_path / ".local/bin/mcs"
    stub.parent.mkdir(parents=True)
    stub.write_text("""#!/bin/sh
[ "$#" -eq 5 ] && [ "$*" = 'setup init --yes --login-id synthetic-id' ] || exit 90
[ "$MCS_SETUP_PASSWORD" = synthetic-password ] || exit 91
exit 17
""")
    stub.chmod(0o700)
    env = {"HOME": str(tmp_path), "MCS_ROOT": str(tmp_path / ".mcs"), "PATH": str(stub.parent)}
    for answers, code in [("synthetic-id\nsynthetic-id\nsynthetic-password\n", 17),
                          ("synthetic-id\nsynthetic-other\nsynthetic-password\n", 1),
                          ("\n\nsynthetic-password\n", 1), ("synthetic-id\nsynthetic-id\n\n", 1)]:
        result = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c", script], cwd=tmp_path,
                                env=env, input=answers, capture_output=True, text=True, timeout=5)
        assert result.returncode == code
        assert "synthetic-" not in result.stdout + result.stderr


@pytest.mark.parametrize("answer,consented", [("はい", True), ("いいえ", False),
                                            ("", False), ("yes", True), ("n", False)])
def test_hermes_token_reuse_respects_japanese_consent(monkeypatch, tmp_path, capsys, answer, consented):
    from types import SimpleNamespace

    env = tmp_path / ".env"
    monkeypatch.setattr(mcs_setup, "HOME", str(tmp_path))
    monkeypatch.setattr(setup_integration, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_setup, "ENV_PATH", str(env))
    monkeypatch.setattr(setup_integration, "ENV_PATH", str(env))
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    monkeypatch.setattr(setup_integration, "env_value", lambda key, *, paths, check_env:
                        "synthetic-reuse-token" if paths != [str(env)] else None)
    monkeypatch.setattr(mcs_setup.getpass, "getpass", lambda _: "")
    prompts = []

    def respond(prompt):
        prompts.append(prompt)
        return answer

    monkeypatch.setattr("builtins.input", respond)
    result = mcs_setup._apply_standalone_credentials(
        SimpleNamespace(yes=False), {"discord"}, [("DISCORD_BOT_TOKEN", "DiscordのBotトークン")])
    assert result is consented
    assert "1=はい / 2=いいえ" in prompts[0]
    assert "推奨: いいえ" in prompts[0]
    assert env.exists() is consented
    if consented:
        assert env.read_text() == "DISCORD_BOT_TOKEN=synthetic-reuse-token\n"
    assert "synthetic-reuse-token" not in capsys.readouterr().out
