"""Synthetic administrator setting forms and their receipt-ready changes."""
import copy
import json

import pytest

import install_settings
import notify_batch
import settings_ops
import setup_sections
import summary_schedule


def _fields(cfg):
    return {f["key"]: f for section in install_settings.sections(cfg) for f in section["fields"]}


def test_install_settings_follow_setup_order_and_do_not_pin_defaults():
    rows = install_settings.sections({})
    wizard = list(setup_sections.SECTIONS)[:11]
    ids = [row["id"] for row in rows]
    assert ids == [*wizard[:9], "urgent", wizard[9], "monitoring", wizard[10]]
    for row in rows:
        assert row["title"] and row["impact"]
        if row["id"] in wizard and row["id"] not in ("signals", "semantic"):
            assert row["title"] == setup_sections.SECTIONS[row["id"]][0]
        shown = {}
        for field in row["fields"]:
            assert field["label"] and field["help"] and not field["specified"]
            if field["type"] == "choice":
                assert field["value"] in {choice["value"] for choice in field["choices"]}
                assert all(choice["label"] for choice in field["choices"])
            shown[field["key"]] = field["value"]
        assert install_settings.changes_for({}, row["id"], shown) == {}
    fields = _fields({})
    assert fields["care_team_metadata"]["value"] is True
    assert fields["notify.card_thread"]["value"] is False
    assert fields["signals.digest"]["value"] is True
    assert fields["signals.digest_interval_h"]["value"] == 24
    assert fields["semantic.daily_request_budget"]["value"] == 10000
    assert fields["notify_max_age_h"]["value"] is None and fields["notify_max_age_h"]["nullable"]


def test_install_settings_preserve_effective_values_and_legacy_update_mode():
    cfg = {"periodic_summary": {"morning_brief": False}, "semantic": {"mode": "shadow"},
           "update": {"mode": "auto"}, "signals": {"digest_interval_h": 0.5}}
    fields = _fields(cfg)
    assert fields["periodic_summary.morning_brief_suppress_digest"]["value"] is False
    assert fields["semantic.daily_request_budget"]["value"] == 0
    assert fields["update.mode"]["specified"] and fields["update.mode"]["value"] == "notify"
    assert install_settings.changes_for(cfg, "maintenance", {"update.mode": "notify"}) == {}
    assert fields["signals.digest_interval_h"]["value"] == 0.5
    assert install_settings.changes_for(cfg, "signals", {"signals.digest_interval_h": 0.5}) == {}


@pytest.mark.parametrize("section,key,low,high,sample", [
    ("notifications", "notify_max_age_h", 0, 10**9, 0.5),
    ("signals", "signals.digest_interval_h", 0, 10**9, 1.5),
    ("ocr", "attachment_ocr.timeout_seconds", 1, 600, 42.5),
    ("semantic", "cloud_llm.usd_jpy", 0, 10**9, 135.25),
    ("semantic", "semantic.delayed_notice_seconds", 60, 86400, 90),
])
def test_install_numbers_round_trip_with_only_explicitly_optional_resets(section, key, low, high, sample):
    initial = _fields({})[key]
    assert (initial["min"], initial["max"]) == (low, high)
    assert bool(initial.get("minExclusive")) == (low == 0)
    for bad in [True, "1", -1, high + 1, float("nan"), float("inf"), low if not low else low - 0.5]:
        with pytest.raises(ValueError):
            install_settings.changes_for({}, section, {key: bad})
        assert key not in _fields(settings_ops.edit_copy({}, {key: bad}))
    saved = settings_ops.edit_copy({}, install_settings.changes_for({}, section, {key: sample}))
    assert _fields(saved)[key]["value"] == sample
    assert install_settings.changes_for(saved, section, {key: sample}) == {}
    if key in ("notify_max_age_h", "cloud_llm.usd_jpy"):
        patch = install_settings.changes_for(saved, section, {key: None})
        assert patch == {key: None}
        assert _fields(settings_ops.edit_copy(saved, patch))[key] == initial
    else:
        with pytest.raises(ValueError):
            install_settings.changes_for(saved, section, {key: None})


