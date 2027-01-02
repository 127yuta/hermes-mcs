"""System settings: schema-declared keys, atomic multi-key writes, versions, rights and audit — synthetic only."""
import json
from collections import Counter
from contextlib import closing, contextmanager

import pytest

import homecare_catalog
import homecare_api
import homecare_modules
import homecare_records
import homecare_series
import homecare_settings
import homecare_store
import pharmacy_module
import pharmacy_requirements
import pharmacy_settings

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def staff(db):
    admin = homecare_records.create(db, "staff", {"name": "管理者", "admin": True}, actor=None, registry=REGISTRY)["staff_id"]
    plain = homecare_records.create(db, "staff", {"name": "一般"}, actor=admin, registry=REGISTRY)["staff_id"]
    return admin, plain


def _update(db, actor, changes, *, reason="運用の決定", admin=True, resident=True):
    with homecare_store.transaction(db):
        return homecare_settings.update_tx(db, REGISTRY, actor, changes, reason=reason, admin=admin, resident=resident)


@pytest.mark.parametrize("field,error", [("admin", "admin_required"), ("active", "actor_required")])
def test_settings_check_the_current_actor_inside_the_write(db, staff, tmp_path, monkeypatch, field, error):
    admin, other = staff
    db.execute("UPDATE staff SET admin=1 WHERE staff_id=?", (other,))
    body = {"actor": admin, "reason": "synthetic", "changes": [
        {"key": "core.schedule.show_staff_names", "value": False, "expected_version": 0}]}

    @contextmanager
    def change_before_write(conn):
        with closing(homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules, migrate=False)) as writer:
            writer.execute(f"UPDATE staff SET {field}=0 WHERE staff_id=?", (admin,))
        with homecare_store.transaction(conn):
            yield conn

    monkeypatch.setattr(homecare_api, "transaction", change_before_write)
    with pytest.raises(ValueError, match=error):
        homecare_api.write(db, "settings.update", body, registry=REGISTRY, allowed=None)
    assert not db.execute("SELECT 1 FROM homecare_settings").fetchone()
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind='settings.update'").fetchone()
    assert not db.in_transaction


def test_defaults_merge_and_versions(db, staff):
    admin, _ = staff
    snap = homecare_settings.read(db, REGISTRY)
    assert snap["settings"]["core.tasks.default_due_days"]["value"] == 7
    assert snap["settings"]["core.tasks.default_due_days"]["version"] == 0
    out = _update(db, admin, [{"key": "core.tasks.default_due_days", "value": 14, "expected_version": 0}])
    assert out["updated"] == [{"key": "core.tasks.default_due_days", "version": 1}]
    snap = homecare_settings.read(db, REGISTRY)
    assert snap["settings"]["core.tasks.default_due_days"]["value"] == 14
    assert homecare_settings.value(db, REGISTRY, "core.tasks.default_due_days") == 14


def test_first_week_deadline_is_distinct_from_unsaved_schema_value(db, staff):
    admin, _ = staff
    key = "core.tasks.default_due_days"
    for version, days in enumerate((7, 4)):
        _update(db, admin, [{"key": key, "value": days, "expected_version": version}])
        entry = homecare_settings.read(db, REGISTRY)["settings"][key]
        assert (entry["version"], entry["value"]) == (version + 1, days)
    latest, first = homecare_settings.history(db, REGISTRY)["items"]
    assert (first["before_version"], first["before"], first["after"]) == (0, 7, 7)
    assert (latest["before_version"], latest["before"], latest["after"]) == (1, 7, 4)


def test_multi_key_update_is_atomic(db, staff):
    admin, _ = staff
    with pytest.raises(ValueError, match="version_conflict"):
        _update(db, admin, [
            {"key": "core.tasks.default_due_days", "value": 14, "expected_version": 0},
            {"key": "core.schedule.generation_horizon_days", "value": 60, "expected_version": 9}])
    assert homecare_settings.value(db, REGISTRY, "core.tasks.default_due_days") == 7  # nothing written


