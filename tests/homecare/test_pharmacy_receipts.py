"""受取の順序、患者境界、取り消した後の履歴を合成台帳で確かめる。"""
import json

import pytest

import homecare_files
import homecare_links
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_prescriptions as rx
from rx_testkit import line


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "ledger.db")
    actor = kit.first_staff(db)["staff_id"]
    clerk = kit.staff(db, actor)["staff_id"]
    patient, other = [kit.patient(db, actor, name=name)["patient_id"] for name in ("合成 甲", "合成 乙")]
    homecare_links.link(db, patient, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    yield db, clerk, patient, other
    db.close()


def record(db, actor, patient, channel="fax", at="2026-12-10T09:00", **values):
    return pharmacy_api.write(db, "receipt.record", {"values": {
        "patient_id": patient, "channel": channel, "received_at": at, **values}}, actor=actor)["record"]


def change(db, actor, row, op, allowed=None, **body):
    return pharmacy_api.write(db, "receipt." + op, {"id": row["receipt_id"], "expected_version": row["version"],
                                                    **body}, actor=actor, allowed=allowed)["record"]


def prescription(db, actor, patient):
    return rx.create(db, {"patient_id": patient, "issued_on": "2026-12-10",
                          "lines": [line("合成薬A", days=7)]}, actor=actor)["prescription_id"]


@pytest.mark.parametrize("first,second", [("fax", "original"), ("original", "fax")])
@pytest.mark.parametrize("reverse", [True, False])
def test_one_prescription_in_either_order(world, first, second, reverse):
    db, actor, pid, _ = world
    rid = prescription(db, actor, pid)
    a = record(db, actor, pid, first)
    b = record(db, actor, pid, second, "2026-12-10T10:00")
    assert a["residual_instruction"] == ""
    for row in ((b, a) if reverse else (a, b)):
        change(db, actor, row, "link", prescription=rid)
    assert [tuple(row) for row in db.execute("SELECT received_at,version FROM pharmacy_prescriptions")] == [
        ((b if reverse else a)["received_at"], 2)]
    assert not pharmacy_api.read(db, "receipts.pending", {})["items"]
    rx.void(db, rid, "duplicate", "", expected_version=2, actor=actor)
    rows = pharmacy_api.read(db, "receipts", {"patient": pid})["items"]
    assert len(rows) == 2 and all(r["voided_at"] and r["residual_instruction"] == "" for r in rows)


@pytest.mark.parametrize("first,second", [("fax", "original"), ("original", "fax")])
def test_late_accounting_data_preserves_both_receipts_across_retries(world, first, second):
    db, actor, pid, _ = world
    a, b = record(db, actor, pid, first), record(db, actor, pid, second, "2026-12-10T10:00")
    assert len(pharmacy_api.read(db, "receipts.pending", {})["items"]) == 2
    # Synthetic fields available only after accounting. Never treat the arrival as a third receipt.
    late = {"issued_on": "2026-12-10", "prescriber": "合成医", "lines": [line("合成薬A", days=7)]}
    rid = rx.create(db, {"patient_id": pid, **late}, actor=actor)["prescription_id"]
    linked = change(db, actor, a, "link", prescription=rid)
    with pytest.raises(ValueError, match="version_conflict"):
        change(db, actor, a, "link", prescription=rid)
    change(db, actor, b, "link", prescription=rid)
    unlinked = change(db, actor, linked, "unlink", reason="合成の訂正")
    change(db, actor, unlinked, "link", prescription=rid)
    rows = pharmacy_api.read(db, "receipts", {"patient": pid})["items"]
    assert sorted((r["received_at"], r["channel"], r["prescription_id"]) for r in rows) == [
        (a["received_at"], first, rid), (b["received_at"], second, rid)]
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1


def test_scope_patient_and_visit(world):
    db, actor, pid, other = world
    visit = homecare_visits.create(db, kit.REGISTRY, {"kind": "pharmacy.home_visit", "patient_id": pid,
                                   "visit_date": "2026-12-10"}, actor=actor)["visit_id"]
    row = record(db, actor, pid, "visit_family", visit_id=visit)
    assert row["received_by"] == actor and row["visit_id"] == visit
    for patient, vid in [(other, visit), (pid, None)]:
        with pytest.raises(ValueError, match="invalid_fields"):
            record(db, actor, patient, "visit_physician", visit_id=vid)
    foreign = prescription(db, actor, other)
    for allowed, error in [(None, "invalid_fields"), ({11}, "project_not_allowed"), ({12}, "project_not_allowed")]:
        with pytest.raises(ValueError, match=error):
            change(db, actor, row, "link", allowed=allowed, prescription=foreign)
    assert not pharmacy_api.read(db, "receipts.pending", {}, allowed={12})["items"]
    with pytest.raises(ValueError, match="project_not_allowed"):
        pharmacy_api.read(db, "receipts", {"patient": pid}, allowed={12})
    with pytest.raises(ValueError, match="project_not_allowed"):
        pharmacy_api.write(db, "receipt.record", {"values": {"patient_id": other, "visit_id": visit}},
                           actor=actor, allowed={12})


def test_unlink_cancel_and_version(world):
    db, actor, pid, _ = world
    rid = prescription(db, actor, pid)
    row = record(db, actor, pid)
    linked = change(db, actor, row, "link", prescription=rid)
    with pytest.raises(ValueError, match="version_conflict"):
        change(db, actor, row, "cancel", reason="合成理由")
    with pytest.raises(ValueError, match="invalid_fields"):
        change(db, actor, linked, "unlink")
    pending = change(db, actor, linked, "unlink", reason="合成の訂正")
    assert pending["prescription_id"] is None
    assert rx.prescription(db, rid)["received_at"] is None
    rx.void(db, rid, "duplicate", "", expected_version=3, actor=actor)
    with pytest.raises(ValueError, match="prescription_voided"):
        change(db, actor, pending, "link", prescription=rid)
    cancelled = change(db, actor, pending, "cancel", reason="合成の取消")
    with pytest.raises(ValueError, match="already_cancelled"):
        change(db, actor, cancelled, "link", prescription=rid)
    assert not pharmacy_api.read(db, "receipts.pending", {})["items"]
    before, after = db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='pharmacy.receipt.unlink'").fetchone()
    assert json.loads(before)["prescription_id"] == rid and json.loads(after)["reason"] == "合成の訂正"
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.receipt.cancel'").fetchone()[0] == 1


def test_cancelling_reselects_earliest_and_preserves_manual_date(world):
    db, actor, pid, _ = world
    rid = prescription(db, actor, pid)
    rows = [change(db, actor, record(db, actor, pid, at="2026-12-10T" + t), "link", prescription=rid)
            for t in ("12:00", "11:00", "09:00")]
    change(db, actor, rows[0], "cancel", reason="合成の取消")
    assert rx.prescription(db, rid)["received_at"] == rows[2]["received_at"]
    assert len(pharmacy_api.read(db, "receipts.of-prescription", {"patient": pid, "prescription": rid})["items"]) == 3
    db.execute("UPDATE pharmacy_prescriptions SET received_at='2026-12-10T13:00' WHERE prescription_id=?", (rid,))
    change(db, actor, rows[2], "unlink", reason="合成の訂正")
    assert rx.prescription(db, rid)["received_at"] == "2026-12-10T13:00"


def test_instruction_correction_requires_reason_and_version(world):
    db, actor, pid, _ = world
    row = record(db, actor, pid, residual_instruction="none")
    for fields in ({"residual_instruction": "inform"}, {"residual_instruction": "other", "reason": "合成理由"}):
        with pytest.raises(ValueError, match="invalid_fields"):
            change(db, actor, row, "instruction", **fields)
    updated = change(db, actor, row, "instruction", residual_instruction="inquiry", reason="合成理由")
    assert updated["residual_instruction"] == "inquiry"
    with pytest.raises(ValueError, match="version_conflict"):
        change(db, actor, row, "instruction", residual_instruction="inform", reason="合成理由")
    event = db.execute("SELECT before_json FROM audit_events WHERE kind='pharmacy.receipt.instruction'").fetchone()
    assert json.loads(event[0])["residual_instruction"] == "none"


@pytest.mark.parametrize("op", ["unlink", "cancel"])
def test_manual_reception_matching_receipt_is_not_a_copy(world, op):
    db, actor, pid, _ = world
    at = "2026-12-10T10:15"
    saved = rx.create(db, {"patient_id": pid, "issued_on": "2026-12-10", "received_at": at,
                           "lines": [line("合成薬A", days=7)]}, actor=actor)
    rid = saved["prescription_id"]
    linked = change(db, actor, record(db, actor, pid, at=at), "link", prescription=rid)
    change(db, actor, record(db, actor, pid), "link", prescription=rid)
    change(db, actor, linked, op, reason="合成の訂正")
    assert rx.prescription(db, rid) == saved


def test_only_source_reselects_and_transfers_even_at_equal_time(world):
    db, actor, pid, _ = world
    rid = prescription(db, actor, pid)
    rows = [change(db, actor, record(db, actor, pid, at="2026-12-10T" + t), "link", prescription=rid)
            for t in ("10:15", "10:15", "10:15", "11:00")]
    change(db, actor, rows[1], "cancel", reason="合成の取消")
    assert rx.prescription(db, rid)["version"] == 2
    change(db, actor, rows[0], "unlink", reason="合成の訂正")
    assert rx.prescription(db, rid)["received_at"] == rows[2]["received_at"]
    change(db, actor, rows[2], "cancel", reason="合成の取消")
    assert rx.prescription(db, rid)["received_at"] == rows[3]["received_at"]
    change(db, actor, rows[3], "unlink", reason="合成の訂正")
    assert rx.prescription(db, rid)["received_at"] is None


def test_unlink_never_updates_voided_prescription(world):
    db, actor, pid, _ = world
    rid = prescription(db, actor, pid)
    linked = change(db, actor, record(db, actor, pid, residual_instruction="reduce_inform"), "link", prescription=rid)
    assert linked["residual_instruction"] == "reduce_inform"
    rx.void(db, rid, "duplicate", "", expected_version=2, actor=actor)
    voided = rx.prescription(db, rid)
    change(db, actor, linked, "unlink", reason="合成の解除")
    assert rx.prescription(db, rid) == voided


def test_visit_filter_and_file_ownership(world):
    db, actor, pid, other = world
    visit = homecare_visits.create(db, kit.REGISTRY, {"kind": "pharmacy.home_visit", "patient_id": pid,
                                   "visit_date": "2026-12-10"}, actor=actor)["visit_id"]
    ident = homecare_files.add(db, {"patient_id": pid, "kind": "document", "title": "合成書類"},
                               b"%PDF-1.4 synthetic", actor=actor)["file_id"]
    record(db, actor, pid)
    record(db, actor, pid, "visit_family", visit_id=visit, file_id=ident)
    for target in (None, visit):
        pharmacy_api.write(db, "inquiry.save", {"values": {"patient_id": pid, "kind": "proposal", "category": "other",
                           "content": "合成の提案", "visit_id": target}}, actor=actor)
    for op in ("receipts", "inquiries"):
        rows = pharmacy_api.read(db, op, {"patient": pid, "visit": visit})["items"]
        assert len(rows) == 1 and rows[0]["visit_id"] == visit
        assert not pharmacy_api.read(db, op, {"patient": other, "visit": visit})["items"]
    with pytest.raises(ValueError, match="invalid_fields"):
        record(db, actor, other, file_id=ident)
    homecare_files.withdraw(db, ident, actor=actor)
    with pytest.raises(ValueError, match="invalid_fields"):
        record(db, actor, pid, file_id=ident)