@pytest.mark.parametrize("modes,active", [
    ({}, False), ({"mode": "enforce"}, False), ({"summary_mode": "enforce"}, False),
    ({"mode": "enforce", "summary_mode": "enforce"}, True),
])
def test_delay_notice_explains_which_modes_use_the_interval(modes, active):
    field = _fields({"semantic": modes})["semantic.delayed_notice_seconds"]
    assert field["value"] == 900 and ("保存するだけ" in field["help"]) is not active
    assert "ともに必須" in field["help"]


def test_stamp_switch_changes_no_identities_and_requires_a_matching_account_and_operator():
    import stamp_write
    key = "stamps.enabled"
    cfg = {"mcs_account_user_id": 123, "stamps": {"operators": ["homecare:77"], "enabled": False}}
    assert _fields(cfg)[key]["value"] is False
    assert "homecare:77" not in json.dumps(_fields(cfg))
    assert install_settings.changes_for(cfg, "stamps", {key: True}) == {key: True}
    after = settings_ops.edit_copy(cfg, {key: True})
    assert stamp_write.enabled_local(after, "homecare:77") and not stamp_write.enabled_local(after, "homecare:78")
    assert settings_ops.edit_copy(after, install_settings.changes_for(after, "stamps", {key: False})) == cfg
    for trial in ({"stamps": cfg["stamps"]}, {**cfg, "stamps": {}},
                  {**cfg, "stamps": {**cfg["stamps"], "account_user_id": 555}},
                  {**cfg, "stamps": {"operators": ["discord:555"]}}):
        assert key not in _fields(trial)
        with pytest.raises(ValueError):
            install_settings.changes_for(trial, "stamps", {key: True})


@pytest.mark.parametrize("section,changes", [
    ("team", {"self_posts": True}), ("collection", {"trickle_pages": True}),
    ("collection", {"trickle_pages": 41}), ("collection", {"trickle_pages": 0}),
    ("collection", {"self_posts": 0}), ("collection", {"self_posts": None}),
    ("periodic", {"daily_digest.hour_jst": 24}), ("periodic", {"daily_digest.hour_jst": 8.0}),
    ("periodic", {"periodic_summary.target": "slack:new"}),
    ("maintenance", {"update.mode": "auto"}), ("maintenance", {"update.developers": []}),
    ("notifications", {"notify": {}}), ("notifications", {"notify.slack.allowed_user_ids": []}),
    ("notifications", {"notify.interactive": "slack"}), ("notifications", {"notify.route_epoch": 1}),
    ("stamps", {"stamps.enabled": True}), ("stamps", {"stamps.operators": []}),
    ("local", {"local_llm.url": "synthetic"}), ("local", {"local_llm.model": "synthetic"}),
    ("ocr", {"attachment_ocr.executable": "/synthetic"}), ("ocr", {"attachment_ocr.enabled": True}),
    ("extract", {"extract.patient_context": {"enabled": True}}),
    ("semantic", {"semantic.project_ids": None}), ("semantic", {"semantic.mode": "enforce"}),
    ("maintenance", {"install_args": []}), ("collection", {"mcs_login_id": "synthetic"}),
    ("collection", {"runtime_mode": "hermes"}), ("collection", {"api_key": "synthetic"}),
    ("unknown", {}), ("team", []),
])
def test_install_settings_reject_unreviewable_changes(section, changes):
    with pytest.raises(ValueError) as error:
        install_settings.changes_for({}, section, changes)
    assert "synthetic" not in str(error.value)


