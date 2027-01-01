"""Synthetic second-occupation patient-state declarations share extraction without changing pharmacy."""
import json

import notify_patient_summary
import patient_context
import rollup_builder
from extract_testkit import _hash, _ledger, _message
from inference_version import CURRENT_VERSION, VERSION_KEY
from patient_state_configuration import configuration_signature, modules_from_config, pharmacy_module
from patient_state_contract import PatientStateItem, PatientStateModule
from extraction_context import format_state


def nursing_module(*items, owner="nursing", label="看護の報告"):
    return PatientStateModule(owner, label, items or (
        PatientStateItem("observed_on", "観測日"),
        PatientStateItem("residual_quantity", "残薬"),
    ))


def sample():
    quote = "本人の観測日は2026年10月1日で、合成薬Aは残薬3錠。"
    parent = {"category": "medication_management", "text": quote, "evidence": quote,
              "subject": "patient", "details": [
                  {"key": "drug_name", "value": "合成薬A", "evidence": quote},
                  {"key": "observed_on", "value": "2026年10月1日", "evidence": quote},
                  {"key": "residual_quantity", "value": "3錠", "evidence": quote}]}
    return quote, {"patient_context": [parent]}


def save(led, quote, document, mid=1, pid=1):
    led.ensure_patient(pid)
    led.save_messages([_message(mid=mid, project_id=pid, body=quote, posted_at="2026-10-02T09:00:00+09:00")])
    return led.artifact_add("extract_llm", json.dumps(document), project_id=pid, message_id=mid,
                            meta={"hash": _hash(led, mid), VERSION_KEY: CURRENT_VERSION})


def without_generated(value):
    if isinstance(value, dict):
        return {key: without_generated(item) for key, item in value.items() if key != "generated_at"}
    if isinstance(value, list):
        return [without_generated(item) for item in value]
    return value


def test_pharmacy_declaration_owns_the_nine_legacy_items():
    module = pharmacy_module()
    assert module.owner == "pharmacy" and len(module.items) == 9
    assert module.keys == patient_context.PHARMACY_STATE_KEYS
    assert module.limit == rollup_builder.PHARMACY_STATE_LIMIT
    assert configuration_signature((module,)) is None
    import pharmacy_module as pharmacy_declaration
    assert pharmacy_declaration.MODULE.patient_state is module


def test_second_occupation_adopts_same_named_item_with_owner_bound_identity():
    quote, document = sample()
    row = {"project_id": 1, "message_id": 2, "body_text": quote, "content_hash": "a" * 64,
           "body_state": "full", "posted_at_ts": 1790816400.0}
    modules = (pharmacy_module(), nursing_module())
    rows = patient_context.patient_state_items(document, row, modules=modules)
    assert [(item["owner"], item["key"]) for item in rows] == [
        ("pharmacy", "residual_quantity"), ("nursing", "observed_on"), ("nursing", "residual_quantity")]
    pharmacy = rows[0]
    legacy = patient_context.pharmacy_state_items(document, row)[0]
    assert pharmacy["fingerprint"] == legacy["fingerprint"]
    nursing = next(item for item in rows if item["owner"] == "nursing" and item["key"] == "residual_quantity")
    assert nursing["fingerprint"] != pharmacy["fingerprint"]
    assert len({item["fingerprint"] for item in rows}) == 3


def test_rollup_adds_second_occupation_without_changing_pharmacy_only_output(tmp_path):
    quote, document = sample()
    led = _ledger(tmp_path)
    try:
        save(led, quote, document)
        baseline = rollup_builder.build_rollup(led.db, 1)
        explicit_pharmacy = rollup_builder.build_rollup(
            led.db, 1, patient_state_modules=(pharmacy_module(),))
        assert "patient_states" not in explicit_pharmacy
        assert without_generated(explicit_pharmacy) == without_generated(baseline)

        combined = rollup_builder.build_rollup(
            led.db, 1, patient_state_modules=(pharmacy_module(), nursing_module()))
        assert without_generated(combined["pharmacy_state"]) == without_generated(baseline["pharmacy_state"])
        assert "owner" not in combined["pharmacy_state"]["items"][0]
        nursing = combined["patient_states"]["nursing"]
        assert nursing["total"] == 2
        assert [(item["owner"], item["key"]) for item in nursing["items"]] == [
            ("nursing", "observed_on"), ("nursing", "residual_quantity")]
    finally:
        led.close()


def test_notification_uses_module_labels_and_pharmacy_section_stays_unchanged(tmp_path):
    quote, document = sample()
    led = _ledger(tmp_path)
    try:
        save(led, quote, document)
        modules = (pharmacy_module(), nursing_module())
        roll = rollup_builder.build_rollup(led.db, 1, patient_state_modules=modules)
        pharmacy_lines = notify_patient_summary._pharmacy_state_lines(led.db, 1, roll)
        lines = notify_patient_summary._patient_state_lines(
            led.db, 1, roll, patient_state_modules=modules)
        assert lines[:len(pharmacy_lines)] == pharmacy_lines
        text = "\n".join(lines[len(pharmacy_lines):])
        assert "■ 看護の報告" in text
        assert "観測日（10-02・本人・投稿#1）" in text
        assert quote in text
    finally:
        led.close()


