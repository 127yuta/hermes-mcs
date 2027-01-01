"""Read-only setup planning for humans and agents, including the selective setup handoff."""
import json
import os
import shlex
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

import homecare_catalog
import homecare_modules
import mcs_cli
import mcs_config
import mcs_setup
import mcs_util
import setup_config_snapshot
import setup_sections
import setup_survey

from test_setup_selected_init import _connected, _select


@pytest.fixture
def config(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(setup_config_snapshot, "CONF_PATH", str(path))
    monkeypatch.delenv("MCS_LIFECYCLE_PINNED", raising=False)
    for module, name in ((os, "execv"), (mcs_cli, "load_config"), (mcs_setup, "cmd_init"),
                         (mcs_setup, "cmd_check"), (mcs_setup.getpass, "getpass")):
        monkeypatch.setattr(module, name, Mock(side_effect=AssertionError(name)))
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("unexpected prompt")))
    return path


def _json(capsys, mode, *values, rc=0, quick=None):
    argv = ["setup", "survey", mode, "--json"]
    if quick is not None:
        argv.append("--quick=" + quick if quick else "--quick")
    for value in values:
        argv.extend(["--answer", value])
    assert mcs_cli.main(argv) == rc
    capture = capsys.readouterr()
    assert "synthetic" not in capture.out + capture.err
    if rc:
        assert not capture.out and capture.err
    else:
        assert not capture.err
        return json.loads(capture.out)


def _answers(rows, **changes):
    return [row["id"] + "=" + changes.get(row["id"], next(iter(row["choices"]))) for row in rows]


def _resume_step(options, runtime, flags):
    token = mcs_util.payload_hash({"runtime_mode": runtime, "install_args": sorted(set(flags))})
    return f"mcs setup init --sections {options} --resume-install {token}"


def test_first_install_answers_generate_only_selected_steps(config, capsys):
    data = _json(capsys, "install")
    rows = data["questions"]
    assert len(rows) == 21 and data["next"] == "access" and data["plan"] is None
    assert [row["id"] for row in rows[5:-2]] == list(setup_sections.SECTIONS)
    assert "未指定" in rows[6]["current"] and "オン" in rows[6]["current"]
    assert _json(capsys, "install", "access=on", "team=off")["next"] == "model"
    result = _json(capsys, "install", *_answers(rows, team="off", ocr="configure", backup="configure"))
    assert result["next"] is None
    plan = result["plan"]
    assert not plan["before_update"] and not plan["deferred"]
    assert plan["install_options"] == ["--mode", "standalone", "--with-tailscale", "--without-yomitoku",
                                       "--defer-setup"]
    assert plan["after"] == ["mcs setup init --sections team,ocr,dictionary --set care_team_metadata=false",
                             "mcs setup guide backup"]
    assert "ログインする前" in "".join(plan["notes"])
    assert "「参加メンバーの職種の取得」がオフ" in "".join(plan["notes"])
    assert not list(config.parent.iterdir())


def test_install_survey_uses_the_installation_occupation_label(config, capsys, monkeypatch):
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "clinic", homecare_modules.Module("clinic", "合成診療"))
    monkeypatch.setattr(mcs_config, "INSTALLATION_MODULE", "clinic")
    data = _json(capsys, "install")
    assert "合成診療" in data["notice"] and "薬局" not in data["notice"]
    yomitoku = next(row for row in data["questions"] if row["id"] == "yomitoku")
    assert "合成診療業務には導入しません" in yomitoku["note"]
    assert "薬局業務" not in yomitoku["note"]


def test_review_options_do_not_assume_consent(config, capsys):
    rows = _json(capsys, "install")["questions"]
    for options in ({"services": "later"}, {"access": "off", "accounts": "configure"}):
        plan = _json(capsys, "install", *_answers(rows, **options))["plan"]
        assert not plan["install_options"] and not plan["after"] and plan["notes"]
    plan = _json(capsys, "install", *_answers(rows, model="off", services="off", recovery="off", access="off"))["plan"]
    assert plan["install_options"] == ["--mode", "standalone", "--without-tailscale", "--no-llm",
                                       "--without-yomitoku", "--no-services", "--no-recovery", "--defer-setup"]
    assert plan["after"] == ["mcs setup init --sections dictionary"]