def test_install_settings_no_private_values_in_fields_or_sibling_changes():
    secret = "synthetic-private-value"
    cfg = {"notify": {"slack": {"profile": secret}, "preview_privacy": secret},
           "signals": {"request_targets": [secret]}, "runtime_mode": secret,
           "extract": {"patient_context": {"password": secret}},
           "local_llm": {"url": secret}, "semantic": {"project_ids": [987654321]},
           "attachment_ocr": {"executable": "/" + secret}}
    encoded = json.dumps(install_settings.sections(cfg))
    assert secret not in encoded and "987654321" not in encoded
    with pytest.raises(ValueError):
        install_settings.changes_for(cfg, "extract", {"extract.patient_context.enabled": False})
    assert install_settings.changes_for(cfg, "ocr", {"attachment_ocr.enabled": True}) == {
        "attachment_ocr.enabled": True}


@pytest.mark.parametrize("block", ["patient_context", "patient_context_nightly"])
def test_install_settings_context_keeps_siblings_and_receipt_shape(block):
    cfg = {"extract": {block: {"publication": False}, "prefilter": True}}
    original = copy.deepcopy(cfg)
    assert _fields(cfg)["extract.patient_context.publication"]["value"] is False
    changes = install_settings.changes_for(cfg, "extract", {"extract.patient_context.enabled": False})
    assert changes == {f"extract.{block}": {"enabled": False, "publication": False}}
    assert settings_ops.validate_changes(changes) is None
    assert settings_ops.edit_copy(cfg, changes)["extract"]["prefilter"] is True
    both = install_settings.changes_for(cfg, "extract", {
        "extract.patient_context.enabled": False, "extract.patient_context.publication": True})
    assert both == {f"extract.{block}": {"enabled": False, "publication": True}}
    assert cfg == original


def test_install_settings_daily_changes_do_not_redirect_delivery():
    cfg = {"daily_digest": {"enabled": True, "hour_jst": 7}, "notify_target": "local"}
    changes = install_settings.changes_for(cfg, "periodic", {
        "daily_digest.enabled": False, "daily_digest.hour_jst": 7})
    assert changes == {"daily_digest.enabled": False}
    after = settings_ops.edit_copy(cfg, changes)
    assert after["notify_target"] == "local"
    assert install_settings.changes_for(after, "periodic", {"daily_digest.enabled": True}) == {
        "daily_digest.enabled": True}


@pytest.mark.parametrize("additional,expected", [
    ({}, False), ({"periodic_summary.morning_brief_suppress_digest": False}, False),
    ({"periodic_summary.morning_brief_suppress_digest": True}, True),
])
def test_enabling_morning_brief_keeps_the_displayed_digest_choice(additional, expected):
    brief = "periodic_summary.morning_brief"
    suppress = "periodic_summary.morning_brief_suppress_digest"
    cfg = {"periodic_summary": {"enabled": True, "morning_brief": False},
           "daily_digest": {"enabled": True}, "notify_target": "discord:1234"}
    assert _fields(cfg)[suppress]["value"] is False
    changes = install_settings.changes_for(cfg, "periodic", {**additional, brief: True})
    assert changes == {brief: True, suppress: expected}
    after = settings_ops.edit_copy(cfg, changes)
    assert summary_schedule.settings(after)["morning_brief_suppress_digest"] is expected
    assert after["daily_digest"] == cfg["daily_digest"]
    assert install_settings.changes_for(after, "periodic", {brief: True}) == {}


def test_explicit_suppression_choice_is_not_rewritten_when_enabling_brief():
    cfg = {"periodic_summary": {"morning_brief": False, "morning_brief_suppress_digest": False}}
    changes = {"periodic_summary.morning_brief": True}
    assert install_settings.changes_for(cfg, "periodic", changes) == changes


