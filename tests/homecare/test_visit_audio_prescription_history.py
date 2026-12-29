"""合成の訪問録音を当時の処方行と照合する。照合操作では記録を更新しない。"""
import json

import pytest

import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_change_impact as impact
import pharmacy_prescriptions as prescriptions
import pharmacy_residuals as residuals
import pharmacy_transcript_clinical as clinical
from test_visit_audio_clinical_decisions import DAY, NEXT_DAY, _create_rx, _line, _save_fact, _seed_transcript


def _visit(db, actor, patient, start):
    return homecare_visits.create(
        db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit",
                           "visit_date": DAY, "start_time": start}, actor=actor,
    )


def _read_claim(db, actor, visit, *, before_classifying=None):
    patient, key = visit["patient_id"], visit["visit_id"]
    ctx = {"staff_id": actor, "auth_method": "session"}
    words = "合成薬AA 5mg が残っています。"
    audio_id = _seed_transcript(db, actor, patient, key, words)
    if before_classifying:
        before_classifying()
    fact = _save_fact(db, actor=actor, actor_ctx=ctx, patient=patient, visit=key, visit_version=visit["version"],
                      audio_id=audio_id, body=words)

    def read(rx=None):
        before = db.total_changes
        try:
            return clinical.link_leftover_claim_to_prescription(
                db, patient_id=patient, visit_id=key, fact_id=fact, prescription_id=rx,
                storage_location="居間", actor_context=ctx, allowed=None,
            )
        finally:
            assert db.total_changes == before

    return read


def _unavailable(data):
    assert data["target_status"] == "undetermined"
    assert "edition_unavailable" in data["ambiguity_reasons"]
    assert not data["matched_lines"] and data["carryover_ref"]
    row, = data["prescriptions_at_visit"]
    assert row["edition_status"] == "unavailable" and row["version"] is None
    assert not row["matched_lines"] and not row["institution"] and not row["issued_on"]


def test_two_recordings_keep_their_own_edition_positions_and_saved_residuals(db):
    actor, patient = kit.staff_and_patient(db)
    morning = _visit(db, actor, patient, "09:00")
    current = _create_rx(db, actor, patient, "2026-12-01", [_line("合成薬AA 5mg")])
    key = current["prescription_id"]
    with homecare_store.transaction(db):
        residuals.write_tx(db, "residual.save", {"values": {
            "visit_id": morning["visit_id"], "patient_id": patient, "drug_name": "合成薬AA 5mg",
            "code_system": "mhlw_medicine", "drug_code": "690000001", "quantity": 3, "unit": "錠", "storage": "居間",
        }}, actor=actor)

    def rearrange():
        prescriptions.update(db, key, {
            "lines": [_line("合成薬ZZ 5mg", code="690000006"), _line("合成薬AA 10mg", code="690000002", rp_no=2)],
            "prep_groups": [], "mixes": [],
        }, actor=actor, expected_version=1)

    early = _read_claim(db, actor, morning, before_classifying=rearrange)
    late = _read_claim(db, actor, _visit(db, actor, patient, "16:00"))
    prescriptions.update(db, key, {"institution": "合成改訂医院"}, actor=actor, expected_version=2)
    for read, version, position, name in ((early, 1, 1, "合成薬AA 5mg"), (late, 2, 2, "合成薬AA 10mg")):
        data = read(key)
        assert data == read()
        assert data["prescription_as_of"] == "recording"
        assert data["prescriptions_at_visit"][0]["edition_status"] == "archived"
        line, = data["matched_lines"]
        assert (line["prescription_version"], line["position"], line["drug_name"]) == (version, position, name)
        assert line["institution"] == "合成在宅クリニック"
    assert early()["staff_verified"]["residual_items"][0]["quantity"] == 3
    assert not late()["staff_verified"]["residual_items"]
    assert "strength_unconfirmed" in late()["ambiguity_reasons"]
    assert late()["target_status"] == "undetermined"

    # Two entries for version 2 leave the interval covered by it uncertain. Do not jump from 3 to 1.
    event = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.update' "
                       "AND entity_id=? AND json_extract(after_json,'$.version')=2", (key,)).fetchone()
    with homecare_store.transaction(db):
        homecare_store.audit(db, actor, "pharmacy.prescription.update", key, None, json.loads(event[0]))
    _unavailable(early(key))
    _unavailable(late(key))


def test_saved_positions_with_gaps_do_not_change_the_displayed_order_or_pack_members(db):
    actor, patient = kit.staff_and_patient(db)
    visit = _visit(db, actor, patient, "09:00")
    rx = _create_rx(db, actor, patient, "2026-12-01", [
        _line("合成薬AA 5mg"), _line("合成薬AA 10mg", code="690000002", rp_no=2),
    ], prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [2]}])
    key = rx["prescription_id"]
    with homecare_store.transaction(db):
        for table in ("pharmacy_prescription_lines", "pharmacy_prescription_prep_members"):
            for pos in (2, 1):
                db.execute(f"UPDATE {table} SET position=position+1 WHERE prescription_id=? AND position=?", (key, pos))
    read = _read_claim(db, actor, visit)
    initial = read(key)["matched_lines"]
    assert [line["position"] for line in initial] == [2, 3]
    prescriptions.update(db, key, {"institution": "合成更新医院"}, expected_version=1, actor=actor)
    for lines in (initial, read(key)["matched_lines"]):
        assert [(line["line_no"], line["one_pack"]) for line in lines] == [(1, False), (2, True)]


def test_eligibility_uses_the_issue_date_before_correction(db):
    actor, patient = kit.staff_and_patient(db)
    visit = _visit(db, actor, patient, "09:00")
    original = _create_rx(db, actor, patient, "2026-12-02", [_line("合成薬AA 5mg")],
                          prep_groups=[{"kind": "one_pack", "positions": [1], "group_no": 1}])
    future = _create_rx(db, actor, patient, NEXT_DAY, [_line("合成薬AA 10mg", code="690000002")])
    read = _read_claim(db, actor, visit)
    key = original["prescription_id"]
    prescriptions.update(db, key, {"issued_on": NEXT_DAY}, expected_version=1, actor=actor)
    prescriptions.update(db, future["prescription_id"], {"issued_on": DAY}, expected_version=1, actor=actor)
    assert read() == read(key)
    line, = read()["matched_lines"]
    assert line["prescription_id"] == key and line["issued_on"] == "2026-12-02" and line["one_pack"]
    with pytest.raises(ValueError, match="invalid_fields"):
        read(future["prescription_id"])


def test_unknown_edition_never_exposes_current_drug_or_count(db):
    actor, patient = kit.staff_and_patient(db)
    visit = _visit(db, actor, patient, "09:00")
    first = _create_rx(db, actor, patient, "2026-12-02", [_line("合成薬AA 5mg")])
    key = first["prescription_id"]
    prescriptions.void(db, key, "entry_error", "合成の取消", expected_version=1, actor=actor)
    read = _read_claim(db, actor, visit)
    with pytest.raises(ValueError, match="prescription_voided"):
        read(key)
    prescriptions.restore(db, key, "合成の復帰", expected_version=2, actor=actor)
    _unavailable(read(key))
    added = _create_rx(db, actor, patient, "2026-12-03", [_line("合成薬AA 10mg", code="690000002")])
    _unavailable(read(added["prescription_id"]))
    for when in (None, 0, added["created_at"], added["updated_at"]):
        assert impact.course_at(db, added, when) is None
