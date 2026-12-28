"""入力途中の処方・手帳と患者内の履歴の照合。患者・医療機関・薬はすべて合成。"""
from __future__ import annotations

import json

import pytest

from homecare_records import InvalidFields
from homecare_testkit import REGISTRY, first_staff, patient
import pharmacy_copy
import pharmacy_prescriptions as prescriptions
import pharmacy_read_matches as matching
import pharmacy_read_session as session
import pharmacy_rx_products as products
import pharmacy_sources as sources
import rx_origin_cases as origin
from rx_testkit import historical, line
import test_pharmacy_combined_register as combined
import test_pharmacy_dispensing_sources as data
from test_pharmacy_read_register import key
from test_pharmacy_read_session import scan


def _drug(code="690000011", days=14, usage="合成 朝"):
    return {"drug_name": origin.lookup([code])[code]["name"], "code_system": "mhlw_medicine",
            "drug_code": code, "usage": usage, "days": days, "line_kind": "regular"}


def _record(*lines, name="合成医院", dept="内科", date=origin.ISSUED):
    return {"institution": name, "department": dept, "issued_on": date, "lines": list(lines)}


@pytest.fixture
def desk(db, monkeypatch):
    actor = first_staff(db)["staff_id"]
    pid = patient(db, actor)["patient_id"]
    monkeypatch.setattr(products, "_lookup", origin.lookup)
    monkeypatch.setattr(pharmacy_copy, "generic_resolver", lambda: None)

    def saved(*lines, other=None, **options):
        return historical(db, {"patient_id": other or pid, **_record(*lines, **options)}, actor=actor)

    return db, actor, pid, saved


def test_the_notebook_finds_the_prescribed_brand_before_entry_and_only_the_last_five(desk):
    db, _, pid, saved = desk
    days = [saved(_drug(), date=f"2026-12-{i:02}") for i in range(12, 18)]
    saved(_drug(), date="2026-12-19")
    book = {**_record(_drug("690000012", 10), date=""), "dispensed_on": origin.DISPENSED}
    answer = matching.compare(db, pid, book)
    assert answer["duplicate"] is None and not answer["conflicts"] and answer["more_matches"]
    assert [item["id"] for item in answer["matches"]] == [row["prescription_id"] for row in days[:0:-1]]
    first = answer["matches"][0]
    assert first["reason"] == "recent_source" and first["date_basis"] == "issued"
    assert first["issued_on"] == origin.ISSUED and not first["conflict"]
    assert first["differences"] == {"drug": "different", "usage": "same", "days": "different"}
    missing = {**book, "lines": [{"drug_name": "", "usage": "", "days": None}]}
    item = matching.compare(db, pid, missing)["matches"][0]
    assert item["id"] == first["id"] and set(item["differences"].values()) == {"unknown"}


def test_later_dispensed_keeps_the_current_prescription_only_while_the_original_link_is_live(db, monkeypatch):
    with data.synthetic_ledger(db, monkeypatch) as w:
        monkeypatch.setattr(session, "STORE", w["store"])
        w["registry"] = REGISTRY
        book = combined._scan_book(w, date="R081220")
        rid = book["read_id"]
        header = {name: book["record"][name] for name in ("institution", "department", "prescriber")}
        body = {
            "values": {**header, "patient_id": w["patient"], "issued_on": "2026-12-20",
                       "lines": combined._completed_lines(book)},
            "read": {"id": rid, "row_ids": [1, 2, 3, 4], "excluded": []},
            "use_dispensed_on": True, "expected_patient_version": 1,
            "dispensing_link": {"read_id": rid,
                                "pairs": [{"source_position": i, "prescription_position": i} for i in range(1, 5)]},
        }
        review = combined._write(w, "prescription.preview", body)
        saved = combined._write(w, "prescription.create",
                                {**body, "expected_digest": review["digest"], "request_key": key()})
        ident = saved["record"]["prescription_id"]
        source = saved["dispensing_source"]["read_source_id"]
        paper = combined._paper_raw("5081217").replace(b"82,1", b"52,5081220\r\n82,1")

        def candidates(raw=paper):
            before = db.total_changes
            entry, = scan(w, [raw], staff=w["actor"])["drafts"]
            assert db.total_changes == before
            return [(m["id"], m["version"], m["reason"], m["conflict"]) for m in entry["matches"]]

        assert candidates() == [(ident, 1, "later_dispensed", False)]
        prescriptions.update(db, ident, {"note": "合成メモの訂正"}, expected_version=1, actor=w["actor"])
        link = data._history(w, source)
        assert link["state"] == "linked" and link["versions"][-1]["prescription_version"] == 1
        assert candidates() == [(ident, 2, "later_dispensed", False)]
        assert not candidates(paper.replace(b"5081220", b"5081219"))
        assert not candidates(paper.replace(b"9100001", b"9100002"))
        assert data._counts(db, ("pharmacy_prescriptions", "pharmacy_dispensing_orders")) == (1, 1)
        prescriptions.update(db, ident, {"prescriber": "別の合成医師"}, expected_version=2, actor=w["actor"])
        assert data._history(w, source)["state"] == "stale"
        assert not candidates()