@pytest.mark.parametrize("cfg", [
    {}, {"notify_target": "off", "notify": {"interactive": "off"}},
    {"notify_target": "off", "notify": {"interactive": "discord", "discord": {"channel_id": "1234"}}},
    {"notify_target": "off", "notify_system_target": "discord:1234",
     "periodic_summary": {"enabled": True, "target": "discord:5678"}},
    {"runtime_mode": "standalone", "notify_target": "local"}, {"notify_target": "slack:new"},
])
def test_digest_requires_a_patient_destination_only_when_turning_it_on(cfg):
    key = "daily_digest.enabled"
    assert "送り先" in _fields(cfg)[key]["help"]
    with pytest.raises(ValueError, match="settings_notification_not_configured"):
        install_settings.changes_for(cfg, "periodic", {key: True})
    active = {**cfg, "daily_digest": {"enabled": True}}
    assert install_settings.changes_for(active, "periodic", {key: True}) == {}
    assert install_settings.changes_for(active, "periodic", {key: False}) == {key: False}


@pytest.mark.parametrize("cfg", [
    {"notify_target": "discord:1234", "notify": {"interactive": "off"}},
    {"notify_target": "off", "notify": {"interactive": "discord", "discord": {
        "profile": "synthetic", "application_id": "1", "guild_id": "2", "channel_id": "3"}}},
])
def test_digest_accepts_either_text_or_a_complete_card_destination(cfg):
    enable = {"daily_digest.enabled": True}
    assert install_settings.changes_for(cfg, "periodic", enable) == enable


def test_install_settings_budget_cannot_enable_or_expand_external_requests():
    key = "semantic.daily_request_budget"
    cfg = {"semantic": {"daily_request_budget": 12}}
    assert _fields(cfg)[key]["max"] == 12
    assert install_settings.changes_for(cfg, "semantic", {key: 0}) == {key: 0}
    for current, limit in [(cfg, 13), ({"semantic": {"mode": "off"}}, 1), ({}, -1)]:
        with pytest.raises(ValueError):
            install_settings.changes_for(current, "semantic", {key: limit})


def test_patient_batches_keep_routes_and_use_live_defaults():
    cfg = {"notify": {"interactive": "discord", "batch": {"grouping": "patient", "night_start_hour": 23},
                      "route_epoch": 4, "discord": {"channel_id": "synthetic-private"}}}
    before = copy.deepcopy(cfg)
    fields = _fields(cfg)
    assert fields["notify.batch.window_minutes"]["value"] == notify_batch.DEFAULT_WINDOW_MINUTES
    assert fields["notify.batch.night_end_hour"]["value"] == 7
    assert not fields["notify.batch.enabled"]["specified"]
    changes = install_settings.changes_for(cfg, "notifications", {
        "notify.batch.enabled": True, "notify.batch.window_minutes": 15, "notify.batch.night_end_hour": 0})
    assert changes == {"notify.batch": {"enabled": True, "window_minutes": 15,
                                        "night_start_hour": 23, "night_end_hour": 0, "grouping": "patient"}}
    assert cfg == before
    assert "synthetic-private" not in json.dumps(fields)
    after = settings_ops.edit_copy(cfg, changes)
    assert notify_batch.settings(after) == {
        "window_s": 900, "night_start_hour": 23, "night_end_hour": 0, "grouping": "patient"}
    assert after["notify"]["route_epoch"] == 4 and after["notify"]["discord"] == cfg["notify"]["discord"]
    assert install_settings.changes_for(after, "notifications", {"notify.batch.enabled": True}) == {}
    off = install_settings.changes_for(after, "notifications", {"notify.batch.enabled": False})
    assert notify_batch.settings(settings_ops.edit_copy(after, off)) is None


@pytest.mark.parametrize("key,value", [
    ("grouping", "facility"), ("window_minutes", 14), ("window_minutes", 721),
    ("night_start_hour", 24), ("night_end_hour", False), ("enabled", 1),
])
def test_patient_batch_rejects_new_audience_or_invalid_timing(key, value):
    with pytest.raises(ValueError):
        install_settings.changes_for({"notify": {"interactive": "slack"}}, "notifications",
                                     {"notify.batch." + key: value})