@pytest.mark.parametrize("version", [False, True, 0.0, 1.0])
def test_module_settings_require_integer_versions_even_for_the_default(db, staff, version):
    admin, _ = staff
    key = "pharmacy.report.footer_note"
    if version:
        _update(db, admin, [{"key": key, "value": "初版", "expected_version": 0}])
    before = homecare_settings.read(db, REGISTRY)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _update(db, admin, [{"key": "core.tasks.default_due_days", "value": 14, "expected_version": 0},
                            {"key": key, "value": "新版", "expected_version": version}])
    assert homecare_settings.read(db, REGISTRY) == before
    assert len(homecare_settings.history(db, REGISTRY)["items"]) == int(version)


@pytest.mark.parametrize("key", [[], {}, None])
def test_non_text_setting_keys_are_bad_requests(db, staff, key):
    admin, _ = staff
    with pytest.raises(ValueError, match="bad_request"):
        _update(db, admin, [{"key": key, "value": "合成", "expected_version": 0}])
    assert not homecare_settings.history(db, REGISTRY)["items"]


def test_unknown_and_disabled_module_keys_are_refused_and_values_kept(db, staff):
    admin, _ = staff
    with pytest.raises(ValueError, match="unknown_setting"):
        _update(db, admin, [{"key": "core.nothing.real", "value": 1, "expected_version": 0}])
    core_only = homecare_modules.Registry([], bundled=homecare_catalog.AVAILABLE.values())  # pharmacy disabled
    with pytest.raises(ValueError, match="module_disabled"):
        with homecare_store.transaction(db):
            homecare_settings.update_tx(db, core_only, admin,
                                        [{"key": "pharmacy.report.footer_note", "value": "x", "expected_version": 0}],
                                        reason="r", admin=True, resident=True)
    # a stored pharmacy value survives the module being disabled
    _update(db, admin, [{"key": "pharmacy.report.footer_note", "value": "固定文言", "expected_version": 0}])
    row = db.execute("SELECT value_json FROM homecare_settings WHERE key='pharmacy.report.footer_note'").fetchone()
    assert json.loads(row["value_json"]) == "固定文言"
    assert homecare_settings.read(db, core_only)["settings"] == {} or \
        "pharmacy.report.footer_note" not in homecare_settings.read(db, core_only)["settings"]
    # the disabled module's past change keeps its label in the history (#1017)
    item = homecare_settings.history(db, core_only)["items"][0]
    assert (item["key"], item["label"]) == ("pharmacy.report.footer_note", "報告書に出す事業所の固定文言")
    # a module reads its own key without a registry, enabled or not
    assert homecare_settings.stored_value(db, pharmacy_settings.SETTINGS, "pharmacy.report.footer_note") == "固定文言"
    assert homecare_settings.stored_value(db, pharmacy_settings.SETTINGS, "pharmacy.filing.destination") == ""
    assert homecare_settings.stored_value(db, pharmacy_settings.SETTINGS, "core.office.name") is None


def test_settings_api_includes_topics_in_declaration_order(db, staff):
    admin, _ = staff
    key = "pharmacy.report.footer_note"
    _update(db, admin, [{"key": key, "value": "合成の固定文言", "expected_version": 0}])
    entries = homecare_api.read(db, "settings", {}, registry=REGISTRY)["settings"]
    assert list(entries) == [key for module in REGISTRY.modules for key in module.settings]
    assert (entries[key]["topic"], entries[key]["value"], entries[key]["version"]) == ("報告書", "合成の固定文言", 1)
    expected = {
        "core": {"事業所情報": 10, "操作権限とファイル管理": 3, "タスクと患者の管理": 2, "訪問予定": 7,
                 "訪問前の連絡": 3, "記録と帳票": 2, "録音と文字起こし": 6},
        "pharmacy": {"報告書": 2, "記録・報告の支援": 9, "訪問の間隔と計画": 3, "処方・調剤・配達": 4,
                     "処方のお知らせ": 4, "訪問薬剤管理の届出": 4, "協力薬局と連絡先": 6},
    }
    for name, counts in expected.items():
        filtered = homecare_api.read(db, "settings", {"module": name}, registry=REGISTRY)["settings"]
        assert filtered == {key: entry for key, entry in entries.items() if entry["module"] == name}
        assert Counter(entry["topic"] for entry in filtered.values()) == counts


