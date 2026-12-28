"""処方と自局調剤の明細を完全合成の手帳で比べ、確認だけでは記録が変わらないことを確かめる。"""
from __future__ import annotations

import json

import pytest

import homecare_auth
from homecare_records import InvalidFields
import homecare_store as store
from homecare_testkit import REGISTRY
import pharmacy_dispensing_comparison as comparison
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import oral_rp
import test_pharmacy_dispensing_sources as data
from test_pharmacy_read_session import setting


@pytest.fixture
def world(db, monkeypatch):
    with data.synthetic_ledger(db, monkeypatch) as w:
        yield w


def _compare(w, rx, **source):
    args = {**w["access"], "expected_patient_version": 1, "prescription_id": rx["prescription_id"],
            "prescription_version": rx["version"], "store": w["store"], "patient_id": w["patient"]}
    before = w["db"].total_changes
    try:
        return comparison.compare(w["db"], REGISTRY, **{**args, **source})
    finally:
        assert w["db"].total_changes == before


def _prescribe(w, *lines):
    return prescriptions.create(w["db"], {"patient_id": w["patient"], "issued_on": origin.ISSUED,
                                           "note": "Q14NOTES", "lines": list(lines)}, actor=w["actor"])


def test_book_before_and_after_storage_shows_both_brand_and_duration_without_accepting_a_pair(world):
    w = world
    rx = _prescribe(w, line("合成先発錠５ｍｇ", drug_code="690000011", days=14, usage=origin.USAGE,
                            code="1012040400000000", per_day=2))
    rows = data._book()[:7] + oral_rp(name="合成後発錠５ｍｇ", code="690000012", days=10, usage=origin.USAGE)
    rid = data._scan(w, rows)
    held = w["store"].read(rid, staff_id=w["actor"], patient_id=w["patient"], allowed=None)
    with homecare_auth.bounded("read_only"):
        result = _compare(w, rx, read_id=rid)
    assert not w["store"]._scans[held.scan_id].started
    assert result["prescription"]["issued_on"] == "2026-12-17" and result["source"]["dispensed_on"] == "2026-12-18"
    assert result["fields"]["dispensed_on"]["status"] == "unknown"
    assert result["fields"]["split_number"]["status"] == "unknown" and result["source"]["dispensing_no"] == 1
    assert result["relation"]["status"] == "unlinked" and not result["pairs"]
    assert result["proposals"] == [{"prescription_position": 1, "source_position": 1, "reason": "ingredient_strength_form"}]
    change, = result["comparisons"]
    fields = change["fields"]
    assert fields["days"] == {"prescription": 14, "source": 10, "status": "different", "reason": None}
    assert fields["brand"]["status"] == "different"
    assert fields["ingredient"]["status"] == fields["strength"]["status"] == "same"
    assert fields["per_day"]["source"] == 2
    assert result["source"]["lines"][0]["rp_no"] == result["prescription"]["lines"][0]["rp_no"] == 1
    shown = json.dumps(result, ensure_ascii=False)
    assert not any(word in shown for word in (rid, held.read_key, "Q14NOTES", "Q13ADDR", "read_key", "scan_id",
                                               "patient_id", "残薬", "疑義照会", "服用変更", "4日分"))
    key = data._create(w, rid)
    with store.transaction(w["db"]):
        stored = _compare(w, rx, read_source_id=key, expected_version=1)
    assert stored["comparisons"] == result["comparisons"] and stored["source"]["lines"] == result["source"]["lines"]
    assert not stored["pairs"] and stored["source"]["state"] == "pending"


def test_split_number_needs_explicit_fill_evidence_on_each_side(world):
    values = {"patient_id": world["patient"], "issued_on": origin.ISSUED, "lines": [line("合成薬A錠５ｍｇ", days=14)],
              "paper_origin": {"split": {"total": 3, "current": 2}}}
    preview = prescriptions.draft(world["db"], values)
    rx = prescriptions.create(world["db"], values, actor=world["actor"], expected_digest=preview["digest"])
    result = _compare(world, rx, read_id=data._scan(world))
    assert result["source"]["dispensing_no"] == 1
    assert result["fields"]["split_number"] == {
        "prescription": 2, "source": None, "reason": "not_recorded", "status": "unknown"}
    for fill, status in ((1, "different"), (2, "same")):
        source = {**result["source"], "split_number": fill}
        assert comparison.document_fields(rx, source)["split_number"]["status"] == status