@pytest.mark.parametrize("notify", [
    {"interactive": "off"}, {"interactive": "slack", "batch": {"grouping": "unit"}},
    {"interactive": "slack", "batch": {"hidden": "synthetic-private"}},
])
def test_batch_never_makes_unreviewed_groups_or_credentials_part_of_a_receipt(notify):
    cfg = {"notify": notify}
    assert "notify.batch.enabled" not in _fields(cfg)
    with pytest.raises(ValueError):
        install_settings.changes_for(cfg, "notifications", {"notify.batch.enabled": True})


def test_local_annotation_requires_both_local_judge_and_no_cloud_reextraction():
    cfg = {"semantic": {"judge": "local"}, "cloud_llm": {"mode": "off"}}
    key = "semantic.extract_qc"
    assert _fields(cfg)[key]["value"] == "off"
    assert install_settings.changes_for(cfg, "semantic", {key: "annotate"}) == {key: "annotate"}
    for trial in ({}, {"semantic": {"judge": "local"}}, {"cloud_llm": {"mode": "off"}},
                  {**cfg, "cloud_llm": {"mode": "on"}},
                  {**cfg, "semantic": {"judge": "local", "fact_source": "canonical"}}):
        assert key not in _fields(trial)
        with pytest.raises(ValueError):
            install_settings.changes_for(trial, "semantic", {key: "annotate"})


def test_summary_without_a_destination_explains_recording_and_preserves_the_setting():
    key = "periodic_summary.enabled"
    cfg = {"runtime_mode": "standalone", "notify_target": "off"}
    assert "記録のみ" in _fields(cfg)[key]["help"]
    change = install_settings.changes_for(cfg, "periodic", {key: True})
    assert change == {key: True}
    active = settings_ops.edit_copy(cfg, change)
    section = next(row for row in install_settings.sections(active) if row["id"] == "periodic")
    fields = {field["key"]: field for field in section["fields"]}
    assert "記録のみ" in section["impact"]
    assert fields[key]["value"] is True
    assert "現在は記録のみ" in fields[key]["help"] and "専用の送り先" in fields[key]["help"]
    assert "記録のみ" in fields["periodic_summary.morning_brief_suppress_digest"]["help"]
    assert "配信します" not in fields["periodic_summary.morning_brief"]["help"]
    assert install_settings.changes_for(active, "periodic", {key: True}) == {}
    assert install_settings.changes_for(active, "periodic", {key: False}) == {key: False}
    assert active == {**cfg, "periodic_summary": {"enabled": True}}


@pytest.mark.parametrize("enabled", [False, True])
def test_summary_help_recognizes_an_existing_dedicated_destination_without_naming_it(enabled):
    cfg = {"periodic_summary": {"enabled": enabled, "target": "discord:34567890"}}
    before = copy.deepcopy(cfg)
    field = _fields(cfg)["periodic_summary.enabled"]
    assert field["value"] is enabled
    assert "記録のみ" not in field["help"] and "専用の送り先" in field["help"]
    assert "34567890" not in json.dumps(field)
    assert cfg == before


def test_summary_reactivation_checks_dormant_connection_without_creating_destinations():
    enable = {"periodic_summary.enabled": True}
    assert install_settings.changes_for({}, "periodic", enable) == enable
    for target in ("slack:new", "slack:C00000000"):
        cfg = {"runtime_mode": "standalone", "periodic_summary": {"enabled": False, "target": target}}
        with pytest.raises(ValueError, match="settings_notification_not_configured"):
            install_settings.changes_for(cfg, "periodic", enable)


def test_evaluated_semantic_candidate_keeps_the_approved_extraction_settings():
    cfg = {"semantic": {"judge": "local", "fact_source_approval": "synthetic-private"},
           "cloud_llm": {"mode": "off"}}
    for section, key, value in (("semantic", "semantic.extract_qc", "annotate"),
                                ("extract", "extract.patient_state_context", True)):
        assert key not in _fields(cfg)
        with pytest.raises(ValueError):
            install_settings.changes_for(cfg, section, {key: value})
    assert "extract.patient_context.enabled" in _fields(cfg)