def test_settings_topics_are_optional_and_supplied_by_the_module(db):
    base = {"label": "合成の選択", "type": "bool", "default": False}
    module = homecare_modules.Module("care", "合成職種", settings={
        "care.first": base, "care.second": {**base, "topic": "独自の業務"},
    })
    registry = homecare_modules.Registry([module])
    entries = homecare_api.read(db, "settings", {"module": "care"}, registry=registry)["settings"]
    assert "topic" not in entries["care.first"]
    assert entries["care.second"] == {**entries["care.first"], "topic": "独自の業務"}


def test_the_pharmacy_keys_are_the_pharmacy_modules_declaration_and_keep_their_names():
    declared = homecare_settings.schema_for(REGISTRY)
    pharmacy_keys = {key for key, meta in declared.items() if meta["module"] == "pharmacy"}
    assert pharmacy_keys == set(pharmacy_module.MODULE.settings) == {
        "pharmacy.inference.visit_conversation", "pharmacy.brief_digest.enabled",
        "pharmacy.hearing_organize.enabled", "pharmacy.hearing.transcript_reuse_enabled",
        "pharmacy.transcript_candidates.enabled", "pharmacy.visit_memo.enabled",
        "pharmacy.report_shorten.enabled",
        "pharmacy.visit_memo.cloud", "pharmacy.report_shorten.cloud",
        "pharmacy.spacing.six_days_for_all", "pharmacy.audit.allow_same_person_exception",
        "pharmacy.plan.require_before_first_visit",
        "pharmacy.plan.block_review_overdue", "pharmacy.report.document_form", "pharmacy.report.footer_note", "pharmacy.filing.filed",
        "pharmacy.filing.filed_on", "pharmacy.filing.destination", "pharmacy.filing.reviewed_on",
        "pharmacy.cooperation.default_backup_pharmacy_name",
        "pharmacy.cooperation.default_backup_pharmacy_address",
        "pharmacy.cooperation.default_backup_pharmacy_phone",
        "pharmacy.contact_doc.office_phone", "pharmacy.contact_doc.emergency_notes",
        "pharmacy.contact_doc.template_version",
        "pharmacy.delivery.default_confirmation_required",
        "pharmacy.read.enabled", "pharmacy.read.institution_code",
        "pharmacy.notices.rx_overdue", "pharmacy.notices.rx_grace_days",
        "pharmacy.notices.runout_before_visit", "pharmacy.notices.rx_without_visit"}
    assert {key for key, meta in declared.items() if meta["module"] == "core"} == set(homecare_modules.CORE.settings)


@pytest.mark.parametrize("key", [
    "pharmacy.brief_digest.enabled",
    "pharmacy.hearing_organize.enabled",
    "pharmacy.hearing.transcript_reuse_enabled",
    "pharmacy.transcript_candidates.enabled",
])
def test_optional_organizing_is_off_until_a_resident_admin_explicitly_enables_it(db, staff, key):
    admin, plain = staff
    assert homecare_settings.value(db, REGISTRY, key) is False
    changes = [{"key": key, "value": True, "expected_version": 0}]
    with pytest.raises(ValueError, match="admin_required"):
        _update(db, plain, changes, admin=False)
    with pytest.raises(ValueError, match="resident_required"):
        _update(db, admin, changes, resident=False)
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind='settings.update'").fetchone()
    _update(db, admin, changes)
    assert homecare_settings.value(db, REGISTRY, key) is True
    before, after = db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='settings.update'").fetchone()
    assert json.loads(before) == {"key": key, "value": False}
    assert json.loads(after) == {"key": key, "value": True, "reason": "運用の決定"}