def test_split_and_combined_lines_are_reproducible_across_review_and_storage(world):
    w = world
    rx, rid = data._prescription(w), data._scan(w)
    raw = _compare(w, rx, read_id=rid)
    assert not raw["pairs"] and not raw["proposals"]
    assert len(raw["unmatched"]) == 7 and any(row["unmatched_reason"] == "ambiguous" for row in raw["unmatched"])
    # Dispensing rows 1 and 2 both refer to prescription row 1. Row 1 also covers prescription row 2.
    pairs = (*data.PAIRS, {"source_position": 1, "prescription_position": 2})
    review = _compare(w, rx, read_id=rid, pairs=pairs)
    assert _compare(w, rx, read_id=rid, pairs=list(reversed(pairs))) == review
    assert len(review["pairs"]) == 6 and len(review["comparisons"]) == 4 and not review["proposals"]
    assert sorted(row["unmatched_reason"] for row in review["unmatched"]) == ["missing", "unlisted"]
    assert review["source"]["lines"][0]["amount"] == "0.50000"
    changes = {(item["prescription_position"], item["source_position"]): item["fields"]
               for item in review["comparisons"]}
    assert changes[1, 2]["strength"]["status"] == "different"
    assert changes[1, 1]["daily"]["source"] == "0.50000" and changes[1, 1]["daily"]["status"] == "different"
    key = data._create(w, rid)
    data._link(w, key, rx, pairs=review["pairs"])
    setting(w["db"], w["actor"], session.SETTING_ENABLED, False)
    stored = _compare(w, rx, read_source_id=key, expected_version=2, actor=w["clerk"])
    assert stored["pairs"] == review["pairs"] and stored["comparisons"] == review["comparisons"]
    assert stored["relation"] == {"status": "current", "prescription_version": 1}
    with pytest.raises(store.Conflict):
        _compare(w, rx, read_source_id=key, expected_version=2, pairs=data.PAIRS)


_DIRECTIONS = (("１日１回朝食後　服用", "1011000400000000"), ("１日１回夕食後　服用", "1011040000000000"))


def _morning_and_evening():
    return [line("合成薬A錠５ｍｇ", n, usage=text, code=code, per_day=1, days=7)
            for n, (text, code) in enumerate(_DIRECTIONS, 1)]


@pytest.mark.parametrize("coded", [True, False])
def test_unique_morning_and_evening_are_proposed_by_direction_and_not_by_position(world, coded):
    w = world
    rx = _prescribe(w, *_morning_and_evening())
    rows = data._book()[:7]
    for number, (text, code) in enumerate(reversed(_DIRECTIONS), 1):
        drug, usage = oral_rp(number, usage=text, days=7)
        rows.extend((drug, usage.replace(",1,,1", f",2,{code},1") if coded else usage))
    result = _compare(w, rx, read_id=data._scan(w, rows))
    assert [(item["prescription_position"], item["source_position"]) for item in result["proposals"]] == [(1, 2), (2, 1)]
    assert not result["pairs"] and not result["unmatched"]
    assert all(change["fields"]["usage"]["status"] == ("same" if coded else "unknown")
               for change in result["comparisons"])
    if not coded:
        assert all(item["usage_code"] is None for item in result["source"]["lines"])


def test_repeated_official_name_cannot_resolve_the_same_product_twice(world):
    rx = _prescribe(world, *_morning_and_evening())
    rows = data._book()[:7]
    for rp in (1, 2):
        rows.extend(oral_rp(rp, usage=_DIRECTIONS[0][0], days=7))
    result = _compare(world, rx, read_id=data._scan(world, rows))
    assert not result["pairs"] and not result["proposals"] and len(result["unmatched"]) == 4
    assert all(item["unmatched_reason"] == "ambiguous" for item in result["unmatched"])


