"""同一患者・同日・同じ処方元の新規登録を1回の確認に結び付ける。"""
from copy import deepcopy
import json

import pytest

import homecare_conditions
from homecare_records import InvalidFields
from homecare_store import transaction
import pharmacy_copy
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources
from rx_separate_testkit import create_separate, separate_decision
from rx_testkit import line
from test_pharmacy_read_register import count, desk as desk, key, write


@pytest.fixture
def counter(desk, monkeypatch):
    monkeypatch.setattr(pharmacy_copy, "generic_resolver", lambda: None)
    data = {"patient_id": desk["patient"], "issued_on": "2026-12-14", "institution": "合成医院",
            "department": "内科", "lines": [line("合成薬A錠５ｍｇ", days=7)]}
    original = prescriptions.create(desk["db"], data, actor=desk["pharmacist"])
    return desk, data, original


def _show(desk, values, **more):
    before = desk["db"].total_changes
    answer = write(desk, "prescription.preview", {"values": values, **more})
    assert desk["db"].total_changes == before
    return answer


def _refuse(desk, values, expected, **more):
    tables = ("pharmacy_prescriptions", "pharmacy_dispensing_orders", "pharmacy_read_usage_mappings",
              "pharmacy_rx_sources", "write_requests", "audit_events")
    before = [count(desk, table) for table in tables]
    untouched = deepcopy(values)
    with pytest.raises(InvalidFields) as error:
        write(desk, "prescription.create", {"request_key": key(), "values": values, **more})
    assert error.value.fields == [expected] and values == untouched
    assert [count(desk, table) for table in tables] == before


@pytest.mark.parametrize("reason", ["additional", "other_department", "distinct"])
def test_one_decision_controls_the_registration_and_audits_only_the_reason_and_count(counter, reason):
    desk, values, original = counter
    shown = _show(desk, values)
    alternatives = shown["registration"]
    assert alternatives["count"] == 1 and "conflicts" not in shown and "source_key" not in shown
    assert shown["matches"][0]["id"] == original["prescription_id"]
    assert len(set(alternatives["digests"].values()) | {shown["digest"]}) == 4
    choice = {"action": "separate", "reason": reason, "review": alternatives["review"]}
    digest = alternatives["digests"][reason]
    assert _show(desk, values, registration_choice=choice)["digest"] == digest
    _refuse(desk, values, "expected_digest", registration_choice=choice, expected_digest=shown["digest"])
    request = {"values": values, "registration_choice": choice, "expected_digest": digest, "request_key": key()}
    created = write(desk, "prescription.create", request)
    assert write(desk, "prescription.create", request) == created
    rid = created["record"]["prescription_id"]
    row, = desk["db"].execute("SELECT * FROM audit_events WHERE kind='pharmacy.prescription.separate'")
    assert (row["entity_id"], row["actor_staff_id"]) == (rid, desk["clerk"])
    assert json.loads(row["after_json"]) == {"reason": reason, "count": 1}
    assert count(desk) == 2 and count(desk, "pharmacy_dispensing_orders") == 1


def test_old_and_direct_creates_cannot_skip_decision_and_edits_never_accept_it(counter):
    desk, values, original = counter
    db = desk["db"]
    shown = _show(desk, values)
    approval = separate_decision(shown)
    _refuse(desk, values, "expected_digest")
    _refuse(desk, values, "expected_digest", expected_digest=shown["digest"])
    with pytest.raises(InvalidFields):
        prescriptions.create(db, values, actor=desk["clerk"])
    with pytest.raises(InvalidFields), transaction(db):
        prescriptions.create_tx(db, values, actor=desk["clerk"], registration_choice=approval["registration_choice"])
    for op in ("preview", "update"):
        with pytest.raises(InvalidFields) as error:
            write(desk, "prescription." + op, {"id": original["prescription_id"], "expected_version": 1,
                                              "values": {"note": "合成"}, **approval})
        assert error.value.fields == ["registration_choice"]
    assert count(desk) == 1


