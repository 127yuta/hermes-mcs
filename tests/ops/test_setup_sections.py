"""Exercise selective setup with synthetic answers, before any persistence or connection."""
from copy import deepcopy

import pytest

import mcs_config
import member_epoch
import semantic_policy
import setup_sections
import setup_wizard


LOCAL = {"runtime_mode": "standalone", "mcs_login_id": "synthetic-login", "notify_target": "off"}


def _walk(monkeypatch, cfg, numbers, answers=None):
    replies = {"setup_detail": "3", "setup_sections": numbers, **(answers or {})}
    seen = []

    def answer(prompt):
        key = prompt.split("設定項目: ", 1)[1].split()[0].rstrip(":")
        assert len(seen) < 100, seen
        seen.append(key)
        value = replies.get(key, "")
        return value.pop(0) if isinstance(value, list) else value

    monkeypatch.setattr("builtins.input", answer)
    return setup_wizard.wizard(cfg), seen


def test_every_question_has_one_home_and_its_original_gate():
    roots = [root for _, group in setup_sections.SECTIONS.values() for root in group]
    assert len(roots) == len(set(roots))
    required = {"runtime_mode", "mcs_login_id"}
    rows = [item for _, items in setup_wizard.WIZARD for item in items]
    assert {row[0].split(".")[0] for row in rows} == set(roots) | required
    entries = setup_sections.selected_entries(setup_wizard.WIZARD, set(setup_sections.SECTIONS), required)
    assert sorted(id(row) for _, row in entries) == sorted(map(id, rows))


@pytest.mark.parametrize("number,section,first", [
    ("1", "collection", "self_posts"),
    ("2", "team", "care_team_metadata"),
    ("3", "stamps", "metadata_shadow"),
    ("4", "notifications", "notify.interactive"),
    ("5", "periodic", "periodic_summary.enabled"),
    ("6", "local", "local_llm.url"),
    ("7", "ocr", "attachment_ocr.enabled"),
    ("8", "extract", "extract.patient_context.enabled"),
    ("9", "signals", "signals.self_reaction_response"),
    ("10", "semantic", "semantic.mode"),
    ("11", "maintenance", "update.mode"),
    ("12", "dictionary", None),
    ("13", "keys", None),
    ("14", "guidance", None),
])
def test_single_selection_keeps_local_defaults(monkeypatch, number, section, first):
    cfg = dict(LOCAL)
    result, seen = _walk(monkeypatch, cfg, number)
    assert result == setup_wizard.Selection(2 if first else 1, frozenset({section}))
    assert seen[:2] == ["setup_detail", "setup_sections"]
    assert seen[2:3] == ([first] if first else [])
    assert all(setup_sections.BY_ROOT[key.split(".")[0]] == section for key in seen[2:])
    assert setup_wizard.workspace_only(cfg)
    assert "stamps.enabled" not in seen and "attachment_ocr.executable" not in seen
    assert "daily_digest.enabled" not in seen and "signals.notify" not in seen
    assert semantic_policy.semantic_config(cfg, key_present=False)[0]["judge"] == "local"
    assert not mcs_config.validate_config(cfg)[0]


def test_first_setup_and_multiple_sections_ask_only_needed_fields(monkeypatch, capsys):
    cfg = {}
    result, seen = _walk(monkeypatch, cfg, ["", "2,99", "７、２ 7"], {
        "mcs_login_id": LOCAL["mcs_login_id"], "care_team_metadata": "1",
        "attachment_ocr.enabled": "1", "attachment_ocr.executable": ["relative", "/opt/synthetic/ocr"],
    })
    assert result == setup_wizard.Selection(4, frozenset({"team", "ocr"}))
    assert seen == ["setup_detail", "setup_sections", "setup_sections", "setup_sections",
                    "runtime_mode", "mcs_login_id", "care_team_metadata", "attachment_ocr.enabled",
                    "attachment_ocr.executable", "attachment_ocr.executable"]
    assert cfg == {**LOCAL, "attachment_ocr": {"enabled": True, "executable": "/opt/synthetic/ocr"}}
    assert member_epoch.enabled(cfg) is True
    text = capsys.readouterr().out
    assert "全3段階" in text and "【手順 3】" in text and "【手順 4】" not in text
    assert "1から14までの番号" in text and LOCAL["mcs_login_id"] not in text


