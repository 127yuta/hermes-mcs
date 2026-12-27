"""Prescription sources: folded spellings share one record, merges count as one, backfill changes nothing."""
from unittest.mock import patch

import pytest

import homecare_catalog
import homecare_records as records
import pharmacy_api
from rx_testkit import historical, line as rx_line
import pharmacy_copy as copying
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _staff(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor):
    return records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]


def _rx(db, patient, actor, institution, department="", issued_on="2026-11-20"):
    return prescriptions.create(db, {"patient_id": patient, "issued_on": issued_on, "institution": institution,
                                     "department": department, "lines": [rx_line("合成錠A", days=7)]}, actor=actor)


def test_folded_spellings_share_one_record_and_empty_stays_apart(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    one = _rx(db, patient, actor, "合成病院", "内科", "2026-10-01")
    # full-width / spacing variants fold to the same source in the same write transaction
    two = _rx(db, patient, actor, "合成病院　", " 内科", "2026-11-01")
    assert one["source_id"] is not None and one["source_id"] == two["source_id"]
    assert db.execute("SELECT count(*) FROM pharmacy_rx_sources").fetchone()[0] == 1
    # a different department is a different source
    three = _rx(db, patient, actor, "合成病院", "外科", "2026-11-05")
    assert three["source_id"] != one["source_id"]
    # an empty institution keeps no source and never mixes with the others
    four = _rx(db, patient, actor, "", "", "2026-11-10")
    assert four["source_id"] is None
    # editing the institution relinks in the same transaction
    moved = prescriptions.update(db, four["prescription_id"], {"institution": "合成病院", "department": "内科"},
                                 expected_version=1, actor=actor)
    assert moved["source_id"] == one["source_id"]


@pytest.mark.parametrize("legacy", [False, True])
def test_pipe_in_institution_and_department_stays_distinct_even_with_an_old_key(db, legacy):
    actor = _staff(db)
    patient = _patient(db, actor)
    first = _rx(db, patient, actor, "合成病院｜東", "内科", "2026-10-01")
    if legacy:
        db.execute("UPDATE pharmacy_rx_sources SET fold_key=? WHERE source_id=?",
                   ("合成病院|東|内科", first["source_id"]))
    def preview_partner(institution, department):
        values = {"patient_id": patient, "issued_on": "2026-10-04", "institution": institution,
                  "department": department, "lines": [rx_line("合成錠A", days=7)]}
        return pharmacy_api.write(db, "prescription.preview", {"values": values},
                                  actor=actor, registry=REGISTRY)["previous"]

    assert preview_partner("合成病院", "東|内科") is None
    second = _rx(db, patient, actor, "合成病院", "東|内科", "2026-10-02")
    assert first["source_id"] != second["source_id"]
    assert copying.select_comparison(db, second)["state"] == "no_same_source"
    assert preview_partner("合成病院|東", "内科")["prescription_id"] == first["prescription_id"]
    assert preview_partner("合成病院", "東｜内科")["prescription_id"] == second["prescription_id"]
    third = _rx(db, patient, actor, "合成病院|東", "内科", "2026-10-03")
    assert third["source_id"] == first["source_id"]
    assert copying.select_comparison(db, third)["previous"]["prescription_id"] == first["prescription_id"]
    assert len(sources.for_patient(db, patient)) == 2


def test_previous_choices_identify_the_record_and_merged_source_without_loading_every_line(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    target = _rx(db, patient, actor, "合成甲病院", "内科", "2026-10-01")
    _rx(db, patient, actor, "合成甲病院", "外科", "2026-10-08")
    alias = prescriptions.create(db, {
        "patient_id": patient, "issued_on": "2026-11-03", "prescription_kind": "regular",
        "institution": "合成旧館", "department": "旧内科",
        "lines": [rx_line(f"合成錠{i}", rp_no=i // 2 + 1, days=7) for i in range(12)],
    }, actor=actor)
    sources.merge(db, alias["source_id"], target["source_id"], "表記を確認", expected_version=1, actor=actor)
    cancelled = _rx(db, patient, actor, "合成甲病院", "内科", "2026-11-05")
    prescriptions.void(db, cancelled["prescription_id"], "wrong_patient", "", expected_version=1, actor=actor)
    _rx(db, _patient(db, actor), actor, "合成別院")
    # Old data has no stored Rp numbers. Identical neighbours share an Rp, non-neighbours do not.
    old = historical(db, {
        "patient_id": patient, "issued_on": "2026-10-05", "prescription_kind": "temporary",
        "institution": "合成乙医院", "department": "内科",
        "lines": [{"drug_name": f"合成旧薬{i}", "line_kind": "regular", "days": days}
                  for i, days in enumerate([7, 7, 14, 7])],
    }, actor=actor)
    statements = []
    db.set_trace_callback(statements.append)
    try:
        choices = sources.previous_for_patient(db, patient)
    finally:
        db.set_trace_callback(None)
    assert sum("from pharmacy_prescription_lines" in s.lower() for s in statements) <= 2
    assert [(r["institution"], r["department"], r["rp_count"], r["drug_count"]) for r in choices] == [
        ("合成旧館", "旧内科", 6, 12), ("合成甲病院", "外科", 1, 1), ("合成乙医院", "内科", 3, 4)]
    merged, separate, legacy = choices
    assert merged["prescription_id"] == alias["prescription_id"] and merged["prescription_kind"] == "regular"
    assert (merged["merged_institution"], merged["merged_department"]) == ("合成甲病院", "内科")
    assert separate["merged_institution"] is separate["merged_department"] is None
    assert legacy["prescription_kind"] == "temporary" and old["rp_numbers"] == [1, 1, 2, 3]
    assert not any({"lines", "drug_name", "read_key"} & r.keys() for r in choices)
    page = pharmacy_api.read(db, "prescriptions", {"patient": patient, "previous": "1", "id": old["prescription_id"]})
    assert page["previous"] == choices and len(page["items"]) == 1
    with patch.object(prescriptions, "add_previous_counts", side_effect=AssertionError("write-time check")):
        checked = sources.previous_for_patient(db, patient, used=[target["prescription_id"]], with_counts=False)
        assert [r["prescription_id"] for r in checked] == [r["prescription_id"] for r in (separate, legacy)]


def test_candidates_keep_an_existing_merge_target_at_the_end(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    third = _rx(db, patient, actor, "合成病院分院", "", "2026-10-01")["source_id"]
    target = _rx(db, patient, actor, "合成病院", "", "2026-10-02")["source_id"]
    first = _rx(db, patient, actor, "法人合成病院", "", "2026-10-03")["source_id"]
    sources.merge(db, first, target, "表記を確認", expected_version=1, actor=actor)
    pairs = sources.candidates(db)
    assert [(pair["from"]["source_id"], pair["into"]["source_id"]) for pair in pairs] == [(third, target)]
    sources.merge(db, third, target, "表記を確認", expected_version=1, actor=actor)
    assert sources.candidates(db) == []

    other = _rx(db, patient, actor, "合成病院分院別館")["source_id"]
    alias = _rx(db, patient, actor, "法人合成病院分院別館")["source_id"]
    sources.merge(db, alias, other, "表記を確認", expected_version=1, actor=actor)
    assert sources.candidates(db) == []  # neither existing target can be merged into the other
    restored = sources.unmerge(db, third, "別の病院と確認", expected_version=2, actor=actor)
    assert sources.candidates(db) == [
        {"from": restored, "into": sources.get(db, other)},
        {"from": restored, "into": sources.get(db, target)},
    ]


def test_candidates_fold_each_name_once_and_keep_department_and_corporate_word_rules(db):
    names = [("合成Ａ", "内科"), ("合成a", "外科"), ("一般社団法人合成Ａ", "内科"),
             ("医療法人合成A", "外科"), ("法人", ""), ("株式会社", ""), ("有限会社", ""), ("　", "")]
    db.executemany(
        "INSERT INTO pharmacy_rx_sources(source_id,name,department,fold_key,created_at,updated_at) VALUES(?,?,?,?,1,1)",
        [(i, name, dept, sources.fold_of(name, dept)) for i, (name, dept) in enumerate(names, 1)])
    with patch.object(sources, "search_fold", wraps=sources.search_fold) as fold:
        pairs = sources.candidates(db)
    # Different departments exclude 2/1, but not 4/3, which match only after stripping.
    # 5 is still a substring of 4 and 3. Empty stripped names alone never match.
    assert [(pair["from"]["source_id"], pair["into"]["source_id"]) for pair in pairs] == [
        (5, 4), (5, 3), (4, 3), (4, 2), (4, 1), (3, 2), (3, 1)]
    assert fold.call_count <= len(names) + len(sources.STRIP_WORDS)


def test_merges_count_as_one_and_unmerge_restores(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    one = _rx(db, patient, actor, "医療法人合成病院", "", "2026-10-01")
    two = _rx(db, patient, actor, "合成病院", "", "2026-11-01")
    assert one["source_id"] != two["source_id"]
    # candidates are only listed: nothing merges by itself
    pairs = sources.candidates(db)
    assert len(pairs) == 1
    first, second = sorted((one["source_id"], two["source_id"]))
    assert sources.key_of(db, one) != sources.key_of(db, two)
    row = sources.get(db, first)
    sources.merge(db, first, second, "同じ病院の表記ゆれ", expected_version=row["version"], actor=actor)
    assert sources.key_of(db, one) == second and sources.key_of(db, two) == second
    # the prescription rows themselves are not rewritten
    assert prescriptions.prescription(db, one["prescription_id"])["source_id"] == first
    # no chains
    three = _rx(db, patient, actor, "合成医院", "", "2026-11-05")
    with pytest.raises(records.InvalidFields):
        sources.merge(db, three["source_id"], first, "x", expected_version=1, actor=actor)
    with pytest.raises(records.InvalidFields):
        sources.merge(db, second, three["source_id"], "x", expected_version=1, actor=actor)
    # merged rows cannot merge again
    current = sources.get(db, first)
    with pytest.raises(ValueError, match="source_merged"):
        sources.merge(db, first, three["source_id"], "x", expected_version=current["version"], actor=actor)
    # unmerge restores the split, with a note required
    with pytest.raises(records.InvalidFields):
        sources.unmerge(db, first, "", expected_version=current["version"], actor=actor)
    current = sources.get(db, first)
    sources.unmerge(db, first, "別の病院だった", expected_version=current["version"], actor=actor)
    assert sources.key_of(db, one) == first
    kinds = [row[0] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.source.%'")]
    assert "pharmacy.source.merge" in kinds and "pharmacy.source.unmerge" in kinds


def test_registration_and_correction_report_the_source_used_by_previous_do(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    original = _rx(db, patient, actor, "合成A医院")["source_id"]
    target = _rx(db, patient, actor, "合成医院")["source_id"]
    sources.merge(db, original, target, "表記を確認", expected_version=1, actor=actor)
    payload = {"patient_id": patient, "issued_on": "2026-10-01", "institution": "合成Ａ医院",
               "lines": [rx_line("見本錠", days=7, started_on="2026-10-02")]}
    created = pharmacy_api.write(db, "prescription.create", {"values": payload, "confirm_periods": True},
                                 actor=actor, registry=REGISTRY)
    row = created["record"]
    assert row["source_id"] == original and row["period_confirmed_by"] == actor
    assert created["effective_source_id"] == target == sources.previous_for_patient(db, patient)[0]["effective_source_id"]
    edited = pharmacy_api.write(db, "prescription.update", {
        "id": row["prescription_id"], "expected_version": row["version"], "values": {"institution": "合成A医院"}},
        actor=actor, registry=REGISTRY)
    assert edited["effective_source_id"] == target
    assert edited["record"] == prescriptions.prescription(db, row["prescription_id"])
    assert edited["record"]["source_id"] == original


def test_unmerge_restores_prescriptions_created_edited_or_backfilled_during_merge(db):
    actor = _staff(db)
    patient, other = _patient(db, actor), _patient(db, actor)
    spelling = "医療法人合成病院"
    first = _rx(db, patient, actor, spelling, "内科", "2026-10-01")
    second = _rx(db, patient, actor, "合成病院", "内科", "2026-10-02")
    earlier = _rx(db, other, actor, spelling, "内科", "2026-10-03")
    db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL WHERE prescription_id=?", (earlier["prescription_id"],))
    original, target = first["source_id"], second["source_id"]
    merged = sources.merge(db, original, target, "表記を確認", expected_version=1, actor=actor)
    assert sources.backfill(db, actor=actor)["linked"] == 1
    assert [row["source_id"] for row in sources.for_patient(db, other)] == [target]
    edited = prescriptions.update(db, first["prescription_id"], {"note": "合成の追記"}, expected_version=1, actor=actor)
    current = _rx(db, patient, actor, spelling, "内科", "2026-10-04")
    assert sources.key_of(db, current) == sources.find(db, spelling, "内科") == target
    assert copying.select_comparison(db, current)["previous"]["prescription_id"] == second["prescription_id"]
    assert [row["source_id"] for row in sources.for_patient(db, patient)] == [target]
    assert [row["effective_source_id"] for row in sources.previous_for_patient(db, patient)] == [target]
    sources.unmerge(db, original, "別の医院と確認", expected_version=merged["version"], actor=actor)
    assert sources.key_of(db, edited) == sources.key_of(db, current) == original
    assert [row["source_id"] for row in sources.for_patient(db, other)] == [original]
    assert copying.select_comparison(db, current)["previous"]["prescription_id"] == first["prescription_id"]
    assert [row["effective_source_id"] for row in sources.previous_for_patient(db, patient)] == [original, target]
    assert [row["prescription_id"] for row in sources.previous_for_patient(db, patient)] == [
        current["prescription_id"], second["prescription_id"]]


def test_backfill_links_old_prescriptions_and_reads_do_not_change(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor, "合成病院", "内科")
    # simulate a prescription recorded before sources existed
    db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL WHERE prescription_id=?", (rx["prescription_id"],))
    keys_before = sources.key_of(db, prescriptions.prescription(db, rx["prescription_id"]))
    assert keys_before is None
    out = sources.backfill(db, actor=actor)
    assert out["linked"] == 1
    after = prescriptions.prescription(db, rx["prescription_id"])
    assert after["source_id"] is not None
    assert sources.key_of(db, after) == after["source_id"]
    # a second run links nothing new
    assert sources.backfill(db, actor=actor)["linked"] == 0
    # reads for the picker
    assert sources.for_patient(db, patient)[0]["name"] == "合成病院"
    # a source only a voided prescription used is not offered first
    voided = _rx(db, patient, actor, "合成診療所", "")
    assert {row["name"] for row in sources.for_patient(db, patient)} == {"合成病院", "合成診療所"}
    prescriptions.void(db, voided["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
    assert [row["name"] for row in sources.for_patient(db, patient)] == ["合成病院"]
    with pytest.raises(RuntimeError):
        sources.backfill_tx(db, actor=actor)
    with pytest.raises(RuntimeError):
        sources.link_or_create_tx(db, "合成病院")