def test_invalid_decisions_and_mismatched_reason_never_create_an_order(counter):
    desk, values, _ = counter
    shown = _show(desk, values)
    approval = separate_decision(shown)
    choice = approval["registration_choice"]
    for invalid in (None, True, [], {}, {**choice, "action": "open"}, {**choice, "reason": ["distinct"]},
                    {**choice, "review": 1}, {**choice, "reason": ""}, {**choice, "extra": "合成"}):
        _refuse(desk, values, "registration_choice", expected_digest=approval["expected_digest"],
                registration_choice=invalid)
        with pytest.raises(InvalidFields):
            _show(desk, values, registration_choice=invalid)
    _refuse(desk, values, "expected_digest", registration_choice={**choice, "reason": "additional"},
            expected_digest=approval["expected_digest"])
    for update in ({"department": "外科"}, {"issued_on": "2026-12-15"}, {"lines": [{**values["lines"][0], "days": 14}]}):
        _refuse(desk, {**values, **update}, "expected_digest", **approval)


@pytest.mark.parametrize("change", ["patient", "allergy", "correction", "void", "merge", "unmerge"])
def test_changed_basis_forces_a_new_review_even_if_the_client_omits_optional_versions(counter, change):
    desk, values, original = counter
    db, actor = desk["db"], desk["pharmacist"]
    pid, rid, source = desk["patient"], original["prescription_id"], original["source_id"]
    with transaction(db):
        target = sources.link_or_create_tx(db, "合成別院", "内科")
    if change == "unmerge":
        merged = sources.merge(db, source, target, "合成統合", expected_version=1, actor=actor)
    approval = separate_decision(_show(desk, values))
    if change == "patient":
        with transaction(db):
            db.execute("UPDATE patients SET version=version+1 WHERE patient_id=?", (pid,))
    elif change == "allergy":
        homecare_conditions.create_allergy(db, pid, {"kind": "allergy", "cause": "合成錠", "source": "other"},
                                           actor=actor)
    elif change == "correction":
        prescriptions.update(db, rid, {"department": "外科"}, expected_version=1, actor=actor)
    elif change == "void":
        prescriptions.void(db, rid, "entry_error", "", expected_version=1, actor=actor)
    elif change == "merge":
        sources.merge(db, source, target, "合成統合", expected_version=1, actor=actor)
    else:
        sources.unmerge(db, source, "合成解除", expected_version=merged["version"], actor=actor)
    _refuse(desk, values, "expected_digest", **approval)
    current = _show(desk, values)
    if change in {"void", "correction"}:
        assert "registration" not in current
    else:
        assert separate_decision(current) != approval


def test_a_change_outside_the_visible_five_still_invalidates_the_review(counter):
    desk, values, original = counter
    db, actor = desk["db"], desk["pharmacist"]
    for _ in range(5):
        create_separate(db, values, actor=actor)
    shown = _show(desk, values)
    assert len(shown["matches"]) == 5 and shown["more_matches"] and shown["registration"]["count"] == 6
    assert all(entry["id"] != original["prescription_id"] for entry in shown["matches"])
    prescriptions.update(db, original["prescription_id"], {"note": "合成訂正"}, expected_version=1, actor=actor)
    after = _show(desk, values)
    assert after["matches"] == shown["matches"] and after["digest"] == shown["digest"]
    _refuse(desk, values, "expected_digest", **separate_decision(shown))


def test_copy_uses_its_own_version_even_when_the_partner_has_not_changed(counter):
    desk, values, _ = counter
    db, actor = desk["db"], desk["pharmacist"]
    old = prescriptions.create(db, {**values, "issued_on": "2026-11-23"}, actor=actor)
    copying = {**values, "copied_from": old["prescription_id"], "prep_groups": [], "mixes": []}
    shown = _show(desk, copying)
    _refuse(desk, copying, "expected_digest", **separate_decision(_show(desk, values)))
    prescriptions.update(db, old["prescription_id"], {"note": "合成訂正"}, expected_version=1, actor=actor)
    assert shown["previous"] == _show(desk, copying)["previous"]
    _refuse(desk, copying, "expected_digest", **separate_decision(shown))


def test_unreadable_previous_is_identified_without_falling_back_to_an_older_record(counter):
    desk, values, original = counter
    db, actor = desk["db"], desk["pharmacist"]
    prescriptions.create(db, {**values, "issued_on": "2026-11-23"}, actor=actor)
    with transaction(db):
        db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?",
                   (original["prescription_id"],))
    shown = _show(desk, values)
    assert shown["previous"] is None and shown["comparison_state"] == "unreadable_direction"
    assert shown["unchosen"]["prescription_id"] == original["prescription_id"]
    assert shown["unchosen"]["version"] == 1 and "lines" not in shown["unchosen"]
    assert shown["matches"][0]["differences"]["usage"] == "unknown"
    _refuse(desk, values, "expected_digest", expected_digest=shown["digest"])