@pytest.mark.parametrize("change", [
    {"unknown_reasons": ["usage"]}, {"unknown_reasons": ["form"]}, {"form": "3"},
    {"usage": "1日1回朝食後 服用"}, {"usage_code_type": "2", "usage_code": "1011040000000000"},
])
def test_unverified_or_inconsistent_usage_cannot_rank_two_rows(change):
    written = _morning_and_evening()
    source = {"drug_name": "合成薬A錠５ｍｇ", "code_type": "receipt", "drug_code": "690000001", "form": "1",
              "usage": _DIRECTIONS[0][0], "usage_code_type": "1", "usage_code": None, "unknown_reasons": [],
              "amount": "1", "unit": "錠", "potency": None, "quantity": 7, "quantity_unit": "日分",
              "amount_basis": "daily", **change}
    known = origin.lookup(["690000001"])
    facts = comparison.matching._facts(written, include_schedule=False)
    rx = {n: comparison._facts(comparison._prescribed(row, n, n), *values, known)
          for n, (row, *values) in enumerate(zip(written, *facts, strict=True), 1)}
    source_facts = comparison.matching._facts([source], include_schedule=False)
    right = comparison._facts(source, *(v[0] for v in source_facts), known)
    proposed, unmatched = comparison._proposals(rx, {1: right})
    assert not proposed and len(unmatched) == 3
    assert all(item["unmatched_reason"] == "ambiguous" for item in unmatched)


@pytest.mark.parametrize("written,reference,status", [
    ("．５ｍｇ", "5mg", "unknown"), (".5mg", "0.5mg", "unknown"), ("．５％", "5%", "unknown"),
    ("５ｍｇ", "5 mg", "same"), ("０．５ｍｇ", "500μg", "same"), ("0.5mg", "5mg", "different"),
    ("０．５％", "5%", "different"), ("5%", "5mg", "unknown"), ("5mg", "5mL", "unknown"),
    ("5mg/mL", "5mg", "unknown"), ("5mg/10mL", "10mL", "unknown"), ("5mg+10mg", "10mg", "unknown"),
    ("１　５ｍｇ", "15mg", "unknown"), ("1. 5mg", "1.5mg", "unknown"), ("5錠", "5錠", "unknown"),
    ("5mg「合成」", "5mg", "same"), ("5ｍｇ／錠", "5mg", "unknown"), ("－５ｍｇ", "5mg", "unknown"),
])
def test_only_one_complete_strength_can_support_an_ingredient_proposal(written, reference, status):
    def facts(name, code):
        row = comparison._prescribed(line(name, drug_code=code), 1, 1)
        known = {code: {"name": name, "generic_name": "合成成分"}}
        return comparison._facts(row, ("mhlw_medicine", code), None, 7, known)

    left = facts("合成先発錠" + written, "690000011")
    right = facts("合成後発錠" + reference, "690000012")
    strength = comparison._differences(left, right)["strength"]
    assert strength["status"] == status
    if status == "unknown":
        assert strength["reason"] == "incomparable_strength"
    assert comparison._evidence(left, right) == ("ingredient_strength_form" if status == "same" else None)


@pytest.mark.parametrize("text", ["．５ｍｇ", "5錠", "５本", "5mg/mL", "0.5mg/10mL"])
def test_structured_strength_cannot_be_a_count_or_partial_number(text):
    assert comparison._measure(text) is None


def test_invalid_pairs_and_attempts_to_submit_a_document_field_are_rejected(world):
    w = world
    rx, rid = data._prescription(w), data._scan(w)
    for invalid in ([], data.PAIRS[:-1], (*data.PAIRS, data.PAIRS[0]),
                    (*data.PAIRS, {"source_position": 1, "unmatched_reason": "partial"}),
                    (*data.PAIRS, {"prescription_position": 2, "source_position": 5}),
                    ({**data.PAIRS[0], "amount": "5"}, *data.PAIRS[1:])):
        with pytest.raises(InvalidFields):
            _compare(w, rx, read_id=rid, pairs=invalid)
    for invalid in ({}, {"read_id": rid, "read_source_id": 1}, {"read_id": rid, "expected_version": 1}):
        with pytest.raises(InvalidFields):
            _compare(w, rx, **invalid)