def test_existing_routes_caps_and_legacy_blocks_are_preserved(monkeypatch, capsys):
    cfg = {**LOCAL, "notify_target": "slack:C1234567890", "notify": {"interactive": "slack"},
           "care_team_metadata": True, "extract": {"patient_context_nightly": {"publication": False}},
           "semantic": {"mode": "off", "daily_request_budget": 17},
           "cloud_llm": {"mode": "off", "daily_cost_limit_usd": 2}, "optional_features": {"csdc": True}}
    before = deepcopy(cfg)
    _, seen = _walk(monkeypatch, cfg, "2,8", {
        "care_team_metadata": "2", "extract.patient_context_nightly.enabled": "2",
    })
    assert seen[2:] == ["care_team_metadata", "extract.patient_context_nightly.enabled",
                        "extract.patient_state_context"]
    assert cfg == {**before, "care_team_metadata": False,
                   "extract": {"patient_context_nightly": {"publication": False, "enabled": False}}}
    assert "以前の名簿や電話の確認結果は引き継ぎません" in capsys.readouterr().out


def test_back_undoes_dependent_answers_and_reopens_selection(monkeypatch):
    cfg = dict(LOCAL)
    result, seen = _walk(monkeypatch, cfg, ["7", "2"], {
        "attachment_ocr.enabled": ["1", "b"], "attachment_ocr.executable": "戻る",
        "care_team_metadata": "2",
    })
    assert seen[2:] == ["attachment_ocr.enabled", "attachment_ocr.executable", "attachment_ocr.enabled",
                        "setup_sections", "care_team_metadata"]
    assert result == setup_wizard.Selection(2, frozenset({"team"}))
    assert cfg == {**LOCAL, "care_team_metadata": False}


def test_back_to_recommended_course_keeps_original_step_contract(monkeypatch):
    result, seen = _walk(monkeypatch, dict(LOCAL), "戻る", {"setup_detail": ["3", ""]})
    assert type(result) is int
    assert seen[:4] == ["setup_detail", "setup_sections", "setup_detail", "mcs_login_id"]


def test_stamp_sending_still_needs_an_operator_and_confirmed_account(monkeypatch):
    cfg = {**LOCAL, "remote_access": {"tailnet_host": "synthetic.example.ts.net"},
           "stamps": {"operators": ["homecare:8"], "enabled": False}}
    _, seen = _walk(monkeypatch, cfg, "3", {"stamps.enabled": ["1", "2"]})
    assert seen.count("stamps.enabled") == 2 and cfg["stamps"]["enabled"] is False
    cfg["mcs_account_user_id"] = 7
    _, seen = _walk(monkeypatch, cfg, "3", {"stamps.enabled": "1"})
    assert seen.count("stamps.enabled") == 1 and cfg["stamps"]["enabled"] is True
    assert "notify.interactive" not in seen and cfg["stamps"]["operators"] == ["homecare:8"]


@pytest.mark.parametrize("numbers", ["q", "2,7"])
def test_cancel_does_not_publish_partial_answers(monkeypatch, numbers):
    cfg = {"runtime_mode": "standalone", "mcs_login_id": "synthetic-login"}
    before = deepcopy(cfg)
    with pytest.raises(KeyboardInterrupt):
        _walk(monkeypatch, cfg, numbers, {"care_team_metadata": "1", "attachment_ocr.enabled": "中止"})
    assert cfg == before


@pytest.mark.parametrize("target,notice", [(None, "記録だけ残します"), ("slack:new", "今回は作成しません"),
                                           ("slack:C1234567890", "設定済みの送り先 slack:C1234567890")])
def test_summary_alone_never_changes_the_patient_bearing_target(monkeypatch, capsys, target, notice):
    cfg = dict(LOCAL)
    if target:
        cfg["periodic_summary"] = {"target": target}
    _, seen = _walk(monkeypatch, cfg, "5", {"periodic_summary.enabled": "1"})
    assert "periodic_summary.target" not in seen and "daily_digest.enabled" not in seen
    assert not any(key.startswith("notify.") for key in seen)
    assert cfg == {**LOCAL, "periodic_summary": {"enabled": True, **({"target": target} if target else {})}}
    output = capsys.readouterr().out
    assert notice in output and "設定・変更・解除" in output


def test_summary_and_notifications_use_the_existing_slack_scope_questions(monkeypatch, capsys):
    cfg = dict(LOCAL)
    result, seen = _walk(monkeypatch, cfg, "5,4", {
        "notify.interactive": "slack", "notify_target": "slack:C1234567890",
        "periodic_summary.enabled": "1", "periodic_summary.target": "slack:new",
        "notify.slack.application_id": "A1234567890", "notify.slack.team_id": "T1234567890",
        "notify.slack.allowed_user_ids": "U1234567890", "notify.slack.project_ids_auto": "2",
        "notify.slack.project_ids": ["", "101"],
    })
    assert seen.index("periodic_summary.target") < seen.index("notify.slack.application_id")
    assert "daily_digest.enabled" in seen and seen.count("notify.slack.project_ids") == 2
    assert cfg["notify"]["slack"]["project_ids"] == [101]
    assert cfg["periodic_summary"]["target"] == "slack:new"
    headings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("【手順 ")]
    assert result.step == len(headings) + 1
    assert headings[-1].endswith(f"全{len(headings)}段階）")