def test_extraction_references_carry_owner_only_outside_legacy_pharmacy():
    quote, document = sample()
    row = {"project_id": 1, "message_id": 2, "body_text": quote, "content_hash": "a" * 64,
           "body_state": "full", "posted_at_ts": 1790816400.0}
    rows = patient_context.patient_state_items(document, row, modules=(pharmacy_module(), nursing_module()))
    for item in rows:
        item["reference_eligible"] = True
    text, refs = format_state(rows)
    assert text.count("[S") == 3
    pharmacy_ref = next(ref for ref in refs.values()
                        if ref["key"] == "residual_quantity" and "owner" not in ref)
    nursing_ref = next(ref for ref in refs.values() if ref.get("owner") == "nursing"
                       and ref["key"] == "residual_quantity")
    assert pharmacy_ref["fingerprint"] != nursing_ref["fingerprint"]
    assert patient_context.reference_item({"token": "S9", **nursing_ref}) is not None


def test_rollup_generation_keeps_legacy_identity_and_separates_changed_declarations():
    import rollup_coverage
    cfg = {"local_llm": {"model": "synthetic-rollup-model"}}
    legacy = rollup_coverage.config_generation(cfg)
    assert rollup_coverage.config_generation(cfg, patient_state_modules=(pharmacy_module(),)) == legacy
    assert rollup_coverage.config_generation(
        cfg, patient_state_modules=(pharmacy_module(), nursing_module())) != legacy


def test_unknown_detail_keys_and_malformed_frozen_declarations_fail_closed():
    import pytest
    from patient_state_contract import frozen_modules
    bad = PatientStateModule("nursing", "看護の報告", (PatientStateItem("wound_state", "創の状態"),))
    quote, document = sample()
    row = {"project_id": 1, "message_id": 2, "body_text": quote, "content_hash": "a" * 64,
           "body_state": "full", "posted_at_ts": 1790816400.0}
    with pytest.raises(ValueError, match="patient_state_item_unknown"):
        patient_context.patient_state_items(document, row, modules=(bad,))
    with pytest.raises(ValueError, match="patient_state_modules_invalid"):
        frozen_modules([{"owner": "nursing", "label": "看護の報告",
                         "items": [{"key": "observed_on"}, {"key": "observed_on", "label": "観測日"}]}])
    with pytest.raises(ValueError, match="patient_state_modules_invalid"):
        frozen_modules([{"owner": "nursing", "label": "看護の報告", "unexpected": True,
                         "items": [{"key": "observed_on", "label": "観測日"}]}])
    with pytest.raises(ValueError, match="patient_state_modules_invalid"):
        frozen_modules([{"owner": "nursing", "label": "看護の報告",
                         "items": [{"key": "observed_on", "label": "観測日", "unexpected": True}]}])


def test_per_item_limit_and_patient_scope_stay_separate(tmp_path):
    quote, document = sample()
    limited = PatientStateModule("nursing", "看護の報告", (
        PatientStateItem("observed_on", "観測日"),
        PatientStateItem("residual_quantity", "残薬", limit=1),
    ))
    led = _ledger(tmp_path)
    try:
        save(led, quote, document, mid=1, pid=1)
        save(led, quote, document, mid=2, pid=1)
        save(led, quote, document, mid=3, pid=2)
        modules = (pharmacy_module(), limited)
        one = rollup_builder.build_rollup(led.db, 1, patient_state_modules=modules)
        two = rollup_builder.build_rollup(led.db, 2, patient_state_modules=modules)
        nursing = one["patient_states"]["nursing"]
        assert nursing["total"] == 4
        assert [item["key"] for item in nursing["items"]].count("residual_quantity") == 1
        assert [item["key"] for item in nursing["items"]].count("observed_on") == 2
        assert nursing["truncated"] is True
        other = two["patient_states"]["nursing"]
        assert other["total"] == 2
        assert all(item["project_id"] == 2 for item in other["items"])
        assert all(item["project_id"] == 1 for item in nursing["items"])
    finally:
        led.close()


def test_legacy_pharmacy_read_stays_on_the_frozen_nine_items(monkeypatch):
    quote, document = sample()
    row = {"project_id": 1, "message_id": 2, "body_text": quote, "content_hash": "a" * 64,
           "body_state": "full", "posted_at_ts": 1790816400.0}
    before = patient_context.pharmacy_state_items(document, row)
    import pharmacy_patient_state
    original = pharmacy_patient_state.PATIENT_STATE
    monkeypatch.setattr(pharmacy_patient_state, "PATIENT_STATE", PatientStateModule(
        "pharmacy", "薬局の報告", original.items[:1], limit=original.limit))
    assert patient_context.pharmacy_state_items(document, row) == before


