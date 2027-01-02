"""Unified settings command: change collection, guarded apply and machine-readable plan."""
from datetime import datetime
import json
from types import SimpleNamespace

import pytest

import mcs_util
import settings_cli


@pytest.fixture
def conf(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "mcs_login_id": "synthetic-login",
        "notify_target": "slack:C11111111",
        "notify": {"interactive": "slack", "route_epoch": 4,
                   "slack": {"profile": "synthetic", "application_id": "A1",
                             "team_id": "T1", "channel_id": "C11111111",
                             "allowed_user_ids": ["U1"], "project_ids_auto": True}},
        "install_args": ["--with-tailscale"],
        "remote_access": {},
    }))
    monkeypatch.setattr(mcs_util, "CONF_PATH", str(path))
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(settings_cli, "sync_services", lambda: 0)
    monkeypatch.setattr(settings_cli, "restart_connections", lambda cfg: None)
    monkeypatch.setattr(settings_cli, "sync_hermes_card_scope", lambda cfg, previous=None: True)

    def approve(req):
        # Read-only tests also exercise the state of an installation before its first ledger.
        from ledger import Ledger
        import mcs_requests
        db = tmp_path / "data" / "ledger.db"
        if not db.exists():
            db.parent.mkdir(exist_ok=True)
            Ledger(str(db)).close()
        return mcs_requests.apply_local_operation(req)

    monkeypatch.setattr(settings_cli, "record_settings_approval", approve)
    return path


def _args(**values):
    base = dict(notify_card=None, notify_text=None, notify_system=None,
                preview_privacy=None, card_thread=None, semantic_mode=None,
                ocr=None, ocr_executable=None, local_llm_url=None,
                local_llm_model=None, local_llm_admission=None,
                runtime_mode=None, set=None, local_screen=None,
                digest_compact=None, digest_skip_quiet=None,
                morning_brief=None, morning_brief_suppress_digest=None,
                confirm_human=True, reason="synthetic approval", command_id=None,
                actor="synthetic-human", expected_config_hash=None)
    base.update(values)
    return SimpleNamespace(**base)


def test_target_change_increments_route_epoch_atomically(conf):
    args = _args(notify_text="discord:123456789012345678")
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(conf.read_text())
    assert saved["notify_target"] == "discord:123456789012345678"
    assert saved["notify"]["route_epoch"] == 5


@pytest.fixture
def receipt_conf(conf, monkeypatch):
    from ledger import Ledger
    import mcs_requests

    (conf.parent / "data").mkdir(exist_ok=True)
    Ledger(str(conf.parent / "data" / "ledger.db")).close()
    monkeypatch.setattr(settings_cli, "record_settings_approval", mcs_requests.apply_local_operation)
    return conf