def test_document_form_is_opt_in_and_only_the_admin_can_switch_it(db, staff):
    admin, plain = staff
    key = "pharmacy.report.document_form"
    settings = homecare_settings.read(db, REGISTRY)["settings"]
    assert settings[key]["value"] is False
    for name in (key, "core.office.name", "core.office.address", "core.office.phone", "core.office.fax"):
        assert settings[name]["implemented"] and settings[name]["admin_only"]
    change = [{"key": key, "value": True, "expected_version": 0}]
    with pytest.raises(ValueError, match="admin_required"):
        _update(db, plain, change, admin=False)
    _update(db, admin, change)
    assert homecare_settings.value(db, REGISTRY, key) is True


def test_type_range_and_enum_validation(db, staff):
    admin, _ = staff
    for change in ({"key": "core.tasks.default_due_days", "value": "14", "expected_version": 0},
                   {"key": "core.tasks.default_due_days", "value": 0, "expected_version": 0},
                   {"key": "core.security.normal_mode_write_level", "value": "everything", "expected_version": 0},
                   {"key": "pharmacy.delivery.default_confirmation_required", "value": 1, "expected_version": 0}):
        with pytest.raises(ValueError, match="invalid_fields"):
            _update(db, admin, [change])


def test_a_missing_value_key_never_clears_a_setting(db, staff):
    admin, _ = staff
    key = "core.office.lat"
    _update(db, admin, [{"key": key, "value": 35.6812, "expected_version": 0}])
    # Only key and version: a malformed change must be refused, not read as a clearing null.
    with pytest.raises(ValueError, match="invalid_fields"):
        _update(db, admin, [{"key": key, "expected_version": 1}])
    assert homecare_settings.value(db, REGISTRY, key) == 35.6812
    # An explicit null is the deliberate clear and stays available.
    _update(db, admin, [{"key": key, "value": None, "expected_version": 1}])
    assert homecare_settings.value(db, REGISTRY, key) is None


def test_huge_integers_are_invalid_fields_not_a_crash(db, staff):
    admin, _ = staff
    key = "core.office.lat"
    with pytest.raises(ValueError, match="invalid_fields"):
        _update(db, admin, [{"key": key, "value": 10 ** 400, "expected_version": 0}])
    assert homecare_settings.value(db, REGISTRY, key) is None
    # Within range integers still store.
    _update(db, admin, [{"key": key, "value": 35, "expected_version": 0}])
    assert homecare_settings.value(db, REGISTRY, key) == 35


@pytest.mark.parametrize("key", ["core.schedule.show_staff_names", "pharmacy.spacing.six_days_for_all",
                                 "pharmacy.filing.filed"])
def test_wrong_type_does_not_turn_on_a_setting(db, staff, key):
    admin, _ = staff
    _update(db, admin, [{"key": key, "value": False, "expected_version": 0}])
    db.execute("UPDATE homecare_settings SET value_json=? WHERE key=?", (json.dumps("false"), key))
    entry = homecare_settings.read(db, REGISTRY)["settings"][key]
    assert entry["value"] is None and entry["version"] == 1
    assert homecare_settings.value(db, REGISTRY, key) is None
    if key == "pharmacy.filing.filed":
        assert pharmacy_requirements.filing_state(db, REGISTRY)["filed"] is False
    _update(db, admin, [{"key": key, "value": True, "expected_version": 1}])
    assert homecare_settings.value(db, REGISTRY, key) is True
    assert json.loads(db.execute("SELECT before_json FROM audit_events WHERE kind='settings.update' "
                                 "ORDER BY event_id DESC LIMIT 1").fetchone()[0])["value"] == "false"


def test_unreadable_setting_is_distinct_from_missing_and_can_be_repaired(db, staff):
    admin, _ = staff
    key = "core.security.upload_free_floor_mb"
    _update(db, admin, [{"key": key, "value": 80, "expected_version": 0}])
    db.execute("UPDATE homecare_settings SET value_json='not-json' WHERE key=?", (key,))
    snapshot = homecare_settings.read(db, REGISTRY)["settings"]
    assert snapshot[key]["invalid"] is True and snapshot[key]["value"] is None
    assert snapshot["core.security.output_retention_days"]["value"] == 30
    _update(db, admin, [{"key": key, "value": 100, "expected_version": 1}])
    assert homecare_settings.value(db, REGISTRY, key) == 100
    changed = homecare_settings.history(db, REGISTRY)["items"][0]
    assert changed["before_invalid"] is True and changed["after"] == 100