def test_the_oldest_same_day_match_is_ranked_before_limiting_notebook_results(desk):
    db, _, pid, saved = desk
    expected = saved(_drug(), date=origin.DISPENSED)
    for _ in range(5):
        saved(_drug("690000012"), date=origin.DISPENSED)
    answer = matching.compare(db, pid, {**_record(_drug(), date=""), "dispensed_on": origin.DISPENSED})
    assert not answer["conflicts"] and answer["more_matches"] and len(answer["matches"]) == 5
    assert answer["matches"][0]["id"] == expected["prescription_id"]
    assert answer["matches"][0]["reason"] == "recent_source"


@pytest.mark.parametrize("a,b", [
    ({"per_day": 1}, {"per_day": 2}),
    ({"interval_days": 1}, {"interval_days": 2}),
    ({"timings": ["morning"]}, {"timings": ["evening"]}),
])
def test_comparison_keeps_the_duration_with_the_actual_schedule(desk, a, b):
    db, _, pid, saved = desk
    first, second = {**_drug(days=14), **a}, {**_drug(days=7), **b}
    saved(first, second)

    def status(*rows):
        return matching.compare(db, pid, _record(*rows))["matches"][0]["differences"]

    assert status(second, first) == {"drug": "same", "usage": "same", "days": "same"}
    assert status({**first, "days": 7}, {**second, "days": 14}) == {
        "drug": "same", "usage": "same", "days": "different"}
    assert status({**first, **b}, second)["usage"] == "different"
    assert status(_drug(days=14), second)["usage"] == "unknown"


def test_mixed_code_systems_with_equal_totals_do_not_prove_a_brand_change():
    a, b = _drug(), _drug("690000012")
    yj_a = {**a, "code_system": "yj", "drug_code": "1234567F9000"}
    yj_b = {**b, "code_system": "yj", "drug_code": "1234567F9001"}
    old = matching._facts([a, yj_b])
    assert matching._differences(matching._facts([yj_a, b]), old)["drug"] == "unknown"
    assert matching._differences(matching._facts([yj_b, b]), old)["drug"] == "different"
    assert matching._differences(matching._facts([yj_b, a]), old)["drug"] == "same"