def test_equal_combined_strength_cannot_erase_a_difference_or_establish_a_link(world):
    w = world
    rx = _prescribe(w, line("合成後発錠５ｍｇ", drug_code="690000012", amount="2", days=7))
    rows = data._book()[:7] + oral_rp(name="合成後発錠１０ｍｇ", code="690000014", amount="1", days=7)
    rid = data._scan(w, rows)
    result = _compare(w, rx, read_id=rid)
    assert not result["proposals"] and not result["pairs"] and len(result["unmatched"]) == 2
    selected = _compare(w, rx, read_id=rid, pairs=[{"source_position": 1, "prescription_position": 1}])
    change = selected["comparisons"][0]["fields"]
    assert change["strength"]["status"] == change["daily"]["status"] == "different"
    assert change["ingredient"]["status"] == "same"
    partial = _compare(w, rx, read_id=rid, pairs=[{"prescription_position": 1, "unmatched_reason": "partial"},
                                                 {"source_position": 1, "unmatched_reason": "added"}])
    assert not partial["comparisons"] and {e["unmatched_reason"] for e in partial["unmatched"]} == {"partial", "added"}


def test_only_a_patient_the_book_cannot_identify_needs_original_confirmation(world):
    w = world
    rx = data._prescription(w)
    rows = data._book()
    unknown = data._scan(w, [rows[0], *rows[2:]])
    for flag in (False, 1, None):
        with pytest.raises(InvalidFields):
            _compare(w, rx, read_id=unknown, patient_confirmed=flag)
    shown = _compare(w, rx, read_id=unknown, patient_confirmed=True)
    assert shown["source"]["state"] == "preview"
    known = data._scan(w)
    with pytest.raises(InvalidFields):
        _compare(w, rx, read_id=known, patient_confirmed=True)
    saved = data._create(w, known)
    with pytest.raises(InvalidFields):
        _compare(w, rx, read_source_id=saved, expected_version=1, patient_confirmed=True)


def test_both_sides_are_scoped_and_the_read_must_still_belong_to_this_session(world):
    w = world
    rx, rid = data._prescription(w), data._scan(w)
    other_rx = data._prescription(w, w["other"])
    for changed in ({"actor": w["clerk"]}, {"patient_id": w["other"]}, {"allowed": set()},
                    {"expected_patient_version": 2}, {"prescription_version": 2},
                    {"prescription_id": other_rx["prescription_id"]}):
        with pytest.raises(ValueError):
            _compare(w, rx, read_id=rid, **changed)
    w["clock"].now += session.READ_SECONDS
    with pytest.raises(ValueError, match="scan_expired"):
        _compare(w, rx, read_id=rid)
    rid = data._scan(w)
    setting(w["db"], w["actor"], session.SETTING_CODE, "1349000002")
    with pytest.raises(store.Conflict, match="version_conflict"):
        _compare(w, rx, read_id=rid)


def test_legacy_link_compares_the_paper_in_force_at_link_time_even_after_an_old_split_edit(world, monkeypatch):
    from test_pharmacy_dispensing_lifecycle import _update_paper
    from test_pharmacy_work_instructions import _legacy_digest

    w = world
    original = _update_paper(w, data._prescription(w), 1)
    key = data._create(w, data._scan(w))
    with monkeypatch.context() as previous:
        previous.setattr(comparison.dispensing, "content_digest", _legacy_digest)
        data._link(w, key, original)
    saved = data._history(w, key)
    source = {"read_source_id": key, "expected_version": saved["version"]}
    current = _compare(w, original, **source)
    assert current["relation"] == {"status": "current", "prescription_version": original["version"]}
    assert len(current["pairs"]) == len(data.PAIRS)
    expiry = _update_paper(w, original, 1, "2026-12-25")
    unchanged = _compare(w, expiry, pairs=data.PAIRS, **source)
    assert unchanged["relation"] == {"status": "same_content", "prescription_version": original["version"]}
    assert unchanged["pairs"] == current["pairs"]

    # Older writers could leave the link active when only the paper's split number changed.
    with monkeypatch.context() as previous:
        previous.setattr(comparison.dispensing, "content_digest", _legacy_digest)
        corrected = _update_paper(w, expiry, 2, "2026-12-25")
    assert _legacy_digest(corrected) == _legacy_digest(original)
    assert data._history(w, key) == saved
    changed = _compare(w, corrected, **source)
    assert changed["relation"] == {"status": "stale", "prescription_version": original["version"]}
    assert not changed["pairs"]
    with pytest.raises(store.Conflict, match="version_conflict"):
        _compare(w, corrected, pairs=data.PAIRS, **source)
    assert data._history(w, key) == saved


