"""Check the pre-install and pre-update shortcuts without running either operation."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import Mock

import pytest

import mcs_cli
import mcs_setup
import setup_config_snapshot


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def readonly(monkeypatch, tmp_path):
    config = tmp_path / "config.json"
    monkeypatch.setattr(setup_config_snapshot, "CONF_PATH", str(config))
    monkeypatch.delenv("MCS_LIFECYCLE_PINNED", raising=False)
    for obj, name in ((os, "execv"), (subprocess, "run"), (mcs_cli, "load_config"),
                      (mcs_cli.mcs_runtime, "python_executable"), (mcs_setup, "cmd_init"),
                      (mcs_setup.getpass, "getpass")):
        monkeypatch.setattr(obj, name, Mock(side_effect=AssertionError(name)))
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("unexpected prompt")))
    return config


@pytest.mark.parametrize("entry,answer", [
    (["install", "--survey"], "access=off"),
    (["update", "survey"], "collection=keep"),
])
def test_shortcut_uses_the_same_read_only_questions(readonly, capsys, entry, answer):
    if entry[0] == "update":
        readonly.write_text('{"care_team_metadata":false,"extra":"synthetic-private"}')
    before = {p: p.read_bytes() for p in readonly.parent.iterdir()}
    options = ["--json", "--answer", answer]
    assert mcs_cli.main(["setup", "survey", entry[0], *options]) == 0
    expected = capsys.readouterr()
    assert mcs_cli.main([*entry, *options]) == 0
    actual = capsys.readouterr()
    assert actual == expected and not actual.err and "synthetic-private" not in actual.out
    assert json.loads(actual.out)["mode"] == entry[0]
    assert {p: p.read_bytes() for p in readonly.parent.iterdir()} == before


def test_update_quick_shortcut_uses_only_the_listed_features(readonly, capsys):
    raw = json.dumps({"attachment_ocr": {"enabled": False}, "extra": "synthetic-private"})
    readonly.write_text(raw)
    options = ["--quick=ocr", "--json", "--answer", "collection=keep"]
    assert mcs_cli.main(["update", "survey", *options]) == 0
    result = capsys.readouterr()
    assert not result.err and "synthetic" not in result.out
    assert mcs_cli.main(["setup", "survey", "update", *options]) == 0
    assert capsys.readouterr() == result
    preview = json.loads(result.out)
    assert preview["quick"]["kept"] == ["ocr"] and preview["next"] == "team"
    assert preview["plan"] is None and readonly.read_text() == raw
    assert list(readonly.parent.iterdir()) == [readonly]


@pytest.mark.parametrize("args", [
    ["install", "--survey", "--quick"], ["setup", "survey", "install", "--quick=ocr", "--json"],
    ["update", "survey", "--quick=ocr", "--quick=synthetic-private", "--json"],
])
def test_quick_is_a_single_update_only_selection(readonly, capsys, args):
    readonly.write_text("{}")
    assert mcs_cli.main(args) == 2
    output = capsys.readouterr()
    assert not output.out and output.err and "synthetic" not in output.err
    assert readonly.read_text() == "{}"


@pytest.mark.parametrize("argv", [
    ["install", "--survey", "--mode", "standalone"],
    ["install", "--survey", "--yes"],
    ["install", "--survey", "--js"],
    ["install", "--force-repo", "--survey"],
    ["install", "survey"],
    ["update", "survey", "--to", "synthetic-private"],
    ["update", "survey", "--no-fetch"],
    ["update", "survey", "apply"],
    ["update", "apply", "survey"],
    ["update", "--survey"],
])
def test_survey_rejects_installer_or_updater_options(readonly, capsys, argv):
    with pytest.raises(SystemExit) as result:
        mcs_cli.main(argv)
    assert result.value.code == 2
    output = capsys.readouterr()
    assert not output.out and output.err and "synthetic-private" not in output.err
    assert not list(readonly.parent.iterdir())


def test_survey_shortcuts_are_visible_on_narrow_help_pages(readonly, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "40")
    for argv in (["--help"], ["update", "--help"]):
        with pytest.raises(SystemExit) as result:
            mcs_cli.main(argv)
        assert result.value.code == 0
        output = capsys.readouterr().out
        assert "mcs update survey" in output and "mcs update plan" in output
        if argv == ["--help"]:
            assert "mcs install --survey" in output


def _bootstrap(tmp_path, *args, python=True, stdin=""):
    # Only dirname and the test interpreter are in reach, even if a dispatch regresses.
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "dirname").symlink_to(shutil.which("dirname"))
    if python:
        (tools / "python3.14").symlink_to(sys.executable)
    env = {"PATH": str(tools), "HOME": str(tmp_path), "MCS_ROOT": str(tmp_path / ".mcs")}
    return subprocess.run(["/bin/sh", str(ROOT / "scripts/mcs"), *args], env=env,
                          input=stdin, text=True, capture_output=True, timeout=15)


def test_bootstrap_opens_install_survey_before_installing_anything(tmp_path):
    result = _bootstrap(tmp_path, "install", "--survey", "--json", "--answer", "access=off")
    assert result.returncode == 0 and not result.stderr
    assert json.loads(result.stdout)["next"] == "model"
    assert list(tmp_path.iterdir()) == [tmp_path / "bin"]


def test_bootstrap_update_survey_can_be_cancelled(tmp_path):
    config = tmp_path / ".mcs/config.json"
    config.parent.mkdir()
    config.write_text("{}")
    result = _bootstrap(tmp_path, "update", "survey", stdin="q\n")
    assert result.returncode == 130 and "中止" in result.stdout
    assert config.read_text() == "{}" and list(config.parent.iterdir()) == [config]


@pytest.mark.parametrize("args,code", [
    (["install", "--survey"], 1), (["update", "survey"], 1),
    (["install", "--mode", "standalone", "--survey"], 2),
    (["install", "--recovery-python", "--survey"], 2),
])
def test_bootstrap_stops_before_install_when_it_cannot_open_survey(tmp_path, args, code):
    result = _bootstrap(tmp_path, *args, python=False)
    assert result.returncode == code and not result.stdout
    assert ("docs/guides/SETUP_QUESTIONNAIRE.md" if code == 1 else "install --survey") in result.stderr
    assert list(tmp_path.iterdir()) == [tmp_path / "bin"]