@pytest.mark.parametrize("invalid", [True, 6, 181, "7"])
def test_invalid_stored_horizon_cannot_generate_a_series(db, staff, monkeypatch, invalid):
    admin, _ = staff
    key = "core.schedule.generation_horizon_days"
    monkeypatch.setattr(homecare_series.visits, "site_today", lambda: "2026-12-20")
    _update(db, admin, [{"key": key, "value": 7, "expected_version": 0}])
    patient = homecare_records.create(db, "patient", {"name": "合成", "phone": "0"}, actor=admin, registry=REGISTRY)
    params = {"rule": "weekly", "weekday": 6, "start_date": "2026-12-20", "end_date": ""}
    assert len(homecare_series.preview(db, REGISTRY, patient["patient_id"], params)["days"]) == 2
    db.execute("UPDATE homecare_settings SET value_json=? WHERE key=?", (json.dumps(invalid), key))
    with pytest.raises(ValueError, match="invalid_fields"):
        homecare_series.preview(db, REGISTRY, patient["patient_id"], params)


def test_office_coordinates_survive_a_hand_edited_out_of_range_store(db, staff):
    admin, _ = staff
    _update(db, admin, [{"key": "core.office.lat", "value": 35.6812, "expected_version": 0},
                        {"key": "core.office.lon", "value": 139.7671, "expected_version": 0}])
    assert homecare_settings.office_coordinates(db, REGISTRY) == (35.6812, 139.7671)
    # A ledger edited outside the validated path can hold anything: the read degrades to None.
    db.execute("UPDATE homecare_settings SET value_json=? WHERE key='core.office.lat'", (str(10 ** 400),))
    assert homecare_settings.office_coordinates(db, REGISTRY) is None


def test_security_sensitive_settings_need_admin_and_resident(db, staff):
    admin, plain = staff
    key = "core.security.normal_mode_write_level"
    with pytest.raises(ValueError, match="admin_required"):
        _update(db, plain, [{"key": key, "value": "read_only", "expected_version": 0}], admin=False)
    with pytest.raises(ValueError, match="resident_required"):
        _update(db, admin, [{"key": key, "value": "read_only", "expected_version": 0}], resident=False)
    out = _update(db, admin, [{"key": key, "value": "read_only", "expected_version": 0}])
    assert out["updated"][0]["version"] == 1


def test_reason_is_required_and_audit_keeps_before_after(db, staff):
    admin, _ = staff
    with pytest.raises(ValueError, match="reason_required"):
        _update(db, admin, [{"key": "core.tasks.default_due_days", "value": 3, "expected_version": 0}], reason=" ")
    _update(db, admin, [{"key": "core.tasks.default_due_days", "value": 3, "expected_version": 0}], reason="試験の理由")
    row = db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='settings.update'").fetchone()
    before, after = json.loads(row["before_json"]), json.loads(row["after_json"])
    assert before["value"] == 7 and after["value"] == 3 and after["reason"] == "試験の理由"


def test_settings_history_read_requires_an_administrator(db, staff):
    admin, plain = staff
    with pytest.raises(ValueError, match="^bad_request$"):
        homecare_api.read(db, "settings-history", {"actor": str(admin), "offset": str(2**63)}, registry=REGISTRY)
    _update(db, admin, [{"key": "core.tasks.default_due_days", "value": 3, "expected_version": 0}], reason="試験の理由")
    with pytest.raises(ValueError, match="admin_required"):
        homecare_api.read(db, "settings-history", {"actor": str(plain), "limit": "50"}, registry=REGISTRY)
    with pytest.raises(ValueError, match="actor_required"):
        homecare_api.read(db, "settings-history", {"limit": "50"}, registry=REGISTRY)
    result = homecare_api.read(db, "settings-history", {"actor": str(admin), "limit": "50"}, registry=REGISTRY)
    assert result["items"] and result["items"][0]["key"] == "core.tasks.default_due_days"
    assert result["items"][0]["before"] == 7 and result["items"][0]["after"] == 3