@pytest.mark.parametrize("choice", ["keep", "later"])
def test_optional_dictionary_is_never_added_after_declining_or_deferring(config, capsys, choice):
    rows = _json(capsys, "install")["questions"]
    assert [row["id"] for row in rows if row.get("default") == "configure"] == ["dictionary"]
    incomplete = _answers([row for row in rows if row["id"] != "dictionary"])
    pending = _json(capsys, "install", *incomplete)
    assert pending["next"] == "dictionary" and pending["plan"] is None
    plan = _json(capsys, "install", *incomplete, f"dictionary={choice}")["plan"]
    assert plan["after"] == ["mcs setup init --sections basic"]
    assert plan["deferred"] == (["dictionary"] if choice == "later" else [])
    assert not config.exists()


@pytest.mark.parametrize("args", [[], ["--no-plugin", "--no-llm"]])
def test_install_survey_resumes_setup_without_reinstall_or_implicit_save(config, capsys, monkeypatch, args):
    original = json.dumps({"runtime_mode": "standalone", "install_args": args})
    config.write_text(original)
    data = _json(capsys, "install")
    rows = data["questions"]
    assert data["resume"] and len(rows) == 16 and data["next"] == "collection"
    plan = _json(capsys, "install", *_answers(rows, team="off"))["plan"]
    assert not plan["install_options"] and not plan["before_update"]
    assert plan["after"] == [_resume_step("team,dictionary --set care_team_metadata=false", "standalone", args)]
    _json(capsys, "install", "services=on", rc=2)
    monkeypatch.setattr("builtins.input", Mock(side_effect=[""] * len(rows)))
    assert mcs_cli.main(["setup", "survey", "install"]) == 0
    out = capsys.readouterr().out
    assert "保存済みの導入方法" in out and _resume_step("dictionary", "standalone", args) in out
    assert "sh scripts/mcs install" not in out
    assert config.read_text() == original and list(config.parent.iterdir()) == [config]


