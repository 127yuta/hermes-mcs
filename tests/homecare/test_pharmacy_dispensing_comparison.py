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


def test_unique_morning_and_evening_are_proposed_by_direction_and_not_by_position(world):
    w = world
    times = [("１日１回朝食後　服用", "1011000400000000"), ("１日１回夕食後　服用", "1011040000000000")]
    rx = _prescribe(w, *(line("合成薬A錠５ｍｇ", n, usage=text, code=code, per_day=1, days=7)
                         for n, (text, code) in enumerate(times, 1)))
    rows = data._book()[:7]
    for number, (text, code) in enumerate(reversed(times), 1):
        drug, usage = oral_rp(number, usage=text, days=7)
        rows.extend((drug, usage.replace(",1,,1", f",2,{code},1")))
    result = _compare(w, rx, read_id=data._scan(w, rows))
    assert [(item["prescription_position"], item["source_position"]) for item in result["proposals"]] == [(1, 2), (2, 1)]
    assert not result["pairs"] and not result["unmatched"]
    assert all(change["fields"]["usage"]["status"] == "same" for change in result["comparisons"])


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
    changed = prescriptions.update(db, rx["prescription_id"], {"prep_groups": [], "mixes": [],
                                   "lines": [line("合成薬A錠５ｍｇ", days=3)]}, actor=w["actor"], expected_version=2)
    with pytest.raises(store.Conflict):
        _compare(w, rx, read_source_id=key, expected_version=2)
    result = _compare(w, changed, read_source_id=key, expected_version=2)
    assert result["relation"] == {"status": "stale", "prescription_version": 1} and not result["pairs"]
    data._append(w, key, 2, "stale")
    assert not _compare(w, changed, read_source_id=key, expected_version=3)["pairs"]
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