def test_conflicts_include_every_same_source_and_missing_department_beyond_the_display_cap(desk):
    db, actor, pid, saved = desk
    entries = [saved(_drug("690000012")) for _ in range(6)]
    missing = saved(_drug("690000002"), dept="")
    other = saved(_drug(), name="合成別院")
    saved(_drug("690000012"), name="合成医院分院", dept="")
    saved(_drug("690000012"), dept="外科")
    saved(_drug(), other=patient(db, actor)["patient_id"])
    void = saved(_drug())
    prescriptions.void(db, void["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
    answer = matching.compare(db, pid, _record(_drug()))
    assert answer["duplicate"] is None and answer["more_matches"]
    assert {row["id"]: row["reason"] for row in answer["conflicts"]} == {
        **{item["prescription_id"]: "same_source" for item in entries}, missing["prescription_id"]: "same_institution"}
    assert len([item for item in answer["matches"] if item["conflict"]]) == 5
    reference, = [item for item in answer["matches"] if not item["conflict"]]
    assert reference["id"] == other["prescription_id"] and reference["reason"] == "same_drugs"
    assert "patient_id" not in repr(answer) and "read_key" not in repr(answer)
    with pytest.raises(InvalidFields):
        matching.compare(db, pid, {**_record(_drug()), "patient_id": pid + 1})


def test_drug_identity_preserves_multiplicity_and_ranks_complete_information_first(desk):
    db, _, pid, saved = desk
    a, b = _drug(), _drug("690000012", 10, "合成 夕")
    exact = saved(b, a, a)
    changed = saved({**a, "days": 10}, a, {**b, "days": 14})
    fewer = saved(a, b)
    saved(b, b, a, name="合成別院")
    request = _record(a, a, b)
    result = matching.compare(db, pid, request)
    assert result["duplicate"] == {"prescription_id": changed["prescription_id"], "issued_on": origin.ISSUED}
    assert [item["id"] for item in result["matches"]] == [
        exact["prescription_id"], changed["prescription_id"], fewer["prescription_id"]]
    best, swapped, short = [item["differences"] for item in result["matches"]]
    assert set(best.values()) == {"same"} and swapped["days"] == "different" and short["drug"] == "different"
    assert matching.compare(db, pid, _record(b, a, a)) == result


def test_a_merge_undo_or_correction_rechecks_the_patient_history(desk):
    db, actor, pid, saved = desk
    original = line("合成先発錠５ｍｇ", days=14, drug_code="690000011")
    a = prescriptions.create(db, {"patient_id": pid, **_record(original, name="合成旧医院", date="2026-12-10")},
                             actor=actor)
    b = saved(_drug("690000012"), name="合成新医院")
    request = _record(_drug(), name="合成旧医院")
    assert not matching.compare(db, pid, request)["matches"]
    linked = sources.merge(db, a["source_id"], b["source_id"], "合成の統合", expected_version=1, actor=actor)
    result = matching.compare(db, pid, request)
    assert result["source_key"] == b["source_id"]
    assert result["conflicts"] == [{"id": b["prescription_id"], "version": 1, "reason": "same_source",
                                    "source_key": b["source_id"]}]
    sources.unmerge(db, a["source_id"], "合成の解除", expected_version=linked["version"], actor=actor)
    assert not matching.compare(db, pid, request)["matches"]
    prescriptions.update(db, a["prescription_id"], {"issued_on": origin.ISSUED}, expected_version=1, actor=actor)
    match, = matching.compare(db, pid, request)["matches"]
    assert match["id"] == a["prescription_id"] and match["version"] == 2


def test_missing_sources_and_similar_spellings_do_not_prove_a_conflict(desk):
    db, _, pid, saved = desk
    saved(_drug(), name="", dept="")
    saved(_drug(), name="医療法人合成医院", dept="")
    for name in ("", "合成医院"):
        answer = matching.compare(db, pid, _record(_drug(), name=name, dept=""))
        assert not answer["conflicts"] and [m["reason"] for m in answer["matches"]] == ["same_drugs"] * 2
        assert not matching.compare(db, pid, _record({}, name=name, dept=""))["matches"]


def test_institution_codes_must_be_confirmed_on_both_sides_and_only_supplement_an_absent_department():
    current = {"source_key": None, "institution": "合成別名", "department": "", "source_institution_code": "1319100001"}
    prior = {"source_key": 3, "institution": "合成正式名", "department": "内科"}
    assert matching._source_reason(current, prior) is None
    assert matching._source_reason(current, {**prior, "source_institution_code": "1319100002"}) is None
    both = {**prior, "source_institution_code": current["source_institution_code"]}
    assert matching._source_reason(current, both) == "same_institution"
    assert matching._source_reason({**current, "department": "外科"}, both) is None


def test_equal_text_does_not_hide_different_official_codes_or_an_uncertain_drug():
    first = {**_drug(), "direction": {"code": "1012040400000000"}}
    second = {**_drug(), "direction": {"code": "1013044400000000"}}
    original = matching._facts([first])
    changed = matching._facts([second])
    unknown = matching._facts([{**_drug(), "unknown_reasons": ["drug_conflict", "usage", "quantity"]}])
    assert matching._differences(original, changed)["usage"] == "different"
    assert matching._differences(original, matching._facts([_drug()]))["usage"] == "unknown"
    assert matching._differences(matching._facts([first, _drug()]),
                                 matching._facts([_drug(), second]))["usage"] == "different"
    assert set(matching._differences(original, unknown).values()) == {"unknown"}
    yj = matching._facts([{**_drug(), "code_system": "yj", "drug_code": "1234567F9000"}])
    assert matching._differences(original, yj)["drug"] == "unknown"


def test_an_unconfirmed_product_already_filled_in_the_draft_is_not_same_drugs(desk):
    db, _, pid, saved = desk
    saved(_drug())
    saved(_drug(), name="合成別院")
    request = _record(_drug())
    scan = {**request, "checks": [{"line": 1, "kind": "drug_candidate"}]}
    draft, confirmed = matching.compare_many(db, pid, [scan, request])
    assert draft["duplicate"] == confirmed["duplicate"] and draft["duplicate"] is not None
    match, = draft["matches"]
    assert match["conflict"] and match["differences"]["drug"] == "unknown"
    assert [m["reason"] for m in confirmed["matches"]] == ["same_source", "same_drugs"]


def test_dispensing_candidates_are_injected_scoped_and_separate_from_prescription_conflicts(desk):
    db, _, pid, saved = desk
    same_day = saved(_drug(), name="合成別院", date=origin.DISPENSED)
    book = {**_record(_drug(), date=""), "dispensed_on": origin.DISPENSED}
    item = {"patient_id": pid, "read_source_id": 10, "version": 3, "state": "pending",
            "dispensed_on": origin.DISPENSED, "source_institution": "合成医院", "source_department": "内科",
            "lines": [{"code_type": "receipt", "drug_code": "690000011", "drug_name": _drug()["drug_name"],
                       "usage": "合成 朝", "quantity": 14, "quantity_unit": "日分", "unknown_reasons": ()}]}
    docs = [item, {**item, "patient_id": pid + 1, "read_source_id": 11},
            {**item, "state": "voided", "read_source_id": 12},
            {**item, "dispensed_on": origin.ISSUED, "read_source_id": 13},
            {**item, "released_at": 1, "read_source_id": 14}]
    answer = matching.compare(db, pid, book, documents=docs)
    assert not answer["conflicts"] and not answer["more_matches"]
    rx, document = answer["matches"]
    assert rx["id"] == same_day["prescription_id"] and rx["reason"] == "same_drugs"
    assert document["kind"] == "dispensing" and document["id"] == 10 and document["version"] == 3
    assert document["issued_on"] is None and document["dispensed_on"] == origin.DISPENSED
    assert document["reason"] == "same_dispensed_on" and document["date_basis"] == "dispensed"
    assert set(document["differences"].values()) == {"same"}
    assert "read_source_id" not in document and "lines" not in document


def test_display_caps_each_group_and_preserves_the_full_conflict_list(desk):
    db, _, pid, saved = desk
    own = [saved(_drug())["prescription_id"] for _ in range(6)]
    other = [saved(_drug(), name=f"合成別院{i}")["prescription_id"] for i in range(6)]
    docs = [{"patient_id": pid, "read_source_id": i, "version": 1, "state": "stale",
             "dispensed_on": origin.DISPENSED, "source_institution": "合成医院", "source_department": "",
             "lines": [_drug()]} for i in range(1, 7)]
    record = {**_record(_drug()), "dispensed_on": origin.DISPENSED}
    answer = matching.compare(db, pid, record, documents=docs)
    assert answer == matching.compare(db, pid, record, documents=reversed(docs))
    assert answer["more_matches"] and [m["id"] for m in answer["conflicts"]] == own[::-1]
    assert [m["id"] for m in answer["matches"]] == own[:0:-1] + other[:0:-1] + [6, 5, 4, 3, 2]


def test_legacy_name_only_duplicate_does_not_make_the_drug_comparison_certain(desk):
    db, _, pid, saved = desk
    uncoded = {"drug_name": "合成旧名", "usage": "合成 朝", "days": 14, "line_kind": "regular"}
    former = saved(uncoded)
    answer = matching.compare(db, pid, _record({**uncoded, "drug_name": " 合成旧名 "}))
    assert answer["duplicate"] == {"prescription_id": former["prescription_id"], "issued_on": origin.ISSUED}
    assert answer["matches"][0]["differences"]["drug"] == "unknown"


@pytest.mark.parametrize("fields,direction,usage,days", [
    ({"line_kind": "prn"}, None, "same", "unknown"),  # 旧行は頓服の回数が days に入っている。
    ({"quantity_unit": "日分"}, None, "same", "same"),
    ({}, {}, "unknown", "same"),
    ({}, {**line()["direction"], "code": ["合成"]}, "unknown", "same"),
    ({}, line(supplements=[{"kind": "5", "text": "合成補足"}])["direction"], "different", "same"),
])
def test_history_decoding_preserves_old_counts_and_flags_unreadable_directions(desk, fields, direction, usage, days):
    db, _, pid, saved = desk
    current = {**_drug(), "quantity_unit": "日分"}
    previous = saved({**_drug(), **fields})
    if direction is not None:
        db.execute("UPDATE pharmacy_prescription_lines SET direction=?,dosage=? WHERE prescription_id=?",
                   (json.dumps(direction), json.dumps(line()["dosage"]), previous["prescription_id"]))
    match, = matching.compare(db, pid, _record(current))["matches"]
    assert match["id"] == previous["prescription_id"] and match["conflict"]
    assert match["differences"] == {"drug": "same", "usage": usage, "days": days}


def test_a_header_with_no_comparable_lines_still_counts_as_a_conflict(desk):
    db, _, pid, saved = desk
    previous = saved(_drug())
    header_id = db.execute("""
        INSERT INTO pharmacy_prescriptions(patient_id,issued_on,institution,department,source_id,prescriber,note,
            prescription_kind,received_at,entry_method,created_at,updated_at,dispensed_on,version)
        SELECT patient_id,issued_on,institution,department,source_id,prescriber,note,
            prescription_kind,received_at,entry_method,created_at,updated_at,?,2
        FROM pharmacy_prescriptions WHERE prescription_id=?""", (origin.DISPENSED, previous["prescription_id"])).lastrowid
    answer = matching.compare(db, pid, _record(_drug()))
    assert [c["id"] for c in answer["conflicts"]] == [header_id, previous["prescription_id"]]
    assert answer["duplicate"]["prescription_id"] == previous["prescription_id"]
    empty, = [m for m in answer["matches"] if m["id"] == header_id]
    assert empty["version"] == 2 and empty["dispensed_on"] == origin.DISPENSED
    assert set(empty["differences"].values()) == {"unknown"}


def test_batch_spelling_lookup_respects_legacy_pipe_keys(desk):
    db, _, _, saved = desk
    item = saved(_drug(), name="合成医院｜東")
    db.execute("UPDATE pharmacy_rx_sources SET fold_key=? WHERE source_id=?", ("合成医院|東|内科", item["source_id"]))
    names = [("合成医院|東", "内科"), ("合成医院", "東｜内科"), ("", "")]
    expected = {names[0]: item["source_id"], names[1]: None, names[2]: None}
    assert sources.find_many(db, names) == expected == {name: sources.find(db, *name) for name in names}


@pytest.mark.parametrize("rows, history, drafts", [(1, 0, 1), (1, 1, 1), (60, 1, 1), (1, 7, 1), (60, 7, 3)])
def test_multiple_drafts_and_history_rows_share_one_read_only_batch(desk, rows, history, drafts):
    db, _, pid, saved = desk
    for _ in range(history):
        saved(*[_drug()] * rows)
    requests = [_record(*[_drug("690000012")] * rows, name="合成医院" + "　" * i) for i in range(drafts)]
    changes = db.total_changes
    reads = []

    def count(sql):
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            reads.append(sql)

    db.set_trace_callback(count)
    try:
        results = matching.compare_many(db, pid, requests)
    finally:
        db.set_trace_callback(None)
    assert len(results) == drafts and all(len(result["conflicts"]) == history for result in results)
    assert db.total_changes == changes and len(reads) == (3 if history else 2)  # 表記・見出し・候補の照合欄だけ
    assert sum("pharmacy_prescription_lines" in sql for sql in reads) == bool(history)
    assert not any("pharmacy_prescription_prep_" in sql or "pharmacy_prescription_mixes" in sql for sql in reads)