@pytest.mark.parametrize("key", ["notify_target", "notify_system_target"])
def test_set_target_plan_matches_receipt_save_and_restart(receipt_conf, monkeypatch, capsys, key):
    import settings_ops
    conf = receipt_conf
    restarted = []
    monkeypatch.setattr(settings_cli, "restart_connections", restarted.append)
    before = conf.read_bytes()
    args = _args(set=[f'{key}="slack:C22222222"'])
    assert settings_cli.plan(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["changes"] == {key: "slack:C22222222", "notify.route_epoch": 5}
    assert plan["effects"] == ["config", "notification_worker", "route_epoch"]
    assert conf.read_bytes() == before and not restarted

    args.command_id = "11111111-1111-4111-8111-111111111111"
    args.expected_config_hash = plan["expected_config_hash"]
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(conf.read_text())
    receipt = settings_ops.stored_receipt(args.command_id)
    assert receipt["actor"] == args.actor and receipt["reason"] == args.reason
    assert receipt["settings_apply"]["changes"] == plan["changes"]
    assert saved[key] == "slack:C22222222"
    assert saved["notify"]["route_epoch"] == 5
    assert restarted == [saved]


def test_set_targets_share_one_automatic_epoch_with_other_route_changes(conf):
    args = _args(notify_card="off", notify_text="off",
                 set=['notify_target="local"', 'notify_system_target="off"', "notify.route_epoch=99"])
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(conf.read_text())
    assert saved["notify_target"] == "local" and saved["notify_system_target"] == "off"
    assert saved["notify"]["interactive"] == "off"
    assert saved["notify"]["route_epoch"] == 5


@pytest.mark.parametrize("section", ["notify", "notify.slack"])
@pytest.mark.parametrize("change", ["channel", "users", "remove", "metadata"])
def test_set_scope_uses_final_destination_in_plan_receipt_and_save(receipt_conf, capsys, section, change):
    import settings_ops
    cfg = json.loads(receipt_conf.read_text())
    if change == "remove":
        cfg["notify"]["interactive"] = "off"
        receipt_conf.write_text(json.dumps(cfg))
    notify = cfg["notify"]
    if change == "remove":
        del notify["slack"]
    elif change == "channel":
        notify["slack"]["channel_id"] = "C22222222"
    elif change == "users":
        notify["slack"]["allowed_user_ids"] = ["U2"]
    else:
        notify["slack"]["user_names"] = {"U1": "synthetic"}
    value = notify if section == "notify" else notify.get("slack")
    args = _args(set=[f"{section}={json.dumps(value)}"], command_id="11111111-1111-4111-8111-111111111111")
    assert settings_cli.plan(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert ("route_epoch" in plan["effects"]) is (change != "metadata")
    args.expected_config_hash = plan["expected_config_hash"]
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(receipt_conf.read_text())
    assert saved["notify"] == {**notify, "route_epoch": 4 if change == "metadata" else 5}
    assert settings_ops.stored_receipt(args.command_id)["settings_apply"]["changes"] == plan["changes"]


@pytest.mark.parametrize("member", ['notify.interactive="slack"', "notify.route_epoch=99"])
@pytest.mark.parametrize("reverse", [False, True])
def test_contradictory_notify_members_are_rejected_before_approval(conf, capsys, monkeypatch, member, reverse):
    before = conf.read_bytes()
    block = {**json.loads(before)["notify"], "interactive": "off"}
    options = ["notify=" + json.dumps(block), member]
    args = _args(notify_card="off", set=options[::-1] if reverse else options)
    monkeypatch.setattr(settings_cli, "record_settings_approval", lambda req: pytest.fail("unexpected approval"))
    assert settings_cli.plan(args) == 2
    assert json.loads(capsys.readouterr().out)["changed"] is False
    assert settings_cli.apply_settings(args) == 2
    assert conf.read_bytes() == before


def test_matching_notify_section_and_member_switch_cards_once(conf):
    block = {**json.loads(conf.read_text())["notify"], "interactive": "off"}
    args = _args(set=['notify.interactive="slack"', "notify=" + json.dumps(block), 'notify.interactive="off"'])
    assert settings_cli.apply_settings(args) == 0
    assert json.loads(conf.read_text())["notify"] == {**block, "route_epoch": 5}


def test_last_set_restores_generation_scope_and_card_without_restart(conf, monkeypatch, capsys):
    before = json.loads(conf.read_text())
    scope = before["notify"]["slack"]
    args = _args(notify_card="off", set=['notify.interactive="slack"', "notify.route_epoch=99",
                 "notify.route_epoch=4", "notify.slack=null", "notify.slack=" + json.dumps(scope),
                 "notify_max_age_h=24"])
    monkeypatch.setattr(settings_cli, "restart_connections", lambda cfg: pytest.fail("unexpected restart"))
    assert settings_cli.plan(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["effects"] == ["config"] and plan["changes"] == {"notify_max_age_h": 24}
    assert settings_cli.apply_settings(args) == 0
    assert json.loads(conf.read_text()) == {**before, "notify_max_age_h": 24}


@pytest.mark.parametrize("epoch", [4, 10**9])
@pytest.mark.parametrize("field", ["allowed_user_ids", "project_ids"])
def test_reordering_scope_preserves_epoch_and_requested_order(conf, capsys, epoch, field):
    cfg = json.loads(conf.read_text())
    cfg["notify"]["route_epoch"] = epoch
    scope = cfg["notify"]["slack"]
    scope.update(allowed_user_ids=["U1", "U2"], project_ids=[101, 102], project_ids_auto=False)
    conf.write_text(json.dumps(cfg))
    scope[field].reverse()
    args = _args(set=["notify.slack=" + json.dumps(scope)])
    assert settings_cli.plan(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert "route_epoch" not in plan["effects"]
    assert plan["changes"] == {"notify.slack": scope}
    assert settings_cli.apply_settings(args) == 0
    assert json.loads(conf.read_text())["notify"] == cfg["notify"]


@pytest.mark.parametrize("epoch", [4, 10**9])
@pytest.mark.parametrize("method", ["projects", "section", "both"])
def test_reordering_manual_projects_with_implicit_defaults_keeps_saved_epoch(receipt_conf, capsys, epoch, method):
    import settings_ops
    cfg = json.loads(receipt_conf.read_text())
    notify = cfg["notify"]
    notify["route_epoch"] = epoch
    del notify["slack"]["project_ids_auto"]
    notify["slack"]["project_ids"] = [101, 102]
    receipt_conf.write_text(json.dumps(cfg))
    notify["slack"]["project_ids"].reverse()
    options = {}
    if method != "section":
        options["slack_projects"] = "102,101"
    if method != "projects":
        options["set"] = ["notify=" + json.dumps({k: v for k, v in notify.items() if k != "route_epoch"})]
    args = _args(**options, command_id="11111111-1111-4111-8111-111111111111")
    assert settings_cli.plan(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert "route_epoch" not in plan["effects"]
    args.expected_config_hash = plan["expected_config_hash"]
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(receipt_conf.read_text())["notify"]
    assert saved["route_epoch"] == epoch
    assert saved["slack"]["project_ids"] == [102, 101]
    assert saved["slack"].get("project_ids_auto", False) is False
    assert settings_ops.stored_receipt(args.command_id)["settings_apply"]["changes"] == plan["changes"]


def test_whole_notify_without_epoch_still_advances_on_effective_project_change(conf):
    cfg = json.loads(conf.read_text())
    scope = cfg["notify"]["slack"]
    del scope["project_ids_auto"]
    scope["project_ids"] = [101, 102]
    conf.write_text(json.dumps(cfg))
    replacement = {"slack": {**scope, "project_ids": [102, 103]}, "interactive": "slack"}
    assert settings_cli.apply_settings(_args(set=["notify=" + json.dumps(replacement)])) == 0
    assert json.loads(conf.read_text())["notify"] == {**replacement, "route_epoch": 5}


@pytest.mark.parametrize("reverse", [False, True])
def test_explicit_counter_removal_in_section_is_not_an_omitted_counter(receipt_conf, capsys, reverse):
    import settings_ops
    cfg = json.loads(receipt_conf.read_text())
    cfg["notify"] = {"interactive": "off", "route_epoch": 4}
    receipt_conf.write_text(json.dumps(cfg))
    section = {"interactive": "off", "card_thread": True}
    options = ["notify=" + json.dumps(section), "notify.route_epoch=null"]
    args = _args(set=options[::-1] if reverse else options, command_id="11111111-1111-4111-8111-111111111111")
    assert settings_cli.plan(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["changes"] == {"notify": section}
    args.expected_config_hash = plan["expected_config_hash"]
    assert settings_cli.apply_settings(args) == 0
    assert json.loads(receipt_conf.read_text())["notify"] == section
    assert settings_ops.stored_receipt(args.command_id)["settings_apply"]["changes"] == plan["changes"]


@pytest.mark.parametrize("option,assignment,impact", [
    ({"semantic_mode": "off"}, 'semantic.mode="off"', "external_ai"),
    ({"ocr": "off"}, "attachment_ocr.enabled=false", "ocr"),
    ({"local_llm_admission": "off"}, "local_llm.admission=false", "local_ai"),
])
def test_approval_plan_reports_effect_of_final_set(conf, capsys, option, assignment, impact):
    cfg = json.loads(conf.read_text())
    cfg.update(semantic={"mode": "assist"}, local_llm={"admission": True}, attachment_ocr={"enabled": True})
    conf.write_text(json.dumps(cfg))
    for args in (_args(**option, set=[assignment]), _args(set=[assignment])):
        assert settings_cli.plan(args) == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["effects"] == ["config", impact]


def test_last_set_can_restore_other_options_without_leaving_effects(conf):
    cfg = json.loads(conf.read_text())
    cfg.update(semantic={"mode": "assist"}, local_llm={"admission": True}, attachment_ocr={"enabled": True})
    args = _args(semantic_mode="shadow", local_llm_admission="off", ocr="off",
                 set=['semantic.mode="assist"', "local_llm.admission=true", "attachment_ocr.enabled=true"])
    assert settings_cli.collect_changes(args, cfg) == ({}, [])


def test_set_removing_system_target_advances_the_default_epoch(conf):
    cfg = json.loads(conf.read_text())
    cfg["notify_system_target"] = "off"
    del cfg["notify"]["route_epoch"]
    conf.write_text(json.dumps(cfg))
    assert settings_cli.apply_settings(_args(set=["notify_system_target=null"])) == 0
    saved = json.loads(conf.read_text())
    assert "notify_system_target" not in saved
    assert saved["notify"]["route_epoch"] == 2


@pytest.mark.parametrize("epoch", [0, True, "invalid", 10**9])
def test_set_target_rejects_invalid_or_exhausted_epoch_before_approval(conf, monkeypatch, capsys, epoch):
    cfg = json.loads(conf.read_text())
    cfg["notify"]["route_epoch"] = epoch
    conf.write_text(json.dumps(cfg))
    monkeypatch.setattr(settings_cli, "record_settings_approval", lambda req: pytest.fail("unexpected approval"))
    args = _args(set=['notify_target="off"'])
    assert settings_cli.plan(args) == 2
    assert "notify.route_epoch" in json.loads(capsys.readouterr().out)["error"]
    assert settings_cli.apply_settings(args) == 2
    assert json.loads(conf.read_text()) == cfg


def test_restoring_targets_keeps_only_unrelated_changes(conf, monkeypatch):
    args = _args(notify_text="off", set=['notify_target="slack:C11111111"', 'notify_system_target="off"',
                                        "notify_system_target=null", "notify_max_age_h=24"])
    cfg = json.loads(conf.read_text())
    assert settings_cli.collect_changes(args, cfg) == ({"notify_max_age_h": 24}, ["config"])
    restarted = []
    monkeypatch.setattr(settings_cli, "restart_connections", restarted.append)
    assert settings_cli.apply_settings(args) == 0
    assert json.loads(conf.read_text()) == {**cfg, "notify_max_age_h": 24}
    assert not restarted


def test_notify_off_is_saved_instead_of_removing_required_target(conf):
    args = _args(notify_text="off", notify_system="off")
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(conf.read_text())
    assert saved["notify_target"] == "off"
    assert saved["notify_system_target"] == "off"


@pytest.mark.parametrize("options", [
    {"notify_text": "none"}, {"set": ["notify_target=null"]},
    {"set": ['notify_target=""']}, {"set": ["notify_target=false"]},
])
def test_invalid_required_target_is_rejected_in_plan_and_apply(conf, monkeypatch, capsys, options):
    before = conf.read_bytes()
    monkeypatch.setattr(settings_cli, "record_settings_approval", lambda req: pytest.fail("unexpected approval"))
    args = _args(**options)
    assert settings_cli.plan(args) == 2
    report = json.loads(capsys.readouterr().out)
    assert "notify_target" in report["error"] and "apply_args" not in report
    assert settings_cli.apply_settings(args) == 2
    assert conf.read_bytes() == before


def test_unchanged_target_does_not_create_route_noise(conf):
    args = _args(notify_text="slack:C11111111")
    assert settings_cli.apply_settings(args) == 0
    assert json.loads(conf.read_text())["notify"]["route_epoch"] == 4


def test_invalid_destination_is_rejected_before_write(conf):
    args = _args(notify_text="teams:bad")
    assert settings_cli.apply_settings(args) == 2
    assert json.loads(conf.read_text())["notify_target"] == "slack:C11111111"


def test_apply_requires_human_reason(conf):
    args = _args(notify_card="off", confirm_human=False)
    assert settings_cli.apply_settings(args) == 2
    assert json.loads(conf.read_text())["notify"]["interactive"] == "slack"


def test_ocr_enable_requires_executable(conf):
    args = _args(ocr="on")
    assert settings_cli.apply_settings(args) == 2
    assert "attachment_ocr" not in json.loads(conf.read_text())


def test_plan_is_machine_readable_and_notes_installer_capability(conf, capsys):
    args = _args(ocr="on", ocr_executable="/opt/synthetic/bin/ocr")
    assert settings_cli.plan(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["route"] == "apply"
    assert report["changes"]["attachment_ocr.enabled"] is True
    assert any("yomitoku" in note for note in report["notes"])


def test_config_only_change_reports_saved_once(conf, capsys):
    assert settings_cli.apply_settings(_args(set=["notify_max_age_h=24"])) == 0
    assert json.loads(conf.read_text())["notify_max_age_h"] == 24
    assert capsys.readouterr().out.count("設定を保存しました。") == 1


def test_set_accepts_json_and_preserves_null_removal_semantics(conf):
    args = _args(set=["notify.card_thread=false", "notify_max_age_h=24"])
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(conf.read_text())
    assert saved["notify"]["card_thread"] is False
    assert saved["notify_max_age_h"] == 24


@pytest.mark.parametrize("key", ["cloud_llm.reextract_backlog_until", "cloud_llm.semantic_backlog_until"])
def test_set_null_on_a_backlog_end_saves_a_stop_instead_of_reopening_the_default(conf, key):
    import cloud_policy
    import settings_ops
    section, name = key.split(".")
    assert settings_cli.apply_settings(_args(set=[f"{key}=null"])) == 0    # missing key: null is recorded
    saved = json.loads(conf.read_text())
    assert name in saved[section] and saved[section][name] is None
    # A dated end is valid only under spending caps; a period budget provides them.
    assert settings_cli.apply_settings(_args(set=[
        'cloud_llm.window_start="2026-11-01T00:00:00+09:00"', "cloud_llm.window_budget_usd=60",
        f'{key}="2999-01-01T00:00:00+09:00"'])) == 0
    assert settings_cli.apply_settings(_args(set=[f"{key}=null"])) == 0
    assert json.loads(conf.read_text())[section][name] is None
    assert settings_ops.edit_copy({section: {name: "2999-01-01T00:00:00+09:00"}}, {key: None}) \
        == {section: {name: None}}
    # A plain setting keeps null as removal.
    assert settings_ops.edit_copy({section: {"window_budget_usd": 60}}, {f"{section}.window_budget_usd": None}) \
        == {section: {}}
    assert key in cloud_policy.NULL_KEPT_SETTINGS

@pytest.mark.parametrize("key", ["reextract_backlog_until", "semantic_backlog_until"])
def test_backlog_end_display_tells_a_stop_and_an_uncapped_default_from_sending(key):
    import cloud_policy
    default = {"value": cloud_policy.BACKLOG_DEFAULT, "source": "default"}
    assert settings_cli._shown({**default, "spending_capped": True}, key).startswith("期限なし（費用上限あり）")
    assert settings_cli._shown({**default, "spending_capped": False}, key).startswith("送信しない（費用上限なし）")
    assert settings_cli._shown({"value": None, "source": "config"}, key).startswith("停止中")
    assert settings_cli._shown({"value": None, "source": "config"}, "until").startswith("なし")

@pytest.mark.parametrize("command", ["plan", "apply"])
def test_invalid_set_value_is_not_echoed(conf, capsys, command):
    before = conf.read_bytes()
    assert settings_cli.main([command, "--set", "notify_max_age_h=24",
                              "--set", "notify.api_key=SYNTHETIC-PRIVATE-MARKER"]) == 2
    output = capsys.readouterr()
    assert "SYNTHETIC-PRIVATE-MARKER" not in output.out + output.err
    if command == "plan":
        assert json.loads(output.out)["changed"] is False
    assert "2個目の --set" in output.out and "JSON" in output.out
    assert conf.read_bytes() == before


@pytest.mark.parametrize(("mode", "direct", "meaning"), [
    ("personal", True, "個人端末・承認済みの共用PC（職員の権限に応じて編集可能）"),
    ("personal", False, "個人用・閲覧専用"), ("staff", False, "職員用・閲覧専用"),
    (None, False, "職員の権限に応じて編集可能"),
])
def test_edit_describes_saved_mode_without_publishing_or_prompting(conf, capsys, monkeypatch, mode, direct, meaning):
    remote = {"tailnet_host": "demo.example-tailnet.ts.net"}
    if mode:
        remote["viewer"] = mode
    if direct:
        remote["https_identity"] = "a" * 64
    cfg = json.loads(conf.read_text())
    cfg["remote_access"] = remote
    cfg["notify"]["preview_privacy"] = "initial"
    conf.write_text(json.dumps(cfg))
    before = conf.read_bytes()
    monkeypatch.setattr(settings_cli, "record_settings_approval", lambda *_: pytest.fail("unexpected approval"))
    assert settings_cli.main(["edit"]) == 0
    out = capsys.readouterr().out
    assert meaning in out and "mcs setup remote --url" in out
    assert ("Tailscale専用IPのHTTPS" in out) == direct
    assert ("閲覧専用" in out) == (bool(mode) and not direct)
    assert remote["tailnet_host"] not in out and "a" * 64 not in out
    assert "本文中の氏名は伏せません" in out and "mcs settings plan --preview-privacy minimal" in out
    assert "対話式" not in out and "slack:<" not in out
    assert conf.read_bytes() == before


@pytest.mark.parametrize("value,expected", [(None, "未宣言"), (False, "off"), (True, "on")])
def test_list_shows_tailscale_derp_policy_declaration(conf, capsys, value, expected):
    cfg = json.loads(conf.read_text())
    if value is not None:
        cfg["tailscale_derp_tokyo_only"] = value
    conf.write_text(json.dumps(cfg))
    assert settings_cli.main(["list", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)["local_screen"]["tailscale_derp_tokyo_only"]
    assert shown == {"declared": value is not None, "value": value}
    assert settings_cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert f"tailscale_derp_tokyo_only: {expected}" in out
    assert "on のときだけ mcs doctor --probe services で確認し" in out
    assert "Tailscaleの設定は変えません" in out


def test_tailscale_derp_policy_can_be_planned_as_an_independent_boolean(conf, capsys):
    before = conf.read_bytes()
    assert settings_cli.plan(_args(set=["tailscale_derp_tokyo_only=true"])) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["changes"] == {"tailscale_derp_tokyo_only": True}
    assert planned["effects"] == ["config"]
    assert planned["notes"] == ["tailscale_derp_tokyo_only は診断の対象を決めるだけで、Tailscaleの設定は変えません。"]
    assert conf.read_bytes() == before


def test_plan_reports_screen_policy_after_the_requested_changes(conf, capsys):
    cfg = json.loads(conf.read_text())
    cfg["remote_access"] = {"tailnet_host": "demo.example-tailnet.ts.net", "viewer": "staff"}
    conf.write_text(json.dumps(cfg))
    before = conf.read_bytes()
    for args, expected in [
        (["on"], "職員用・閲覧専用"), (["on", "--set", "remote_access.viewer=null"], "編集可能"),
        (["on", "--set", 'remote_access.viewer="personal"'], "個人用・閲覧専用"),
        (["on", "--set", "remote_access=null"], "編集可能"), (["off"], "全端末"),
    ]:
        assert settings_cli.main(["plan", "--local-screen", *args]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["requires_human_confirmation"] is True
        assert any(expected in note for note in report["notes"])
        assert conf.read_bytes() == before


def test_terminal_shows_the_same_morning_labels_as_setup(conf, capsys, monkeypatch):
    import sys
    from setup_wizard import FEATURES

    monkeypatch.setenv("COLUMNS", "40")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert settings_cli.main(["list"]) == 0
    out = capsys.readouterr().out
    for key in ("daily_digest.compact_with_periodic", "daily_digest.skip_when_quiet",
                "periodic_summary.morning_brief", "periodic_summary.morning_brief_suppress_digest"):
        assert FEATURES[key][0] in out
    assert settings_cli.main(["list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["periodic_summary"]["morning_brief"]["value"] is True


def test_morning_delivery_flags_can_be_changed_and_listed(conf, capsys):
    args = _args(digest_compact="off", digest_skip_quiet="off",
                 morning_brief="off", morning_brief_suppress_digest="off")
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(conf.read_text())
    assert saved["daily_digest"]["compact_with_periodic"] is False
    assert saved["daily_digest"]["skip_when_quiet"] is False
    assert saved["periodic_summary"]["morning_brief"] is False
    assert saved["periodic_summary"]["morning_brief_suppress_digest"] is False
    assert settings_cli.main(["list"]) == 0
    out = capsys.readouterr().out
    for key in ("daily_digest.compact_with_periodic", "daily_digest.skip_when_quiet",
                "periodic_summary.morning_brief", "periodic_summary.morning_brief_suppress_digest"):
        assert f"  {key}: off（設定）" in out
    assert "mcs settings plan --digest-compact off" in out


@pytest.mark.parametrize("summary,value,source", [
    ({}, True, "default"),
    ({"morning_brief": False}, False, "default"),
    ({"morning_brief": True}, True, "default"),
    ({"morning_brief": True, "morning_brief_suppress_digest": False}, False, "config"),
    ({"morning_brief": True, "morning_brief_suppress_digest": True}, True, "config"),
])
def test_list_morning_suppression_matches_runtime_and_preserves_source(conf, capsys, summary, value, source):
    import summary_schedule
    cfg = json.loads(conf.read_text())
    cfg["periodic_summary"] = {"enabled": True, **summary}
    conf.write_text(json.dumps(cfg))
    assert settings_cli.main(["list", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)["periodic_summary"]["morning_brief_suppress_digest"]
    assert shown == {"value": value, "source": source}
    assert shown["value"] is summary_schedule.settings(cfg)["morning_brief_suppress_digest"]
    if not value and source == "default":
        assert settings_cli.main(["list"]) == 0
        assert "periodic_summary.morning_brief_suppress_digest: off（既定）" in capsys.readouterr().out
    assert json.loads(conf.read_text()) == cfg


@pytest.mark.parametrize("options,expected", [
    ({"morning_brief": "on"}, False),
    ({"morning_brief": "on", "morning_brief_suppress_digest": "on"}, True),
    ({"morning_brief": "on", "morning_brief_suppress_digest": "off"}, False),
    ({"set": ["periodic_summary.morning_brief=true"]}, False),
    ({"set": ["periodic_summary.morning_brief=true", "periodic_summary.morning_brief_suppress_digest=true"]}, True),
])
def test_morning_brief_only_suppresses_digest_on_request(options, expected):
    cfg = {"periodic_summary": {"morning_brief": False}}
    changes, effects = settings_cli.collect_changes(_args(**options), cfg)
    assert changes == {"periodic_summary.morning_brief": True,
                       "periodic_summary.morning_brief_suppress_digest": expected}
    assert effects == ["config"]
    assert cfg == {"periodic_summary": {"morning_brief": False}}


def test_morning_brief_respects_saved_flags_and_explicit_resets():
    cfg = {"periodic_summary": {"morning_brief": False}}
    args = _args(morning_brief_suppress_digest="off")
    assert settings_cli.collect_changes(args, cfg) == ({}, [])
    args = _args(morning_brief="on", set=["periodic_summary.morning_brief_suppress_digest=null"])
    assert settings_cli.collect_changes(args, cfg)[0] == {"periodic_summary.morning_brief": True}
    cfg["periodic_summary"]["morning_brief_suppress_digest"] = False
    assert settings_cli.collect_changes(_args(morning_brief="on"), cfg)[0] == {"periodic_summary.morning_brief": True}


def test_morning_delivery_only_describes_a_configured_patient_route():
    cfg = {"daily_digest": {"enabled": True}, "notify_system_target": "discord:1234"}
    assert settings_cli.morning_delivery(cfg) == "なし"
    cfg["notify"] = {"interactive": "discord", "discord": {"channel_id": "1"}}
    assert settings_cli.morning_delivery(cfg) == "なし"
    cfg["notify"]["discord"].update(profile="synthetic", application_id="2", guild_id="3")
    assert settings_cli.morning_delivery(cfg) == "日次サマリーを単独で送信"


@pytest.mark.parametrize("summary,with_digest,without_digest", [
    ({"schedule": [{"times": ["12:00", "15:30"]}]}, "日次サマリーを単独で送信", "なし"),
    ({"schedule": [{"start": "13:00", "end": "18:00", "interval_min": 60}]}, "日次サマリーを単独で送信", "なし"),
    ({"schedule": [{"times": ["15:30", "08:00"]}]}, "まとめ配信に合流（日次サマリーは抑止）", "まとめ配信"),
    ({"schedule": [{"times": ["08:30", "16:00"]}]}, "まとめ配信と日次サマリー", "まとめ配信"),
    ({"morning_brief": False}, "日次サマリーを単独で送信", "なし"),
    ({"target": "slack:new"}, "日次サマリーを単独で送信", "なし"),
    ({"schedule": [{"times": ["25:00"]}]}, "日次サマリーを単独で送信", "なし"),
    ({}, "まとめ配信に合流（日次サマリーは抑止）", "まとめ配信"),
])
def test_morning_delivery_requires_a_scheduled_brief_and_a_patient_route(summary, with_digest, without_digest):
    cfg = {"runtime_mode": "standalone", "notify_target": "discord:1",
           "daily_digest": {"enabled": True, "hour_jst": 8},
           "periodic_summary": {"enabled": True, "target": "discord:2", **summary}}
    now = datetime.fromisoformat("2026-10-01T06:00:00+09:00").timestamp()
    assert settings_cli.morning_delivery(cfg, now=now) == with_digest
    cfg["notify_target"] = "local"
    assert settings_cli.morning_delivery(cfg, now=now) == without_digest


def test_morning_delivery_uses_the_next_morning_in_japan_and_observes_holidays():
    cfg = {"notify_target": "discord:1", "daily_digest": {"enabled": True},
           "periodic_summary": {"enabled": True, "target": "discord:2", "holidays": ["2026-10-02"],
                                "schedule": [{"days": "weekday", "times": ["07:30", "16:00"]},
                                             {"days": "holiday", "times": ["13:30"]}]}}
    # Thursday in Japan, then noon when the next morning falls on the configured holiday.
    morning = datetime.fromisoformat("2026-09-30T21:00:00+00:00").timestamp()
    noon = datetime.fromisoformat("2026-10-01T03:00:00+00:00").timestamp()
    assert settings_cli.morning_delivery(cfg, now=morning) == "まとめ配信に合流（日次サマリーは抑止）"
    assert settings_cli.morning_delivery(cfg, now=noon) == "日次サマリーを単独で送信"


def test_morning_delivery_line_names_the_actual_fallback(conf, capsys):
    cfg = json.loads(conf.read_text())
    cfg["daily_digest"] = {"enabled": True}
    cfg["periodic_summary"] = {"enabled": True, "target": "slack:C22222222"}
    conf.write_text(json.dumps(cfg))
    assert settings_cli.morning_delivery(cfg) == "まとめ配信に合流（日次サマリーは抑止）"
    cfg["periodic_summary"]["morning_brief_suppress_digest"] = False
    assert settings_cli.morning_delivery(cfg) == "まとめ配信と日次サマリー"
    cfg["periodic_summary"]["target"] = cfg["notify_target"]  # destination separation leaves no chat brief
    assert settings_cli.morning_delivery(cfg) == "日次サマリーを単独で送信"
    cfg["daily_digest"]["enabled"] = False
    assert settings_cli.morning_delivery(cfg) == "なし"


def test_list_never_prints_secret_file_contents(conf, capsys):
    data = conf.parent / "data"
    data.mkdir()
    secret = data / "slack-credentials.json"
    secret.write_text('{"bot_token":"xox' + 'b-SYNTHETIC_PRIVATE_MARKER","app_token":"xapp-SYNTHETIC_PRIVATE_MARKER"}')
    secret.chmod(0o600)
    assert settings_cli.main(["list", "--json"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["credentials_present"]["slack"] is True
    assert "SYNTHETIC_PRIVATE_MARKER" not in out


def test_scope_option_preserves_whole_notify_and_applies_card_switch(conf):
    args = _args(notify_card="slack", slack_channel="C22222222", slack_users="U1,U2",
                 slack_projects="101,102")
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(conf.read_text())["notify"]
    assert saved["interactive"] == "slack"
    assert saved["slack"]["channel_id"] == "C22222222"
    assert saved["slack"]["allowed_user_ids"] == ["U1", "U2"]
    assert saved["slack"]["project_ids"] == [101, 102]
    assert saved["slack"]["project_ids_auto"] is False
    assert saved["team_id" if False else "slack"]["team_id"] == "T1"


def test_deep_generic_set_is_rejected_instead_of_writing_dotted_key(conf):
    args = _args(set=['notify.slack.channel_id="C99999999"'])
    assert settings_cli.apply_settings(args) == 2
    saved = json.loads(conf.read_text())["notify"]
    assert saved["slack"]["channel_id"] == "C11111111"
    assert "slack.channel_id" not in saved


def test_top_level_cli_routes_settings_command(monkeypatch):
    import mcs_cli
    calls = []
    monkeypatch.setenv("MCS_LIFECYCLE_PINNED", "1")
    monkeypatch.setattr(settings_cli, "main", lambda argv: calls.append(argv) or 0)
    assert mcs_cli.main(["settings", "list", "--json"]) == 0
    assert calls == [["list", "--json"]]


def test_scope_channel_change_also_increments_route_epoch(conf):
    args = _args(slack_channel="C33333333")
    assert settings_cli.apply_settings(args) == 0
    saved = json.loads(conf.read_text())["notify"]
    assert saved["slack"]["channel_id"] == "C33333333"
    assert saved["route_epoch"] == 5


def test_card_switch_increments_route_epoch(conf):
    args = _args(notify_card="off")
    assert settings_cli.apply_settings(args) == 0
    assert json.loads(conf.read_text())["notify"]["route_epoch"] == 5


def test_same_scope_value_does_not_increment_route_epoch(conf):
    args = _args(slack_channel="C11111111", slack_users="U1")
    assert settings_cli.apply_settings(args) == 0
    assert json.loads(conf.read_text())["notify"]["route_epoch"] == 4


def test_runtime_mode_switch_is_refused_before_config_write(conf):
    args = _args(runtime_mode="standalone")
    assert settings_cli.apply_settings(args) == 2
    assert "runtime_mode" not in json.loads(conf.read_text())


def test_hermes_lineworks_requires_adapter_service(conf, monkeypatch):
    monkeypatch.setattr(settings_cli.Path, "home", lambda: conf.parent)
    args = _args(notify_card="lineworks")
    assert settings_cli.apply_settings(args) == 1
    assert json.loads(conf.read_text())["notify"]["interactive"] == "slack"


def test_hermes_sync_preserves_legacy_user_allowlist_when_absent(monkeypatch):
    import service_management
    calls = []
    monkeypatch.setattr(service_management, "hermes_cli",
                        lambda *args, **kwargs: calls.append(args) or SimpleNamespace(returncode=0))
    cfg = {"runtime_mode": "hermes", "notify": {"interactive": "slack", "slack": {
        "profile": "synthetic", "application_id": "A1", "team_id": "T1", "channel_id": "C1"}}}
    assert settings_cli.sync_hermes_card_scope(cfg) is True
    keys = {call[4] for call in calls}
    assert not any(key.endswith("slack_allowed_user_ids") for key in keys)
    assert not any(key.endswith(("project_ids", "project_ids_auto")) for key in keys)
    assert any(key.endswith("slack_channel_id") for key in keys)


@pytest.mark.parametrize("section", ["notify", "notify.slack"])
@pytest.mark.parametrize("dedicated", [True, False])
def test_manual_projects_replace_hermes_automatic_selection(monkeypatch, section, dedicated):
    import service_management
    import settings_ops
    scope = {"profile": "synthetic", "application_id": "A1", "team_id": "T1", "channel_id": "C1",
             "allowed_user_ids": ["U1"], "project_ids": [101, 102]}
    notify = {"interactive": "slack", "slack": scope}
    cfg = {"notify": {**notify, "route_epoch": 4, "slack": {**scope, "project_ids_auto": True}}}
    value = notify if section == "notify" else scope
    args = _args(set=[section + "=" + json.dumps(value)], slack_projects="102,101" if dedicated else None)
    changes, effects = settings_cli.collect_changes(args, cfg)
    saved = settings_ops.edit_copy(cfg, changes)
    assert saved["notify"]["route_epoch"] == 5 and "route_epoch" in effects
    if dedicated:
        assert saved["notify"]["slack"]["project_ids_auto"] is False
    calls = []
    monkeypatch.setattr(service_management, "hermes_cli",
                        lambda *args, **kwargs: calls.append(args) or SimpleNamespace(returncode=0))
    assert settings_cli.sync_hermes_card_scope(saved, cfg) is True
    written = {call[4].rsplit(".", 1)[-1]: call[5] for call in calls}
    assert json.loads(written["project_ids"]) == [101, 102]
    assert written["project_ids_auto"] == "false"


def test_hermes_sync_disables_project_auto_and_moves_discord_chat(monkeypatch):
    import service_management
    calls = []
    monkeypatch.setattr(service_management, "hermes_cli",
                        lambda *args, **kwargs: calls.append(args) or SimpleNamespace(returncode=0))
    cfg = {"runtime_mode": "hermes", "notify": {"interactive": "discord", "discord": {
        "profile": "synthetic", "application_id": "1", "guild_id": "2", "channel_id": "3",
        "allowed_user_ids": ["4"], "project_ids": [101], "project_ids_auto": False}}}
    assert settings_cli.sync_hermes_card_scope(cfg) is True
    written = {call[4].rsplit(".", 1)[-1]: call[5] for call in calls}
    assert written["project_ids_auto"] == "false"
    assert written["allowed_chat_ids"] == '["3"]'
    assert written["allowed_user_ids"] == '["4"]'


def test_runtime_mode_null_cannot_bypass_switch_guard(conf):
    args = _args(set=["runtime_mode=null"])
    assert settings_cli.apply_settings(args) == 2
    assert "runtime_mode" not in json.loads(conf.read_text())


def test_linux_lineworks_service_file_satisfies_switch_gate(conf, monkeypatch):
    monkeypatch.setattr(settings_cli.Path, "home", lambda: conf.parent)
    unit = conf.parent / ".config/systemd/user/hermes-mcs-lineworks.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Service]\n")
    cfg = json.loads(conf.read_text())
    cfg["notify"]["lineworks"] = {
        "profile": "synthetic", "application_id": "123", "team_id": "456", "channel_id": "room1",
        "allowed_user_ids": ["U1"], "project_ids_auto": True}
    conf.write_text(json.dumps(cfg))
    args = _args(notify_card="lineworks")
    assert settings_cli.apply_settings(args) == 0
    assert json.loads(conf.read_text())["notify"]["interactive"] == "lineworks"


def test_hermes_sync_preserves_legacy_discord_chat_list_without_channel_move(monkeypatch):
    import service_management
    calls = []
    monkeypatch.setattr(service_management, "hermes_cli",
                        lambda *args, **kwargs: calls.append(args) or SimpleNamespace(returncode=0))
    cfg = {"runtime_mode": "hermes", "notify": {"interactive": "discord", "discord": {
        "profile": "synthetic", "application_id": "1", "guild_id": "2", "channel_id": "3",
        "allowed_user_ids": ["4"], "project_ids_auto": True}}}
    assert settings_cli.sync_hermes_card_scope(cfg, cfg) is True
    keys = {call[4].rsplit(".", 1)[-1] for call in calls}
    assert "allowed_chat_ids" not in keys


def test_discord_profile_change_moves_default_chat_allowlist(monkeypatch):
    import service_management
    calls = []
    monkeypatch.setattr(service_management, "hermes_cli",
                        lambda *args, **kwargs: calls.append(args) or SimpleNamespace(returncode=0))
    before = {"runtime_mode": "hermes", "notify": {"interactive": "discord", "discord": {
        "profile": "old", "application_id": "1", "guild_id": "2", "channel_id": "3",
        "allowed_user_ids": ["4"], "project_ids_auto": True}}}
    after = json.loads(json.dumps(before))
    after["notify"]["discord"]["profile"] = "new"
    assert settings_cli.sync_hermes_card_scope(after, before) is True
    written = {call[4].rsplit(".", 1)[-1]: call[5] for call in calls}
    assert written["allowed_chat_ids"] == '["3"]'


def _unavailable(*args, **kwargs):
    raise OSError("synthetic interruption")


@pytest.mark.parametrize("options", [
    {"notify_text": "discord:123456789012345678", "local_screen": "on"},
    {"set": ['notify_target="off"']},
    {"set": ['notify_system_target="off"']},
    {"set": ['notify_target="off"', "notify.route_epoch=99"], "local_screen": "off"},
    {"set": ['notify_system_target="off"', "notify.route_epoch=99"], "local_screen": "off"},
])
def test_same_command_id_finishes_actions_after_config_was_saved(receipt_conf, monkeypatch, capsys, options):
    import mcs_setup
    import remote_access_setup
    import settings_ops
    calls = []
    host = "test.example.ts.net"
    if options.get("local_screen") == "off":
        initial = json.loads(receipt_conf.read_text())
        initial["remote_access"] = {"tailnet_host": host}
        receipt_conf.write_text(json.dumps(initial))

    monkeypatch.setattr(remote_access_setup, "workspace_socket", lambda: str(receipt_conf.parent / "synthetic.socket"))
    monkeypatch.setattr(remote_access_setup, "tailscale_cli", lambda: "synthetic-cli")
    monkeypatch.setattr(remote_access_setup, "this_mac", lambda cli: (host, None))
    monkeypatch.setattr(remote_access_setup, "has_publication", lambda *args: False)
    monkeypatch.setattr(remote_access_setup, "publication_state", lambda *args: "free")
    monkeypatch.setattr(remote_access_setup, "_workspace_listening", lambda *args: True)
    monkeypatch.setattr(remote_access_setup, "_publish", lambda *args: 0)

    def screen(argv):
        calls.append(argv)
        with monkeypatch.context() as setup:
            setup.setattr(mcs_util, "load_config_checked", lambda **kw: settings_cli.config_edit.read_strict())
            return remote_access_setup.command(
                SimpleNamespace(off="--off" in argv, port=None, route_settings=None),
                services=lambda args: settings_cli.sync_services())

    monkeypatch.setattr(mcs_setup, "main", screen)
    monkeypatch.setattr(settings_cli, "sync_services", lambda: calls.append("services") or 0)
    monkeypatch.setattr(settings_cli, "restart_connections", lambda cfg: calls.append(cfg))
    args = _args(command_id="11111111-1111-4111-8111-111111111111", **options)
    assert settings_cli.plan(args) == 0
    plan = json.loads(capsys.readouterr().out)
    if args.local_screen == "off":
        args.expected_config_hash = plan["expected_config_hash"]
    with monkeypatch.context() as interrupted:
        interrupted.setattr(settings_ops, "approved_settings", _unavailable)
        assert settings_cli.apply_settings(args) == 1
    saved = json.loads(receipt_conf.read_text())
    receipt = settings_ops.stored_receipt(args.command_id)
    assert receipt["settings_apply"]["changes"] == plan["changes"]
    assert saved["notify"]["route_epoch"] == 5 and not calls
    if args.local_screen:
        with monkeypatch.context() as interrupted:
            interrupted.setattr(settings_cli, "restart_connections", _unavailable)
            assert settings_cli.apply_settings(args) == 1
        assert not calls and json.loads(receipt_conf.read_text()) == saved
    assert settings_cli.apply_settings(args) == 0
    if args.local_screen:
        on = args.local_screen == "on"
        assert calls == [saved, ["remote"] if on else ["remote", "--off"], "services"]
        expected = {**saved, "remote_access": {"tailnet_host": host} if on else {}}
        calls.clear()
        # setup remote wrote independently. An exact old receipt must not authorize that new state.
        assert settings_cli.apply_settings(args) == 3
        assert not calls and "mcs setup check" in capsys.readouterr().out
    else:
        assert calls == ["services", saved]
        expected = saved
    assert settings_ops.stored_receipt(args.command_id) == receipt
    assert json.loads(receipt_conf.read_text()) == expected


@pytest.mark.parametrize("stage", ["pending", "published", "fresh", "screen_only"])
@pytest.mark.parametrize("changed", [False, True])
def test_later_approval_after_writer_release_blocks_all_effects(receipt_conf, monkeypatch, stage, changed):
    import mcs_requests
    import mcs_setup
    import settings_ops

    args = _args(command_id="11111111-1111-4111-8111-111111111111", local_screen="off",
                 notify_text=None if stage == "screen_only" else "off")
    initial = receipt_conf.read_bytes()
    if stage in ("pending", "published"):
        with monkeypatch.context() as interrupted:
            interrupted.setattr(settings_ops, "_publish" if stage == "pending" else "approved_settings", _unavailable)
            assert settings_cli.apply_settings(args) == 1
        assert (receipt_conf.read_bytes() == initial) is (stage == "pending")
        assert settings_ops.stored_receipt(args.command_id)["outcome"] == "applied"

    def supersede(req):
        receipt = mcs_requests.apply_local_operation(req)
        later = {**req, "command_id": "22222222-2222-4222-8222-222222222222", "local_screen": True,
                 "reason": "later approval", "expected_config_hash": settings_ops.approval_hash(*settings_ops.read_current()),
                 "changes": {"remote_access.tailnet_host": "later.example.ts.net"} if changed else {}}
        del later["cli_args_hash"]
        assert mcs_requests.apply_local_operation(later)["outcome"] == "applied"
        return receipt

    monkeypatch.setattr(settings_cli, "record_settings_approval", supersede)
    monkeypatch.setattr(mcs_setup, "main", lambda argv: pytest.fail("unexpected screen change"))
    monkeypatch.setattr(settings_cli, "sync_hermes_card_scope", lambda *args: pytest.fail("unexpected sync"))
    monkeypatch.setattr(settings_cli, "sync_services", lambda: pytest.fail("unexpected services"))
    monkeypatch.setattr(settings_cli, "restart_connections", lambda cfg: pytest.fail("unexpected restart"))
    assert settings_cli.apply_settings(args) == 3
    saved = json.loads(receipt_conf.read_text())
    assert saved["remote_access"] == ({"tailnet_host": "later.example.ts.net"} if changed else {})
    assert saved["notify"]["route_epoch"] == (4 if stage == "screen_only" else 5)


def test_remote_edit_during_restart_is_not_overwritten_by_screen_switch(receipt_conf, monkeypatch):
    import mcs_setup
    import settings_ops
    args = _args(command_id="11111111-1111-4111-8111-111111111111", local_screen="off", notify_text="off")

    def another_edit(cfg):
        _, errors = settings_cli.config_edit.apply({"remote_access.tailnet_host": "later.example.ts.net"},
                                                   origin="remote_access")
        assert not errors

    monkeypatch.setattr(settings_cli, "restart_connections", another_edit)
    monkeypatch.setattr(mcs_setup, "main", lambda argv: pytest.fail("unexpected screen change"))
    assert settings_cli.apply_settings(args) == 3
    assert settings_ops.stored_receipt(args.command_id)["outcome"] == "applied"
    assert settings_cli.apply_settings(args) == 3
    assert json.loads(receipt_conf.read_text())["remote_access"] == {"tailnet_host": "later.example.ts.net"}


def test_cli_retry_cannot_reuse_an_approval_for_other_options_or_settings(receipt_conf, monkeypatch):
    import mcs_setup
    import settings_ops
    args = _args(command_id="11111111-1111-4111-8111-111111111111", local_screen="off",
                 set=['notify_target="off"', "notify.route_epoch=99"])
    with monkeypatch.context() as interrupted:
        interrupted.setattr(settings_ops, "approved_settings", _unavailable)
        assert settings_cli.apply_settings(args) == 1
    receipt = settings_ops.stored_receipt(args.command_id)
    saved = receipt_conf.read_bytes()
    monkeypatch.setattr(mcs_setup, "main", lambda argv: pytest.fail("unexpected screen change"))
    monkeypatch.setattr(settings_cli, "sync_hermes_card_scope", lambda *args: pytest.fail("unexpected sync"))
    monkeypatch.setattr(settings_cli, "sync_services", lambda: pytest.fail("unexpected services"))
    monkeypatch.setattr(settings_cli, "restart_connections", lambda cfg: pytest.fail("unexpected restart"))
    for other in ({"set": []}, {"set": ['notify_target="off"', "notify.route_epoch=98"]},
                  {"set": ['notify.interactive="slack"']}, {"actor": "another-operator"},
                  {"reason": "another approval"}, {"confirm_human": False},
                  {"expected_config_hash": "0" * 64}, {"local_screen": "on"}):
        assert settings_cli.apply_settings(_args(**{**vars(args), **other})) != 0
    assert receipt_conf.read_bytes() == saved
    changed = {**json.loads(saved), "notify_max_age_h": 24}
    receipt_conf.write_text(json.dumps(changed))
    assert settings_cli.apply_settings(args) != 0
    assert json.loads(receipt_conf.read_text()) == changed
    assert settings_ops.stored_receipt(args.command_id) == receipt


def test_noop_with_unused_command_id_creates_no_approval(receipt_conf):
    import settings_ops
    args = _args(command_id="11111111-1111-4111-8111-111111111111", notify_text="slack:C11111111")
    assert settings_cli.apply_settings(args) != 0
    assert settings_ops.stored_receipt(args.command_id) is None


def test_apply_does_not_rehash_config_after_collecting_changes(conf, monkeypatch):
    import settings_ops
    def forbidden():
        raise AssertionError("settings were hashed after change collection")
    monkeypatch.setattr(settings_ops, "current_config_hash", forbidden)
    args = _args(notify_text="discord:123456789012345678")
    assert settings_cli.apply_settings(args) == 0


def test_plan_hash_is_accepted_by_apply(conf, capsys):
    plan_args = _args(notify_text="discord:123456789012345678")
    assert settings_cli.plan(plan_args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["apply_args"] == ["--expected-config-hash", report["expected_config_hash"]]
    args = _args(notify_text="discord:123456789012345678",
                 expected_config_hash=report["expected_config_hash"])
    assert settings_cli.apply_settings(args) == 0
    out = capsys.readouterr().out
    assert "通知設定を保存しました" in out and "再起動の完了はまだ確認していません" in out
    assert "mcs doctor --probe services" in out and "次の通常通知" in out
    assert "反映しました。" not in out
    assert json.loads(conf.read_text())["notify_target"] == "discord:123456789012345678"


def test_apply_stops_when_plan_hash_is_stale(conf, monkeypatch, capsys):
    called = []
    monkeypatch.setattr(settings_cli, "record_settings_approval", lambda req: called.append(req))
    args = _args(notify_text="discord:123456789012345678", expected_config_hash="0" * 64)
    assert settings_cli.apply_settings(args) == 3
    assert "planを確認した後に設定が変わった" in capsys.readouterr().out
    assert not called
    assert json.loads(conf.read_text())["notify_target"] == "slack:C11111111"


def test_config_conflict_gets_japanese_retry_guidance(conf, monkeypatch, capsys):
    import config_edit
    def conflict(req):
        raise config_edit.ConfigConflict("config_busy")
    monkeypatch.setattr(settings_cli, "record_settings_approval", conflict)
    args = _args(notify_text="discord:123456789012345678")
    assert settings_cli.apply_settings(args) == 3
    out = capsys.readouterr().out
    assert "ほかの設定保存処理と競合" in out and "再試行" in out
    assert "Traceback" not in out


def test_explicit_command_retry_bypasses_stale_plan_precheck(receipt_conf, monkeypatch):
    import settings_ops
    original = settings_ops.approval_hash(*settings_ops.read_current())
    args = _args(notify_text="discord:123456789012345678", expected_config_hash=original,
                 command_id="11111111-1111-4111-8111-111111111111")
    assert settings_cli.apply_settings(args) == 0
    assert settings_ops.approval_hash(*settings_ops.read_current()) != original
    called = []
    approve = settings_cli.record_settings_approval

    def approved(req):
        called.append(req)
        return approve(req)

    monkeypatch.setattr(settings_cli, "record_settings_approval", approved)
    assert settings_cli.apply_settings(args) == 0
    assert called and called[0]["expected_config_hash"] == original


def test_config_changed_conflict_requires_new_command_id(conf, monkeypatch, capsys):
    import config_edit
    def conflict(req):
        raise config_edit.ConfigConflict("config_changed")
    monkeypatch.setattr(settings_cli, "record_settings_approval", conflict)
    args = _args(notify_text="discord:123456789012345678")
    assert settings_cli.apply_settings(args) == 3
    out = capsys.readouterr().out
    assert "新しい command_id" in out
    assert "同じ command_id" not in out


def test_plan_rejects_a_token_nested_in_a_section_value(conf, capsys):
    args = _args(set=['notify.slack={"bot_token":"xox' + 'b-SYNTHETIC-PRIVATE-MARKER"}'])
    assert settings_cli.plan(args) == 2
    out = capsys.readouterr().out
    assert "SYNTHETIC-PRIVATE-MARKER" not in out
    assert json.loads(out)["changed"] is False


def test_plan_does_not_offer_apply_for_a_runtime_mode_switch(conf, capsys):
    assert settings_cli.plan(_args(runtime_mode="standalone")) == 2
    assert "route" not in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("values", [
    {"preview_privacy": "full"},
    {"card_thread": "off"},
    {"semantic_mode": "auto"},
    {"set": ["notify.interactive=\"slack\""]},
    {"notify_card": "off", "set": ['notify.interactive="slack"']},
    {"set": ['notify.interactive="off"', 'notify.interactive="slack"']},
    {"set": ['notify_target="slack:C11111111"', "notify_system_target=null"]},
])
def test_options_equal_to_the_current_value_are_not_changes(conf, monkeypatch, capsys, values):
    called = []
    monkeypatch.setattr(settings_cli, "record_settings_approval", lambda req: called.append(req))
    assert settings_cli.apply_settings(_args(**values)) == 0
    assert "変更はありません" in capsys.readouterr().out
    assert not called


def test_scope_change_keeps_lineworks_user_ids_that_look_like_secret_names(conf):
    cfg = json.loads(conf.read_text())
    cfg["notify"]["lineworks"] = {
        "profile": "synthetic", "application_id": "123", "team_id": "456", "channel_id": "room1",
        "allowed_user_ids": ["secretary@example.jp"], "project_ids_auto": True,
        "user_names": {"secretary@example.jp": "合成 秘書"}}
    conf.write_text(json.dumps(cfg))
    assert settings_cli.apply_settings(_args(slack_channel="C22222222")) == 0
    saved = json.loads(conf.read_text())["notify"]
    assert saved["slack"]["channel_id"] == "C22222222"
    assert saved["lineworks"]["user_names"] == {"secretary@example.jp": "合成 秘書"}


@pytest.mark.parametrize("setting, item", [
    ('notify.lineworks={"user_names":{"u1":{"client_secret":"SYNTHETIC-PRIVATE-MARKER"}}}',
     "notify.lineworks.user_names.u1.client_secret"),
    ('notify={"lineworks.user_names":{"client_secret":"SYNTHETIC-PRIVATE-MARKER"}}',
     "notify.lineworks.user_names.client_secret"),
    ('notify.lineworks={"user_names":[{"bot_token":"SYNTHETIC-PRIVATE-MARKER"}]}',
     "notify.lineworks.user_names.bot_token"),
    ('health.heartbeat_url="https://monitor.example/SYNTHETIC-PRIVATE-MARKER"',
     "health.heartbeat_url"),
    ('health={"heartbeat_url":"https://monitor.example/SYNTHETIC-PRIVATE-MARKER"}',
     "health.heartbeat_url"),
])
def test_forbidden_setting_message_names_the_item_without_its_value(conf, capsys, setting, item):
    before = conf.read_text()
    assert settings_cli.apply_settings(_args(set=[setting])) != 0
    out = capsys.readouterr()
    assert item in out.out + out.err
    assert conf.read_text() == before
    assert "SYNTHETIC-PRIVATE-MARKER" not in out.out + out.err


def test_card_thread_on_is_saved_when_the_key_is_absent(conf, capsys):
    # The notification runtime treats a missing notify.card_thread as off.
    assert "card_thread" not in json.loads(conf.read_text())["notify"]
    assert settings_cli.apply_settings(_args(card_thread="on")) == 0
    assert json.loads(conf.read_text())["notify"]["card_thread"] is True
    assert settings_cli.state(json.loads(conf.read_text()))["notification"]["card_thread"] is True


def test_state_reports_an_absent_card_thread_as_off(conf):
    assert settings_cli.state(json.loads(conf.read_text()))["notification"]["card_thread"] is False


def test_doctor_accepts_standalone_tokens_from_private_env(conf, capsys):
    cfg = json.loads(conf.read_text())
    cfg["runtime_mode"] = "standalone"
    conf.write_text(json.dumps(cfg))
    env = conf.parent / ".env"
    env.write_text("SLACK_BOT_TOKEN=xox" "b-synthetic\nSLACK_APP_TOKEN=xapp-synthetic\n")
    env.chmod(0o600)
    settings_cli.doctor(SimpleNamespace())
    report = json.loads(capsys.readouterr().out)
    assert report["state"]["credentials_present"]["slack"] is True
    assert not any(problem.startswith("slack:") for problem in report["problems"])


def _cloud(cfg, root, keys=()):
    import provider_registry
    env = root / ".env"
    env.write_text("".join(f"{provider_registry.PROVIDER_MODULES[name].KEY_ENV}=synthetic-key\n" for name in keys))
    env.chmod(0o600)
    return settings_cli.state(cfg, root=root)["cloud"]


def test_omitted_cloud_mode_shows_the_value_the_runtime_resolves(conf):
    cfg = json.loads(conf.read_text())
    with_key = _cloud(cfg, conf.parent, ("anthropic",))
    assert with_key["mode"] == {"value": "on", "source": "default"}
    assert with_key["project_ids"] == {"value": "all", "source": "default"}
    assert with_key["provider"] == {"value": "anthropic", "source": "default"}
    assert _cloud(cfg, conf.parent)["mode"] == {"value": "off", "source": "default"}


def test_explicit_all_patient_scope_matches_the_omitted_on(conf):
    import cloud_policy
    implicit = json.loads(conf.read_text())
    explicit = {**implicit, "cloud_llm": {"mode": "on", "project_ids": None}}
    shown = _cloud(explicit, conf.parent, ("anthropic",))
    assert shown["mode"] == {"value": "on", "source": "config"}
    assert shown["project_ids"] == {"value": "all", "source": "config"}
    decided = [cloud_policy.resolve_selection(c, str(conf.parent), available_providers=("anthropic",))
               for c in (implicit, explicit)]
    assert decided[0] == decided[1]
    assert cloud_policy.scope_generation(decided[0][0]) == cloud_policy.scope_generation(decided[1][0])


def test_cloud_fields_report_config_or_default_without_patient_ids(conf):
    cfg = {**json.loads(conf.read_text()),
           "cloud_llm": {"mode": "on", "project_ids": [101, 102], "max_concurrency": 2,
                         "daily_cost_limit_usd": 10}}
    shown = _cloud(cfg, conf.parent, ("anthropic",))
    assert shown["project_ids"] == {"value": 2, "source": "config"}
    assert shown["max_concurrency"] == {"value": 2, "source": "config"}
    assert shown["daily_cost_limit_usd"] == {"value": 10, "source": "config"}
    assert shown["monthly_cost_limit_usd"]["source"] == "default"
    assert "101" not in json.dumps(shown)


def test_semantic_mode_is_never_reported_as_auto(conf):
    semantic = settings_cli.state(json.loads(conf.read_text()), root=conf.parent)["semantic"]
    assert semantic["mode"] == {"value": "assist", "source": "default"}


def test_local_ai_shows_effective_values_and_their_source(conf, monkeypatch):
    monkeypatch.delenv("MCS_LLM_ADMISSION", raising=False)
    monkeypatch.setenv("MCS_DISK_GUARD_MB", "256")
    cfg = {**json.loads(conf.read_text()),
           "local_llm": {"url": "http://127.0.0.1:9090/v1/chat/completions", "admission": True}}
    ai = settings_cli.state(cfg, root=conf.parent)["local_ai"]
    assert ai["address"] == {"value": "127.0.0.1:9090", "source": "config"}
    assert ai["model"]["source"] == "default" and ai["model"]["value"]
    assert ai["admission"] == {"value": True, "source": "config"}
    assert ai["disk_guard_mb"] == {"value": 256.0, "source": "env"}


def test_list_guides_an_omitted_cloud_mode_and_reports_runtime_stop(conf, capsys):
    assert settings_cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "cloud_llm.mode が設定に書かれていない" in out
    assert "実行時の停止: 台帳を読み取れないため確認できません" in out
    assert "auto" not in out
    assert settings_cli.main(["list", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["cloud_runtime"] == {"stop": "unknown"}
    assert report["cloud"]["mode"]["source"] == "default"


@pytest.mark.parametrize("block, review, reason", [
    ({}, True, "provider_not_approved"),
    ({"daily_cost_limit_usd": None, "monthly_cost_limit_usd": None}, False, "cost_limit_required"),
])
def test_list_without_a_key_names_what_would_still_keep_it_off(conf, capsys, block, review, reason):
    import external_transfer
    conf.write_text(json.dumps({**json.loads(conf.read_text()), "cloud_llm": block}))
    if review:
        external_transfer.require(str(conf.parent))
    cloud, out = _listed(capsys)
    assert cloud["mode"] == {"value": "off", "source": "default"}
    assert cloud["decision"] == {"mode": "off", "stops": ["key:env_file_missing", reason]}
    assert "キーを使えるようにすると" not in out


# The cloud lines of `list` against the runtime's own decision: each case builds a synthetic
# installation and asks extract_llm_provider / cloud_policy what a unit in scope would do.
_PID = 101


def _key(root, provider="anthropic"):
    import provider_registry
    env = root / ".env"
    lines = env.read_text().splitlines() if env.exists() else []
    key = provider_registry.PROVIDER_MODULES[provider].KEY_ENV
    lines.extend([f"{key}=synthetic-key", f"{mcs_util.provider_switches()[key]}=on"])
    env.write_text("\n".join(lines) + "\n")
    env.chmod(0o600)


def _with_cloud(conf, block):
    cfg = {**json.loads(conf.read_text()), "cloud_llm": block}
    conf.write_text(json.dumps(cfg))
    return cfg


def _listed(capsys):
    assert settings_cli.main(["list", "--json"]) == 0
    cloud = json.loads(capsys.readouterr().out)["cloud"]
    assert settings_cli.main(["list"]) == 0
    return cloud, capsys.readouterr().out


@pytest.fixture
def decide(conf, monkeypatch):
    """(mode, off code) of a unit of patient `_PID` on the patient-context route."""
    import cloud_inference
    import extract_llm_provider
    monkeypatch.setattr(extract_llm_provider, "HOME", str(conf.parent))
    monkeypatch.setattr(cloud_inference, "HOME", str(conf.parent))
    return lambda cfg: extract_llm_provider.cloud_route_mode(None, cfg, "patient_context", _PID)


@pytest.mark.parametrize("block, keyed, review", [
    ({"mode": "on", "project_ids": [_PID]}, False, None),
    ({"mode": "on", "project_ids": [_PID]}, True, None),
    ({"mode": "off"}, True, None),
    ({}, False, None),
    ({}, True, None),
    ({}, True, "pending"),
    ({}, True, "unreadable"),
    ({"mode": "on", "project_ids": [_PID]}, True, "pending"),
])
def test_list_shows_the_mode_and_stop_the_runtime_decides(conf, capsys, decide, block, keyed, review):
    import external_transfer
    cfg = _with_cloud(conf, block)
    if keyed:
        _key(conf.parent)
    if review:
        external_transfer.require(str(conf.parent))
    if review == "unreadable":
        (conf.parent / external_transfer.FILE_NAME).write_text("{broken")
    mode, off = decide(cfg)
    cloud, _ = _listed(capsys)
    assert cloud["decision"]["mode"] == mode
    shown = [stop.removeprefix("key:") for stop in cloud["decision"]["stops"]]
    assert (off in shown) if off else shown == []


def test_list_reports_global_shadow_while_patient_context_stays_off(conf, capsys, decide):
    cfg = _with_cloud(conf, {"mode": "shadow", "project_ids": [_PID]})
    cloud, _ = _listed(capsys)
    assert cloud["decision"] == {"mode": "off", "stops": ["key:env_file_missing"]}
    assert decide(cfg) == ("off", "provider_disabled")

    _key(conf.parent)
    cloud, _ = _listed(capsys)
    assert cloud["decision"] == {"mode": "shadow", "stops": []}
    assert decide(cfg) == ("off", "provider_disabled")


def test_explicit_on_without_a_key_is_off_with_the_key_problem(conf, capsys, decide):
    cfg = _with_cloud(conf, {"mode": "on", "project_ids": [_PID]})
    assert decide(cfg) == ("off", "env_file_missing")
    cloud, out = _listed(capsys)
    assert cloud["mode"] == {"value": "on", "source": "config"}
    assert cloud["decision"] == {"mode": "off", "stops": ["key:env_file_missing"]}
    assert "env_file_missing" in out


def test_a_removed_cost_cap_is_named_while_the_review_is_pending(conf, capsys, decide):
    import cloud_policy
    import external_transfer
    cfg = _with_cloud(conf, {"daily_cost_limit_usd": None, "monthly_cost_limit_usd": None})
    _key(conf.parent)
    external_transfer.require(str(conf.parent))
    cloud, _ = _listed(capsys)
    assert cloud["decision"]["stops"] == ["provider_not_approved", "cost_limit_required"]
    external_transfer.acknowledge(by="synthetic", reason="synthetic review", services=["anthropic"],
                                  confirm_human=True, root=str(conf.parent))
    # with the review recorded, the runtime stops on exactly the cap the list already named
    assert cloud_policy.resolve_selection(cfg, str(conf.parent))[1] == [cloud_policy.COST_LIMIT_REQUIRED]
    assert decide(cfg)[0] == "off"
    cloud, _ = _listed(capsys)
    assert cloud["decision"]["stops"] == ["cost_limit_required"]


def test_a_review_without_the_provider_is_named_even_without_a_key(conf, capsys, decide):
    import external_transfer
    import provider_registry
    cfg = _with_cloud(conf, {})
    external_transfer.require(str(conf.parent))
    external_transfer.acknowledge(by="synthetic", reason="synthetic review", services=["openai"],
                                  confirm_human=True, root=str(conf.parent))
    cloud, out = _listed(capsys)
    assert cloud["decision"]["stops"] == ["key:env_file_missing", "provider_not_approved"]
    label = provider_registry.display_name(cloud["provider"]["value"])
    assert external_transfer.hold_message(label, external_transfer.status(str(conf.parent))) in out
    assert "キーを使えるようにすると" not in out
    _key(conf.parent, cloud["provider"]["value"])
    # registering the key the list named leaves exactly the review stop it also named
    assert decide(cfg) == ("off", "provider_not_approved")


def test_an_unreadable_review_record_uses_the_review_wording(conf, capsys):
    import external_transfer
    _with_cloud(conf, {})
    _key(conf.parent)
    external_transfer.require(str(conf.parent))
    (conf.parent / external_transfer.FILE_NAME).unlink()
    cloud, out = _listed(capsys)
    assert cloud["decision"]["stops"] == ["transfer_review_unreadable"]
    assert external_transfer.hold_message("Anthropic", external_transfer.UNREADABLE) in out


def test_a_past_until_is_named_as_the_runtime_window_stop(conf, capsys, decide):
    import cloud_policy
    cfg = _with_cloud(conf, {"mode": "on", "project_ids": [_PID], "until": "2020-01-01T00:00:00+09:00"})
    _key(conf.parent)
    assert decide(cfg) == ("on", None)
    settings = cloud_policy.resolve_selection(cfg, str(conf.parent))[0]
    cloud, out = _listed(capsys)
    assert cloud["decision"] == {"mode": "on", "stops": [cloud_policy.setting_block_reason(settings)]}
    assert "expired" in out


def test_the_key_hint_appears_only_when_the_key_is_the_sole_stop(conf, capsys, decide):
    cfg = _with_cloud(conf, {})
    cloud, out = _listed(capsys)
    assert cloud["decision"]["stops"] == ["key:env_file_missing"]
    assert "キーを使えるようにすると on になります" in out
    assert "--set 'cloud_llm.mode=\"off\"'" in out
    _key(conf.parent)
    assert decide(cfg) == ("on", None)
    cloud, out = _listed(capsys)
    assert cloud["decision"] == {"mode": "on", "stops": []}
    assert "キーを使えるようにすると" not in out


def test_list_shows_every_cloud_setting_without_patient_ids(conf, capsys):
    import cloud_policy
    cfg = _with_cloud(conf, {
        "mode": "on", "project_ids": [_PID, 102], "exclude_project_ids": [903],
        "daily_request_budget": 50, "usd_jpy": 150, "window_start": "2026-12-01T00:00:00+09:00",
        "window_budget_usd": 20, "provider_budgets": {"anthropic": {"daily_cost_limit_usd": 5,
                                                                    "monthly_cost_limit_usd": 50}}})
    _key(conf.parent)
    settings, errors, _ = cloud_policy.resolve_selection(cfg, str(conf.parent))
    assert errors == []
    cloud, out = _listed(capsys)
    counted = {"project_ids": 2, "exclude_project_ids": 1}
    for key, value in settings.items():
        assert cloud[key] == {"value": counted.get(key, value),
                              "source": "config" if key in cfg["cloud_llm"] else "default"}
    assert "903" not in json.dumps(cloud) and "903" not in out
    assert all(f"  {settings_cli._CLOUD_LABELS.get(key, key)}: " in out for key in settings)


def test_a_model_of_a_provider_without_a_key_leaves_the_keyed_one_on_its_default(conf, capsys, decide):
    import cloud_policy
    import openai_client
    cfg = _with_cloud(conf, {"model": sorted(openai_client.CONFIG_MODELS)[0]})
    _key(conf.parent)
    assert decide(cfg) == ("on", None)
    cloud, out = _listed(capsys)
    assert cloud["decision"] == {"mode": "on", "stops": []}
    assert cloud["model"] == {"value": cloud_policy.PROVIDERS["anthropic"], "source": "default"}
    assert "cloud_llm_model_invalid" not in out


def test_a_model_of_another_provider_than_the_named_one_is_shown_off(conf, capsys, decide):
    import openai_client
    cfg = _with_cloud(conf, {"provider": "anthropic", "model": sorted(openai_client.CONFIG_MODELS)[0]})
    _key(conf.parent)
    assert decide(cfg)[0] == "off"
    cloud, out = _listed(capsys)
    assert cloud["decision"] == {"mode": "off", "stops": ["config_invalid"]}
    assert "実際の動作: off" in out and "cloud_llm_model_invalid" in out


def test_list_shows_no_operational_target_for_a_slack_summary_without_one(conf, capsys):
    cfg = {**json.loads(conf.read_text()), "notify_target": "discord:123456789012345678",
           "periodic_summary": {"enabled": True, "target": "slack:C12345678"}}
    cfg.pop("notify_system_target", None)
    conf.write_text(json.dumps(cfg))
    assert settings_cli.main(["list"]) == 0
    assert "運用通知の送信先: なし" in capsys.readouterr().out


def test_list_prints_the_jev_config_errors(conf, capsys):
    import semantic_policy
    cfg = {**json.loads(conf.read_text()), "semantic": {"mode": 5}}
    conf.write_text(json.dumps(cfg))
    errors = semantic_policy.runtime_config(cfg, root=str(conf.parent))[1]
    assert errors
    assert settings_cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert all(error in out for error in errors)