def test_saved_reference_is_not_rebound_when_an_instruction_changes_or_is_cancelled(world):
    w, db = world, world["db"]
    rx, key = data._prescription(w), data._create(w, data._scan(w))
    data._link(w, key, rx)
    for change in ({"allowed": set()}, {"patient_id": w["other"]}, {"expected_patient_version": 2},
                   {"expected_version": 1}, {"actor": None}):
        with pytest.raises(ValueError):
            _compare(w, rx, read_source_id=key, **{"expected_version": 2, **change})
    received = prescriptions.update(db, rx["prescription_id"], {"note": "合成の備考"},
                                    actor=w["actor"], expected_version=1)
    view = _compare(w, received, read_source_id=key, expected_version=2)
    assert view["relation"] == {"status": "same_content", "prescription_version": 1}
    assert view["prescription"]["version"] == 2
    # A pre-existing unflagged change must also be detected while reading, without rewriting the old edition.
    db.execute("SAVEPOINT old_data")
    try:
        db.execute("UPDATE pharmacy_prescriptions SET issued_on='2026-12-16' WHERE prescription_id=?",
                   (rx["prescription_id"],))
        result = _compare(w, received, read_source_id=key, expected_version=2)
        assert result["relation"] == {"status": "stale", "prescription_version": 1} and not result["pairs"]
    finally:
        db.execute("ROLLBACK TO old_data")
        db.execute("RELEASE old_data")
    changed = prescriptions.update(db, rx["prescription_id"], {"prep_groups": [], "mixes": [],
                                   "lines": [line("合成薬A錠５ｍｇ", days=3)]}, actor=w["actor"], expected_version=2)
    with pytest.raises(store.Conflict):
        _compare(w, rx, read_source_id=key, expected_version=2)
    with pytest.raises(store.Conflict):
        _compare(w, changed, read_source_id=key, expected_version=2)
    result = _compare(w, changed, read_source_id=key, expected_version=3)
    assert result["source"]["state"] == "stale" and not result["pairs"]
    data._append(w, key, 3, "voided")
    with pytest.raises(store.Conflict):
        _compare(w, changed, read_source_id=key, expected_version=4)
    another = data._create(w, data._scan(w, data._book("R081219")))
    prescriptions.void(db, rx["prescription_id"], "entry_error", "", actor=w["actor"], expected_version=3)
    with pytest.raises(store.Conflict):
        _compare(w, changed, prescription_version=4, read_source_id=another, expected_version=1)


@pytest.mark.parametrize("amount,unit,potency,status,reason", [
    ("5000", "μg", False, "same", "unit_conversion"), ("5000", "µg", False, "same", "unit_conversion"),
    ("5000.1", "μg", False, "different", "unit_conversion"), ("5", "mg", True, "unknown", "different_potency"),
    ("5", "mg", None, "unknown", "unknown_potency"), ("5", "mL", False, "unknown", "different_dimension"),
    ("5", "不明", False, "unknown", "unknown_unit")])
def test_only_explicit_quantities_of_the_same_dimension_can_be_compared(amount, unit, potency, status, reason):
    left = {"daily": "5", "potency": False}
    right = {"daily": amount, "potency": potency}
    result = comparison._amount(left, right, "daily", (comparison._unit("mg"), comparison._unit(unit)))
    assert result == {"status": status, "reason": reason, "prescription": "5", "source": amount}


def test_no_multiplication_or_inferred_reason_from_different_dose_bases_and_unlisted_drugs(world, monkeypatch):
    w = world
    rx = _prescribe(w, line("合成薬A錠５ｍｇ", amount="2", days=14, portions=["0.5", "1.5"], per_day=2))
    drug, usage = oral_rp(name="合成未収載", form="3", code_type="1", code="", amount="2")
    rid = data._scan(w, data._book()[:7] + [drug, usage.replace("日分", "回分")])
    monkeypatch.setattr(products, "_lookup", lambda codes: {})
    result = _compare(w, rx, read_id=rid)
    assert not result["proposals"] and len(result["unmatched"]) == 2
    explicit = _compare(w, rx, read_id=rid, pairs=[{"source_position": 1, "prescription_position": 1}])
    fields = explicit["comparisons"][0]["fields"]
    assert fields["amount_basis"]["status"] == fields["form"]["status"] == "different"
    assert fields["single"]["prescription"] == ["0.5", "1.5"] and fields["single"]["source"] == "2"
    for name in ("single", "days", "times", "total", "daily", "ingredient", "brand", "route"):
        assert fields[name]["status"] == "unknown"