def test_pharmacy_item_identity_does_not_depend_on_display_or_limit_declaration():
    quote, document = sample()
    row = {"project_id": 1, "message_id": 2, "body_text": quote, "content_hash": "a" * 64,
           "body_state": "full", "posted_at_ts": 1790816400.0}
    custom = PatientStateModule("pharmacy", "薬局の報告", pharmacy_module().items, limit=50)
    current = next(item for item in patient_context.patient_state_items(document, row, modules=(custom,))
                   if item["key"] == "residual_quantity")
    assert current["fingerprint"] == patient_context.pharmacy_state_items(document, row)[0]["fingerprint"]
    assert configuration_signature((custom,)) is not None
    label_only = PatientStateModule("pharmacy", "薬局の報告", pharmacy_module().items, limit=100)
    assert configuration_signature((label_only,)) is None


def test_patient_state_resolution_does_not_import_occupation_features():
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    code = """
import sys
sys.path.insert(0, 'mcs')
import _mcs_path
import patient_state_configuration
patient_state_configuration.modules_from_config({})
heavy = [name for name in ('pharmacy_module', 'homecare_modules', 'homecare_store', 'mcs_config', 'local_chat')
         if name in sys.modules]
print('heavy=' + ','.join(heavy))
"""
    result = subprocess.run([sys.executable, "-c", code], cwd=root, check=True,
                            capture_output=True, text=True)
    assert result.stdout.strip() == "heavy="


def test_a_bundled_declaration_cannot_adopt_rows_for_another_owner(monkeypatch):
    import sys
    import types
    import pytest
    import patient_state_configuration

    fake = types.ModuleType("synthetic_patient_state")
    fake.PATIENT_STATE = nursing_module(owner="care", label="介護の報告")
    monkeypatch.setitem(sys.modules, "synthetic_patient_state", fake)
    monkeypatch.setitem(patient_state_configuration._DECLARATIONS, "nursing",
                        ("synthetic_patient_state", "PATIENT_STATE"))
    with pytest.raises(ValueError, match="patient_state_module_owner_mismatch"):
        modules_from_config({"homecare": {"modules": ["nursing"]}})


def test_a_module_without_patient_state_declarations_can_be_inert(monkeypatch):
    import patient_state_configuration

    monkeypatch.setitem(patient_state_configuration._DECLARATIONS, "nursing", None)
    assert modules_from_config({"homecare": {"modules": ["nursing"]}}) == ()
    assert configuration_signature(()) is not None


def test_configuration_resolution_is_explicit_and_fails_closed():
    import pytest
    assert modules_from_config({}) == (pharmacy_module(),)
    assert modules_from_config(None) == (pharmacy_module(),)
    for cfg in ("pharmacy", [], {"homecare": None}, {"homecare": {"modules": []}},
                {"homecare": {"modules": ["pharmacy", "pharmacy"]}},
                {"homecare": {"modules": ["pharmacy"], "other": True}}):
        with pytest.raises(ValueError, match="homecare_modules_invalid"):
            modules_from_config(cfg)
    with pytest.raises(ValueError, match="unknown_module"):
        modules_from_config({"homecare": {"modules": ["pharmacy", "nursing"]}})


def test_second_occupation_can_stand_alone_without_a_pharmacy_item(tmp_path):
    quote, document = sample()
    led = _ledger(tmp_path)
    try:
        save(led, quote, document)
        only = rollup_builder.build_rollup(led.db, 1, patient_state_modules=(nursing_module(),))
        assert only["pharmacy_state"] == {"items": [], "total": 0, "truncated": False, "source": "chat"}
        nursing = only["patient_states"]["nursing"]
        assert nursing["total"] == 2
        assert all(item["owner"] == "nursing" for item in nursing["items"])
        rows = patient_context.patient_state_items(document, {"project_id": 1, "message_id": 1,
            "body_text": quote, "content_hash": "a" * 64, "body_state": "full", "posted_at_ts": 1790816400.0},
            modules=(nursing_module(),))
        for item in rows:
            item["reference_eligible"] = True
        text, refs = format_state(rows)
        assert len(refs) == 2 and all(ref.get("owner") == "nursing" for ref in refs.values())
        assert '職種="nursing"' in text
    finally:
        led.close()


def test_changed_source_removes_a_second_occupation_report_from_notification(tmp_path):
    quote, document = sample()
    led = _ledger(tmp_path)
    try:
        save(led, quote, document)
        modules = (pharmacy_module(), nursing_module())
        roll = rollup_builder.build_rollup(led.db, 1, patient_state_modules=modules)
        from extract_testkit import _message
        led.save_messages([_message(mid=1, project_id=1, body="本人の観測日は未確認。", posted_at="2026-10-02T09:00:00+09:00")])
        lines = notify_patient_summary._patient_state_lines(led.db, 1, roll, patient_state_modules=modules)
        text = "\n".join(lines)
        assert "原文照合済み報告なし" in text
        assert "観測日（10-02" not in text and "3錠" not in text
    finally:
        led.close()