@pytest.mark.parametrize("access", [False, True])
@pytest.mark.parametrize("confirmed", [False, True])
def test_review_distinguishes_existing_transfers_from_new_writes(monkeypatch, capsys, access, confirmed):
    cfg = {**LOCAL, "notify_target": "slack:C1234567890",
           "periodic_summary": {"enabled": True, "target": "slack:new"}}
    if access:
        cfg["install_args"] = ["--with-tailscale"]
    if confirmed:
        cfg["mcs_account_user_id"] = 77
    monkeypatch.setattr("builtins.input", lambda _: "")
    plan = setup_wizard.Selection(2, frozenset({"team"}))
    assert not setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={}, selection=plan)
    text = capsys.readouterr().out
    assert "今回選んだ機能" in text and "他職種一覧" in text
    assert "外部通知の接続設定やチャンネル作成は行いません" in text
    assert "固定URLや職員登録は変更しません" in text
    assert ("mcs setup accounts" in text) is access
    assert ("mcs setup browser" in text) is (not access and not confirmed)
    for word in ("Keychain", "独立接続", "専用チャンネル #mcs-matome を作成", "専用Chrome", "辞書は続く"):
        assert word not in text
    for word in ("slack:C1234567890", "外部AI合計費用上限", "個別のスタンプ操作",
                 "1台のMacに登録できるのは1テナント", "テナント種別は「薬局」のみ"):
        assert word in text
    plan = setup_wizard.Selection(2, frozenset({"keys", "notifications", "dictionary", "guidance"}))
    assert not setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={}, selection=plan, first_login=True)
    text = capsys.readouterr().out
    for word in ("Keychain", "独立接続", "患者情報の外部送信や利用料金", "医薬品辞書", "照合には承認", "別途同意"):
        assert word in text
    assert "専用チャンネル #mcs-matome を作成" not in text and "作成待ち" in text
    plan = setup_wizard.Selection(2, frozenset({"notifications", "periodic"}))
    assert not setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={}, selection=plan)
    assert "専用チャンネル #mcs-matome を作成" in capsys.readouterr().out


@pytest.mark.parametrize("course", ["1", "2", "3"])
@pytest.mark.parametrize("saved,state", [(None, "オン（未指定のため既定値）"),
                                         (True, "オン（設定で指定）"), (False, "オフ（設定で指定）")])
def test_existing_install_shows_and_keeps_the_effective_team_choice(monkeypatch, capsys, course, saved, state):
    cfg = dict(LOCAL)
    if saved is not None:
        cfg["care_team_metadata"] = saved
    plan, seen = _walk(monkeypatch, cfg, "2", {"setup_detail": course})
    questions = capsys.readouterr().out
    assert ("care_team_metadata" in seen) == (course != "1")
    if course != "1":
        assert state in questions
        assert "オフにした設定は更新後も維持します" in questions
    assert ("care_team_metadata" in cfg) == (saved is not None)
    assert cfg.get("care_team_metadata") is saved
    assert member_epoch.enabled(cfg) is (saved is not False)
    selection = plan if course == "3" else None
    assert not setup_wizard.confirm_save(cfg, plugin_profile=None, key_presence={}, selection=selection)
    preview = capsys.readouterr().out
    assert state in preview and "24時間以上" in preview and "本人確認" in preview
    assert "氏名や連絡先は保存しません" in preview
    assert "未指定ならオン" in preview and "オフにした設定は更新後も維持します" in preview


def test_unspecified_team_default_can_be_disabled_on_first_install_and_persists(monkeypatch):
    cfg = {"runtime_mode": "standalone"}
    _walk(monkeypatch, cfg, "2", {"mcs_login_id": LOCAL["mcs_login_id"], "care_team_metadata": "2"})
    assert cfg == {**LOCAL, "care_team_metadata": False}
    _, seen = _walk(monkeypatch, cfg, "2", {"care_team_metadata": ["-", ""]})
    assert seen.count("care_team_metadata") == 2
    assert cfg["care_team_metadata"] is False and not member_epoch.enabled(cfg)


@pytest.mark.parametrize("invalid", [None, 1, 0, "false"])
def test_malformed_team_value_cannot_become_the_new_default_on_enter(monkeypatch, invalid):
    cfg = {**LOCAL, "care_team_metadata": invalid}
    assert mcs_config.validate_config(cfg)[0]
    _, seen = _walk(monkeypatch, cfg, "2", {"care_team_metadata": ["", "2"]})
    assert seen.count("care_team_metadata") == 2
    assert cfg["care_team_metadata"] is False and not mcs_config.validate_config(cfg)[0]
