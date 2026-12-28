"""Synthetic setup guide navigation, privacy and Japanese terminal layout."""
import os
import sys
import unicodedata

import pytest

import mcs_cli
import mcs_setup
import mcs_util


_TOPICS = {
    "start": ("1台のMacに登録できるのは1テナントです", "現在のテナント種別は「薬局」のみです",
              "登録後はテナント種別・事業所・共有MCSアカウントを変更できません", "--preflight", "専用Chrome"),
    "accounts": ("Tailscale", "パスキー", "端末の承認", "mcs setup remote --url"),
    "visits": ("患者ID", "訪問・業務", "名簿", "初回も更新時も未指定ならオン", "明示したオフは維持", "他職種一覧"),
    "pharmacy": ("QRを読む", "医療機関等コード", "原本", "調剤ボード", "報告書", "自動送信されません"),
    "notify": ("外部通知の設定は不要", "患者情報と運用通知", "mcs doctor --probe services"),
    "local": ("mcs doctor --probe llm", "添付", "OCR", "--with-yomitoku", "非商用専用"),
    "cloud": ("外部AIは任意", "患者情報", "費用", "mcs cloud-llm budget", "mcs setup api-keys"),
    "backup": ("暗号化", "鍵", "mcs setup backup", "mcs setup services --dry-run", "起動の承認", "初回の実行結果"),
    "check": ("未確認", "mcs setup check", "mcs doctor pipelines", "mcs update status"),
}


def test_guide_works_before_runtime_selection_without_settings_or_prompts(monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("The guide must not start setup, inspect settings or switch runtime")

    monkeypatch.delenv("MCS_LIFECYCLE_PINNED", raising=False)
    monkeypatch.setattr(mcs_cli, "load_config", unexpected)
    monkeypatch.setattr(mcs_util, "load_config_checked", unexpected)
    monkeypatch.setattr(os, "execv", unexpected)
    monkeypatch.setattr("builtins.input", unexpected)
    monkeypatch.setattr("getpass.getpass", unexpected)
    assert mcs_cli.main(["setup", "guide"]) == 0
    overview = capsys.readouterr()
    assert not overview.err
    assert "設定は変わりません" in overview.out
    assert "mcs setup guide 1" in overview.out
    for number, section in enumerate(_TOPICS, 1):
        assert f"{number} mcs setup guide {section}" in overview.out
    with pytest.raises(SystemExit) as result:
        mcs_cli.main(["setup", "guide", "--help"])
    assert result.value.code == 0
    help_text = capsys.readouterr()
    assert not help_text.err
    assert "mcs setup guide start" in help_text.out


def test_guide_numbers_and_names_show_the_same_steps_without_files(monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("The guide must not open files")

    parser = mcs_setup.build_parser()

    def show(section):
        args = parser.parse_args(["guide", section])
        with monkeypatch.context() as guard:
            for name in ("builtins.open", "io.open", "os.open"):
                guard.setattr(name, unexpected)
            assert args.fn(args) == 0
        captured = capsys.readouterr()
        assert not captured.err
        return captured.out

    for number, (section, expected) in enumerate(_TOPICS.items(), 1):
        text = show(section)
        assert show(str(number)) == text
        for term in expected:
            assert term in text
        for line in text.splitlines():
            if line.startswith("  mcs "):
                command = line.split()[1:]
                if command[0] == "setup":
                    command = command[1:] or ["init"]
                elif command[0] == "update" or command[:2] == ["doctor", "pipelines"]:
                    # The top-level CLI handles these instead of the setup parser.
                    assert command in (["update", "status"], ["doctor", "pipelines"])
                    continue
                parser.parse_args(command)


@pytest.mark.parametrize("columns", [40, 80])
def test_guide_keeps_commands_and_index_rows_intact(monkeypatch, capsys, columns):
    monkeypatch.setenv("COLUMNS", str(columns))
    parser = mcs_setup.build_parser()
    for section in (None, *_TOPICS):
        args = parser.parse_args(["guide"] if section is None else ["guide", section])
        monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
        assert args.fn(args) == 0
        plain = capsys.readouterr().out.splitlines()
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        assert args.fn(args) == 0
        output = capsys.readouterr().out
        lines = output.splitlines()
        for line in lines:
            assert sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line) <= columns, line
        for line in plain:
            if line.startswith(("  mcs ", "  sh ")):
                assert line in lines
        if section is None:
            assert len(lines) < 24
            assert lines[1:len(_TOPICS) + 1] == plain[1:len(_TOPICS) + 1]


@pytest.mark.parametrize("unknown", ["0", "10", "synthetic-private-value\x1b[31m"])
def test_unknown_section_points_back_to_the_list_without_echoing_input(capsys, unknown):
    assert mcs_setup.main(["guide", unknown]) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "mcs setup guide" in captured.err
    assert unknown not in captured.err