@pytest.mark.parametrize("cfg,args", [
    (None, ["--no-llm"]),
    ({}, []),
    ({"runtime_mode": "standalone"}, ["--no-plugin", "--no-llm"]),
    ({"install_args": ["--no-plugin", "--no-llm"]}, ["--no-llm", "--no-plugin", "--no-llm"]),
])
def test_install_survey_resumes_from_legacy_choices_without_rewriting_them(config, capsys, cfg, args):
    if cfg is not None:
        config.write_text(json.dumps(cfg))
    legacy = config.parent / "data" / "install_options.json"
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"v": 1, "install_args": args, "extra": "synthetic-private"}))
    before = {p: p.read_bytes() for p in config.parent.rglob("*") if p.is_file()}
    data = _json(capsys, "install")
    assert data["resume"] and data["next"] == "collection" and len(data["questions"]) == 16
    plan = _json(capsys, "install", *_answers(data["questions"]))["plan"]
    runtime = (cfg or {}).get("runtime_mode", "hermes")
    assert not plan["install_options"] and plan["after"] == [_resume_step("dictionary", runtime, args)]
    assert {p: p.read_bytes() for p in config.parent.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("cfg,args,expected", [
    (None, ["--no-llm"], "hermes"),
    (None, [], "hermes"),
    ({}, [], "hermes"),
    ({"install_args": ["--no-llm"]}, ["--no-llm"], "hermes"),
    ({"runtime_mode": "standalone"}, ["--no-llm"], "standalone"),
])
def test_resume_saves_the_installed_runtime(monkeypatch, tmp_path, capsys, cfg, args, expected):
    import lifecycle_io
    import setup_wizard

    path = _select(monkeypatch, tmp_path, cfg, "dictionary")
    legacy = tmp_path / "data" / "install_options.json"
    legacy.parent.mkdir(exist_ok=True)
    record = json.dumps({"v": 1, "install_args": args})
    legacy.write_text(record)
    rows = _json(capsys, "install")["questions"]
    command, = _json(capsys, "install", *_answers(rows))["plan"]["after"]
    monkeypatch.setattr(setup_wizard, "_login_input", lambda prompt: "synthetic-login")
    monkeypatch.setattr(setup_wizard, "confirm_login_id", lambda login: True)
    monkeypatch.setattr(setup_wizard, "wizard_drug_map", Mock())
    monkeypatch.setattr(mcs_setup.getpass, "getpass", lambda *a, **kw: "synthetic-password")
    monkeypatch.setattr(lifecycle_io, "store_keychain", lambda *a: True)
    assert mcs_setup.main(shlex.split(command)[2:]) == 0
    assert json.loads(path.read_text())["runtime_mode"] == expected
    assert legacy.read_text() == record
    assert "./install.sh --mode" not in capsys.readouterr().out


@pytest.mark.parametrize("change", ["removed", "options", "invalid", "runtime", "configured", "account"])
def test_resume_refuses_changed_handoff_before_setup(monkeypatch, tmp_path, capsys, change):
    path = _select(monkeypatch, tmp_path, None, "dictionary")
    legacy = tmp_path / "data" / "install_options.json"
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_text('{"v":1,"install_args":[]}')
    rows = _json(capsys, "install")["questions"]
    command, = _json(capsys, "install", *_answers(rows))["plan"]["after"]
    if change == "removed":
        legacy.unlink()
    elif change == "options":
        legacy.write_text('{"v":1,"install_args":["--no-llm"]}')
    elif change == "invalid":
        legacy.write_text('{"install_args":["synthetic-private"]}')
    else:
        cfg = {"runtime": {"runtime_mode": "standalone"},
               "configured": {"mcs_login_id": "synthetic-login", "notify_target": "off"},
               "account": {"mcs_account_user_id": 77}}[change]
        path.write_text(json.dumps(cfg))
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.setattr(mcs_setup, "_select_setup", Mock(side_effect=AssertionError("stale survey")))
    assert mcs_setup.main(shlex.split(command)[2:]) == 1
    out = capsys.readouterr().out
    assert ("設定済み" if change in ("account", "configured") else "導入時の選択を確認できません") in out
    assert "synthetic" not in out
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("stage", ["confirmation", "dictionary", "lock", "lock_without_survey"])
def test_explicit_runtime_rechecks_the_legacy_record_before_each_write(monkeypatch, tmp_path, capsys, stage):
    from contextlib import contextmanager

    import config_edit
    import setup_wizard

    path = _select(monkeypatch, tmp_path, {"runtime_mode": "standalone", "install_args": []}, "dictionary")
    before = path.read_bytes()
    legacy = tmp_path / "data" / "install_options.json"
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_text('{"v":1,"install_args":[]}')
    if stage == "lock_without_survey":
        command = "mcs setup init --sections dictionary"
        stage = "lock"
    else:
        rows = _json(capsys, "install")["questions"]
        command, = _json(capsys, "install", *_answers(rows))["plan"]["after"]

    def change(where):
        if where == stage:
            legacy.write_text('{"v":1,"install_args":["--no-llm"]}')

    lock = config_edit._edit_lock

    @contextmanager
    def edit_lock(*args, **kwargs):
        with lock(*args, **kwargs) as fd:
            change("lock")
            yield fd

    monkeypatch.setattr(config_edit, "_edit_lock", edit_lock)
    monkeypatch.setattr(setup_wizard, "_login_input", lambda prompt: "synthetic-login")
    monkeypatch.setattr(setup_wizard, "confirm_login_id", lambda login: True)
    monkeypatch.setattr(setup_wizard, "confirm_save", lambda *a, **kw: change("confirmation") or True)
    dictionary = Mock(side_effect=lambda *a, **kw: change("dictionary"))
    secrets = Mock(return_value=None)
    monkeypatch.setattr(setup_wizard, "wizard_drug_map", dictionary)
    monkeypatch.setattr(mcs_setup, "_init_store_secrets", secrets)
    assert mcs_setup.main(shlex.split(command)[2:]) == 1
    assert "競合" in capsys.readouterr().out
    assert dictionary.call_count == (stage != "confirmation")
    assert secrets.call_count == (stage == "lock")
    assert path.read_bytes() == before and json.loads(legacy.read_text())["install_args"] == ["--no-llm"]


@pytest.mark.parametrize("options", [[], ["--yes"], ["--sections", "basic", "--yes"],
                                     ["--sections", "basic", "--runtime-mode", "hermes"]])
def test_resume_is_only_for_interactive_survey_steps(monkeypatch, tmp_path, capsys, options):
    cfg = {"runtime_mode": "standalone", "install_args": []}
    path = _select(monkeypatch, tmp_path, cfg)
    rows = _json(capsys, "install")["questions"]
    command, = _json(capsys, "install", *_answers(rows))["plan"]["after"]
    flag, token = shlex.split(command)[-2:]
    assert flag == "--resume-install"
    assert mcs_setup.main(["init", flag, token, *options]) == 1
    assert "本人の端末" in capsys.readouterr().out
    assert json.loads(path.read_text()) == cfg


def test_resume_rechecks_the_installation_record_before_saving(monkeypatch, tmp_path, capsys):
    import lifecycle_io
    import setup_wizard

    path = _select(monkeypatch, tmp_path, None, "collection")
    legacy = tmp_path / "data" / "install_options.json"
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_text("{")
    assert mcs_setup.main(["init"]) == 1
    assert "導入時の選択を確認できません" in capsys.readouterr().out
    assert not path.exists()
    legacy.write_text('{"v":1,"install_args":[]}')

    def confirm(prompt):
        assert "setup.save" in prompt
        legacy.write_text('{"v":1,"install_args":["--no-llm"]}')
        return "はい"

    monkeypatch.setattr("builtins.input", confirm)
    monkeypatch.setattr(setup_wizard, "confirm_login_id", lambda login: True)
    monkeypatch.setattr(mcs_setup.getpass, "getpass", lambda *a, **kw: "synthetic-password")
    monkeypatch.setattr(lifecycle_io, "store_keychain", lambda *a: True)
    assert mcs_setup.main(["init"]) == 1
    assert "競合" in capsys.readouterr().out
    assert not path.exists()


@pytest.mark.parametrize("cfg,raw", [
    ({}, "{"),
    ({}, '{"install_args":["--synthetic-private"]}'),
    ({"install_args": []}, '{"install_args":["--no-llm"]}'),
])
def test_install_survey_stops_on_invalid_or_conflicting_legacy_choices(config, capsys, cfg, raw):
    config.write_text(json.dumps(cfg))
    legacy = config.parent / "data" / "install_options.json"
    legacy.parent.mkdir()
    legacy.write_text(raw)
    _json(capsys, "install", rc=1)
    assert config.read_text() == json.dumps(cfg) and legacy.read_text() == raw


def test_install_survey_stops_if_saved_choices_disappear_after_snapshot(config, monkeypatch, capsys):
    monkeypatch.setattr(setup_config_snapshot, "_init_config_snapshot",
                        lambda: ({"install_args": []}, ("valid", None)))
    _json(capsys, "install", rc=1)
    assert not config.exists()


@pytest.mark.parametrize("cfg", [_connected(), {"install_args": ["--synthetic"]},
                                 {"mcs_login_id": "synthetic-user", "notify_target": "off"}])
def test_install_survey_does_not_offer_fresh_install_on_configured_or_invalid_recipe(config, capsys, cfg):
    original = json.dumps(cfg)
    config.write_text(original)
    _json(capsys, "install", rc=1)
    assert config.read_text() == original


def test_dictionary_pin_is_preserved_on_resume_and_update(config, capsys):
    config.write_text(json.dumps({"install_args": [], "drug_map": {"path": "/synthetic"}}))
    for mode in ("install", "update"):
        rows = _json(capsys, mode)["questions"]
        question = next(row for row in rows if row["id"] == "dictionary")
        assert "default" not in question and "保持" in question["current"]
        plan = _json(capsys, mode, *_answers(rows))["plan"]
        assert plan["after"] == ([_resume_step("basic", "hermes", [])] if mode == "install" else [])


def test_undecided_install_option_withholds_commands_even_with_selected_settings(config, capsys, monkeypatch):
    answers = [""] + ["1"] * 5 + ["2"] + ["1"] * 14
    monkeypatch.setattr("builtins.input", Mock(side_effect=answers))
    assert mcs_cli.main(["setup", "survey", "install"]) == 0
    out = capsys.readouterr().out
    assert "導入は保留" in out and "オフにする" in out
    assert "sh scripts/mcs install" not in out and "mcs setup init" not in out
    assert not config.exists()


@pytest.mark.parametrize("mode", ["install", "update"])
def test_backup_guide_keeps_service_start_separate_from_review(config, capsys, mode):
    if mode == "update":
        config.write_text(json.dumps(_connected()))
    rows = _json(capsys, mode)["questions"]
    answers = _answers(rows, access="off", services="off", backup="configure")
    plan = _json(capsys, mode, *answers)["plan"]
    assert plan["after"][-1] == "mcs setup guide backup"
    assert all("setup services" not in cmd for cmd in plan["after"])
    assert "起動を承認するまでは変更予定の確認で止めて" in "".join(plan["notes"])
    if mode == "install":
        assert "--no-services" in plan["install_options"]


def test_fixed_url_cannot_silently_enable_periodic_collection(config, capsys, monkeypatch):
    rows = _json(capsys, "install")["questions"]
    plan = _json(capsys, "install", *_answers(rows, services="off", ocr="configure"))["plan"]
    assert not plan["install_options"] and not plan["after"]
    assert "常駐サービス" in "".join(plan["notes"]) and "選び直し" in "".join(plan["notes"])
    monkeypatch.setattr("builtins.input", Mock(side_effect=["1", "1", "1", "2"] + ["1"] * 17))
    assert mcs_cli.main(["setup", "survey", "install"]) == 0
    summary = capsys.readouterr().out.split("回答のまとめ")[-1]
    assert "導入は保留" in summary and "オンのまま使う" in summary
    assert "sh scripts/mcs install" not in summary
    assert "mcs setup init" not in summary and "--mode" not in summary and not config.exists()


@pytest.mark.parametrize("cfg,expected", [({}, "未指定"), ({"care_team_metadata": False}, "指定済み オフ"),
                                           ({"care_team_metadata": True}, "指定済み オン")])
def test_update_preserves_existing_choices_and_private_values(config, capsys, cfg, expected):
    raw = json.dumps({**_connected(), **cfg, "spare": "synthetic-private-do-not-show"})
    config.write_text(raw)
    result = _json(capsys, "update")
    rows = result["questions"]
    assert len(rows) == 16
    assert rows[1]["id"] == "team" and expected in rows[1]["current"]
    assert result["next"] == "collection" and result["plan"] is None
    for choice in ("keep", "later"):
        plan = _json(capsys, "update", *_answers(rows, team=choice))["plan"]
        assert not plan["before_update"] and not plan["after"] and not plan["install_options"]
        assert plan["deferred"] == (["team"] if choice == "later" else [])
    if cfg.get("care_team_metadata") is False:
        plan = _json(capsys, "update", *_answers(rows, team="on"))["plan"]
        assert plan["after"] == ["mcs setup init --sections team --set care_team_metadata=true"]
        assert not plan["before_update"]
    else:
        plan = _json(capsys, "update", *_answers(rows, team="off", notifications="configure"))["plan"]
        assert plan["before_update"] == ["mcs settings plan --set care_team_metadata=false"]
        assert plan["after"] == ["mcs setup init --sections notifications"]
        assert "予約・適用より先" in "".join(plan["notes"])
        assert "停止中や未登録のサービス" in "".join(plan["notes"])
    assert config.read_text() == raw
    assert list(config.parent.iterdir()) == [config]


def _quick_config():
    return {**_connected(), "self_posts": False, "clinical_metadata": False, "deep_history": True,
            "discover_archived": False, "job_budget_seconds": 120,
            "stamps": {"enabled": False}, "metadata_shadow": False, "metadata_refresh_publish": False,
            "metadata_actors": False, "periodic_summary": {"enabled": False}, "daily_digest": {"enabled": False},
            "local_llm": {"url": "http://127.0.0.1:8080/v1/chat/completions", "model": "synthetic-model"},
            "attachment_ocr": {"enabled": False}, "auto_recovery": {"enabled": False},
            "update": {"mode": "off"}, "drug_info_watch": False}


def test_quick_update_keeps_only_selected_answers_and_matches_the_regular_plan(config, capsys):
    raw = json.dumps(_quick_config())
    config.write_text(raw)
    usual = _json(capsys, "update")
    preview = _json(capsys, "update", quick="")
    keys = [q["id"] for q in usual["questions"]]
    eligible = ["collection", "stamps", "periodic", "local", "ocr", "maintenance"]
    assert preview.pop("quick") == {"eligible": eligible, "kept": [], "remaining": keys}
    assert preview == usual and usual["plan"] is None
    selected = ["collection", "local", "ocr"]
    partial = _json(capsys, "update", "dictionary=later", quick="ocr,local,collection")
    assert partial["quick"]["kept"] == selected
    assert partial["quick"]["remaining"] == [k for k in keys if k not in selected + ["dictionary"]]
    assert partial["next"] == "team" and partial["plan"] is None
    values = _answers(usual["questions"], team="off", notifications="configure", dictionary="later",
                      semantic="later", backup="configure")
    rest = [a for a in values if a.split("=")[0] not in selected]
    short = _json(capsys, "update", *rest, quick=",".join(selected))
    assert short.pop("quick")["remaining"] == []
    assert short == _json(capsys, "update", *values)
    assert short["plan"]["before_update"] == ["mcs settings plan --set care_team_metadata=false"]
    assert short["plan"]["after"] == ["mcs setup init --sections notifications", "mcs setup guide backup"]
    assert config.read_text() == raw and list(config.parent.iterdir()) == [config]


@pytest.mark.parametrize("key,change", [
    ("collection", {"trickle_pages": True}), ("collection", {"job_budget_seconds": None}),
    ("local", {"local_llm": {"url": "http://localhost"}}),
    ("local", {"local_llm": {"url": "https://synthetic.invalid", "model": "synthetic"}}),
    ("stamps", {"metadata_actors": True}), ("periodic", {"daily_digest": {"enabled": True}}),
    ("ocr", {"attachment_ocr": {"enabled": 0}}), ("ocr", {"attachment_ocr": {"enabled": False, "new": 1}}),
    ("maintenance", {"update": {"mode": "notify"}}),
])
def test_quick_update_rechecks_eligibility_and_refuses_stale_lists(config, capsys, key, change):
    config.write_text(json.dumps(_quick_config()))
    assert key in _json(capsys, "update", quick="")["quick"]["eligible"]
    config.write_text(json.dumps({**_quick_config(), **change}))
    preview = _json(capsys, "update", quick="")["quick"]
    assert key not in preview["eligible"] and key in preview["remaining"]
    _json(capsys, "update", quick=key, rc=2)


def test_quick_update_never_infers_a_new_question_or_an_omitted_setting(config, capsys, monkeypatch):
    config.write_text("{}")
    assert _json(capsys, "update", quick="")["quick"]["eligible"] == []
    cfg = _quick_config()
    del cfg["clinical_metadata"]
    config.write_text(json.dumps({**cfg, "future_setting": False}))
    monkeypatch.setitem(setup_sections.SECTIONS, "future", ("追加の設問", ("future_setting",)))
    monkeypatch.setitem(setup_survey._HINTS, "future", "追加の説明")
    monkeypatch.setitem(setup_sections.SECTIONS, "ocr", ("画像", ("attachment_ocr", "future_setting")))
    quick = _json(capsys, "update", quick="")["quick"]
    for key in ("future", "ocr", "collection"):
        assert key not in quick["eligible"] and key in quick["remaining"]


@pytest.mark.parametrize("selection", [
    "team", "notifications", "semantic", "dictionary", "keys", "backup", "accounts", "synthetic",
    "all", "ocr,", "local,local", "ocr,team",
])
def test_quick_update_rejects_unsafe_or_ambiguous_groups_without_echo(config, capsys, selection):
    config.write_text(json.dumps(_quick_config()))
    _json(capsys, "update", quick=selection, rc=2)


def test_quick_update_rejects_a_second_answer_for_a_kept_item(config, capsys):
    config.write_text(json.dumps(_quick_config()))
    for value in ("later", "configure", "keep"):
        _json(capsys, "update", f"ocr={value}", quick="local,ocr", rc=2)


def test_quick_interview_skips_only_the_confirmed_questions(config, capsys, monkeypatch):
    config.write_text(json.dumps(_quick_config()))

    def interview(options, answers):
        prompt = Mock(side_effect=answers)
        monkeypatch.setattr("builtins.input", prompt)
        assert mcs_cli.main(["setup", "survey", "update", *options]) == 0
        output = capsys.readouterr().out
        assert "synthetic" not in output and "回答のまとめ" in output
        return prompt.call_count, output.split("回答のまとめ", 1)[1]

    count, summary = interview([], ["1"] * 16)
    assert count == 16
    assert interview(["--quick"], ["a"] + ["1"] * 10) == (11, summary)
    assert interview(["--quick"], ["１、７"] + ["1"] * 14) == (15, summary)
    assert interview(["--quick"], [""] + ["1"] * 16) == (17, summary)
    assert interview(["--quick=local,ocr"], ["1"] * 14) == (14, summary)


def test_quick_interview_can_reselect_or_cancel_without_a_plan(config, capsys, monkeypatch):
    raw = json.dumps(_quick_config())
    config.write_text(raw)
    prompt = Mock(side_effect=["2", "a", "b", "1,7", "q"])
    monkeypatch.setattr("builtins.input", prompt)
    assert mcs_cli.main(["setup", "survey", "update", "--quick"]) == 130
    out = capsys.readouterr().out
    assert "表示された設問番号" in out and "1/10" in out and "1/14" in out
    assert "回答のまとめ" not in out and "中止" in out and config.read_text() == raw


@pytest.mark.parametrize("bad", [None, "{", "[]", '{"care_team_metadata":0}', '{"care_team_metadata":null}'])
def test_update_does_not_substitute_defaults_for_unreadable_settings(config, capsys, bad):
    if bad is not None:
        config.write_text(bad)
    _json(capsys, "update", rc=1)
    assert (config.read_text() if config.exists() else None) == bad


def test_split_config_uses_effective_view_only(config, monkeypatch, capsys):
    monkeypatch.setattr(setup_config_snapshot, "_init_config_snapshot",
                        lambda: ({"care_team_metadata": False}, ("split", {"synthetic": "synthetic-private"})))
    assert "オフ" in _json(capsys, "update")["questions"][1]["current"]


@pytest.mark.parametrize("bad", [("team=off", "team=off"), ("access=on",), ("team=synthetic",),
                                 ("synthetic=value",), ("ocr=",), ("ocr=configure;synthetic",)])
def test_answers_are_closed_values_and_never_echoed(config, capsys, bad):
    config.write_text("{}")
    _json(capsys, "update", *bad, rc=2)


def test_interview_back_invalid_and_deferred(monkeypatch, capsys, config):
    config.write_text("{}")
    answers = iter(["synthetic", "2", "b", "1", "2", *([""] * 14)])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert mcs_cli.main(["setup", "survey", "update"]) == 0
    out = capsys.readouterr().out
    assert "synthetic" not in out and "表示された番号" in out
    assert "mcs settings plan --set care_team_metadata=false" in out
    assert "sh scripts/mcs install" not in out and "--defer-setup" not in out
    assert "mcs setup init" not in out and "保留した項目" in out
    assert config.read_text() == "{}"


@pytest.mark.parametrize("width", [40, 80])
@pytest.mark.parametrize("choices,options", [
    (["1"] * 5, "--with-tailscale --without-yomitoku"),
    (["2", "2", "1", "2", "2"], "--without-tailscale --no-llm --without-yomitoku --no-services --no-recovery"),
])
def test_interactive_plan_keeps_the_entire_command_on_one_copyable_line(config, monkeypatch, capsys, width,
                                                                       choices, options):
    monkeypatch.setenv("COLUMNS", str(width))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    sections = ["" if key == "dictionary" else "2" for key in setup_sections.SECTIONS]
    monkeypatch.setattr("builtins.input", Mock(side_effect=choices + sections + ["1", "1"]))
    assert mcs_cli.main(["setup", "survey", "install"]) == 0
    lines = capsys.readouterr().out.splitlines()
    flags = "--mode standalone " + options + " --defer-setup"
    preflight = "  sh scripts/mcs install --preflight " + flags
    install = "  sh scripts/mcs install " + flags
    assert [line for line in lines if "sh scripts/mcs install" in line] == [preflight, install]
    first, second = lines.index(preflight), lines.index(install)
    assert "本人が事前確認を承認" in "".join(lines[:first])
    assert "事前確認が成功し、本人が導入を承認" in "".join(lines[first:second])
    sections = ",".join(setup_sections.SECTIONS)
    assert f"  mcs setup init --sections {sections} --set care_team_metadata=false" in lines[second + 1:]
    assert not config.exists()


@pytest.mark.parametrize("stop", ["q", EOFError(), KeyboardInterrupt()])
def test_interview_cancellation_never_produces_a_plan(config, monkeypatch, capsys, stop):
    monkeypatch.setattr("builtins.input", Mock(side_effect=["1", stop]))
    assert mcs_cli.main(["setup", "survey", "install"]) == 130
    out = capsys.readouterr().out
    assert "中止" in out and "mcs setup init" not in out
    assert not config.exists()


@pytest.mark.parametrize("answer,expected", [("はい", True), ("いいえ", False)])
def test_agent_handoff_reuses_answer_but_still_requires_save(monkeypatch, tmp_path, capsys, answer, expected):
    cfg = {**_connected(), "care_team_metadata": False}
    path = _select(monkeypatch, tmp_path, cfg, "team", answer=answer)
    rows = _json(capsys, "update")["questions"]
    command, = _json(capsys, "update", *_answers(rows, team="on"))["plan"]["after"]
    assert mcs_setup.main(shlex.split(command)[2:]) == (0 if expected else 130)
    assert json.loads(path.read_text()) == {**cfg, "care_team_metadata": expected}
    assert "オン（設定で指定）" in capsys.readouterr().out


@pytest.mark.parametrize("params", [["--sections", "basic", "--yes"], ["--sections", "team,synthetic"],
                                     ["--sections", "basic", "--set", "care_team_metadata=false"],
                                     ["--sections", "team", "--set", "care_team_metadata=false",
                                      "--set", "trickle_pages=6"]])
def test_selective_init_rejects_cross_scope_and_unattended_changes(monkeypatch, tmp_path, params):
    path = _select(monkeypatch, tmp_path, _connected(), "team")
    before = Path(path).read_bytes()
    assert mcs_setup.main(["init", *params]) == 1
    assert path.read_bytes() == before
