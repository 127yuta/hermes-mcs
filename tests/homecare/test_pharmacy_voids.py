"""Prescription voids: rows stay with their reason, calculations drop them, restores need a note."""
import json

import pytest

import homecare_api
import homecare_catalog
import homecare_conditions
import homecare_records as records
import homecare_store
import pharmacy_api
from rx_testkit import line as rx_line
import pharmacy_prescriptions as prescriptions

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _staff(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor):
    return records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]


def _rx(db, patient, actor, issued_on="2026-11-20"):
    return prescriptions.create(db, {"patient_id": patient, "issued_on": issued_on,
                                     "lines": [rx_line("合成錠A", days=7)]}, actor=actor)


def test_a_void_keeps_the_row_drops_the_calculations_and_restores(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    first = _rx(db, patient, actor, "2026-10-01")
    latest = _rx(db, patient, actor, "2026-11-20")
    # the visit sheet reads the newest effective prescription
    assert pharmacy_api.sheet(db, patient)["prescriptions"][0]["prescription_id"] == latest["prescription_id"]
    # voiding keeps the row with its reason and actor, and the sheet falls back to the previous effective one
    voided = prescriptions.void(db, latest["prescription_id"], "reissued", "出し直し",
                                superseded_by=None, expected_version=1, actor=actor)
    assert voided["void_kind"] == "reissued" and voided["voided_by"] == actor and voided["version"] == 2
    assert [row["prescription_id"] for row in prescriptions.effective_for_patient(db, patient)] == [first["prescription_id"]]
    assert pharmacy_api.sheet(db, patient)["prescriptions"][0]["prescription_id"] == first["prescription_id"]
    # the history still returns it
    assert len(prescriptions.for_patient(db, patient)) == 2
    # a voided prescription is not edited and not voided twice
    with pytest.raises(ValueError, match="prescription_voided"):
        prescriptions.update(db, latest["prescription_id"], {"note": "x"}, expected_version=2, actor=actor)
    with pytest.raises(ValueError, match="prescription_voided"):
        prescriptions.void(db, latest["prescription_id"], "other", "x", expected_version=2, actor=actor)
    # restoring needs a note; afterwards the prescription counts again
    with pytest.raises(records.InvalidFields):
        prescriptions.restore(db, latest["prescription_id"], "", expected_version=2, actor=actor)
    restored = prescriptions.restore(db, latest["prescription_id"], "取り違えで取消しすぎた", expected_version=2, actor=actor)
    assert restored["voided_at"] is None and restored["void_kind"] is None and restored["version"] == 3
    assert pharmacy_api.sheet(db, patient)["prescriptions"][0]["prescription_id"] == latest["prescription_id"]
    # restoring a prescription that is not voided says exactly that
    with pytest.raises(ValueError, match="not_voided"):
        prescriptions.restore(db, latest["prescription_id"], "もう一度", expected_version=3, actor=actor)
    kinds = [row["kind"] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.prescription.%'")]
    assert "pharmacy.prescription.void" in kinds and "pharmacy.prescription.restore" in kinds


def test_restore_reason_is_audited_separately_from_the_prescription_note(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    created = pharmacy_api.write(db, "prescription.create", {"values": {
        "patient_id": patient, "issued_on": "2026-11-20", "note": "合成の処方メモ", "lines": [rx_line("合成錠", days=7)]}},
        actor=actor, registry=REGISTRY)["record"]
    target = {"id": created["prescription_id"]}
    pharmacy_api.write(db, "prescription.void", {**target, "expected_version": 1, "kind": "other", "note": "合成の取消理由"},
                       actor=actor, registry=REGISTRY)
    restored = pharmacy_api.write(db, "prescription.restore", {**target, "expected_version": 2, "note": "  合成の復元理由  "},
                                  actor=actor, registry=REGISTRY)["record"]
    assert restored["note"] == created["note"] and "reason" not in restored
    assert prescriptions.for_patient(db, patient) == [restored]
    event = db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='pharmacy.prescription.restore' "
                       "AND entity_id=?", (target["id"],)).fetchone()
    assert json.loads(event["before_json"])["void_note"] == "合成の取消理由"
    assert json.loads(event["after_json"]) == {**restored, "reason": "合成の復元理由"}


@pytest.mark.parametrize(("op", "params"), [
    ("update", {"values": {"note": "合成の訂正"}}),
    ("void", {"kind": "entry_error"}),
    ("restore", {"note": "合成の復元理由"}),
    ("confirm-periods", {}),
])
def test_existing_prescription_checks_reviewed_patient_and_version(db, op, params):
    actor = _staff(db)
    patient = _patient(db, actor)
    other = _patient(db, actor)

    def target(pid):
        made = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-11-20",
                                         "lines": [rx_line("合成錠", days=7, started_on="2026-11-21")]}, actor=actor)
        if op == "restore":
            return prescriptions.void(db, made["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
        return made

    current, wrong = target(patient), target(other)
    review = {**params, "id": current["prescription_id"], "expected_version": current["version"],
              "expected_patient_id": patient, "expected_patient_version": 1}

    def submit(**changes):
        return pharmacy_api.write(db, "prescription." + op, {**review, **changes}, actor=actor, registry=REGISTRY)["record"]

    for change in ({"id": wrong["prescription_id"]}, {"expected_patient_id": True},
                   {"expected_patient_version": True}, {"expected_version": 0}):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            submit(**change)
    records.update(db, "patient", patient, {"name": "合成 改名"}, expected_version=1, actor=actor, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        submit()
    assert prescriptions.for_patient(db, patient) == [current]
    assert prescriptions.for_patient(db, other) == [wrong]
    assert submit(expected_patient_version=2)["version"] == current["version"] + 1


@pytest.mark.parametrize("op", ["create", "update", "confirm-periods"])
def test_prescription_checks_allergies_seen_on_patient_screen(db, op):
    actor = _staff(db)
    patient = _patient(db, actor)
    values = {"patient_id": patient, "issued_on": "2026-11-20",
              "lines": [rx_line("合成錠", days=7, started_on="2026-11-21")]}
    if op == "create":
        body = {"values": values, "confirm_periods": True}
    else:
        current = prescriptions.create(db, values, actor=actor)
        body = {"id": current["prescription_id"], "expected_version": current["version"]}
        if op == "update":
            body["values"] = {"note": "合成の訂正"}

    def digest(pid):
        row = homecare_api.read(db, "patient", {"patient": str(pid)}, registry=REGISTRY, mcs_patients=list)["patient"]
        return row["allergies_digest"]

    def submit(review):
        return pharmacy_api.write(db, "prescription." + op, {**body, "expected_patient_version": 1,
                                  "expected_allergies_digest": review}, actor=actor, registry=REGISTRY)["record"]

    before = prescriptions.for_patient(db, patient)
    other = digest(_patient(db, actor))
    empty = digest(patient)
    assert empty != other
    for invalid in (other, None):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            submit(invalid)
    homecare_conditions.record_none(db, patient, "side_effect", "2026-11-19", actor=actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        submit(empty)
    checked = digest(patient)
    homecare_conditions.create_allergy(db, patient, {"kind": "allergy", "cause": "合成錠", "source": "other"}, actor=actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        submit(checked)
    assert prescriptions.for_patient(db, patient) == before
    assert submit(digest(patient))["version"] == 2


def test_the_void_input_checks(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    rx = _rx(db, patient, actor)
    other_patient_rx = _rx(db, _patient(db, actor), actor)
    for kind in ("unknown", [], {}):
        with pytest.raises(records.InvalidFields) as exc:
            prescriptions.void(db, rx["prescription_id"], kind, "", expected_version=1, actor=actor)
        assert exc.value.fields == ["kind"]
    # `other` always carries its reason
    with pytest.raises(records.InvalidFields):
        prescriptions.void(db, rx["prescription_id"], "other", "", expected_version=1, actor=actor)
    # superseded_by is the same patient's effective prescription only
    with pytest.raises(records.InvalidFields):
        prescriptions.void(db, rx["prescription_id"], "reissued", "", superseded_by=other_patient_rx["prescription_id"],
                           expected_version=1, actor=actor)
    with pytest.raises(records.InvalidFields):
        prescriptions.void(db, rx["prescription_id"], "reissued", "", superseded_by=rx["prescription_id"],
                           expected_version=1, actor=actor)
    # a reissue chain: the replacement of the same patient is accepted
    replacement = _rx(db, patient, actor, "2026-11-25")
    voided = prescriptions.void(db, rx["prescription_id"], "reissued", "", superseded_by=replacement["prescription_id"],
                                expected_version=1, actor=actor)
    assert voided["superseded_by"] == replacement["prescription_id"]
    # version conflicts surface rather than losing input
    with pytest.raises(homecare_store.Conflict):
        prescriptions.void(db, replacement["prescription_id"], "entry_error", "", expected_version=9, actor=actor)
    # inner writes need a transaction
    with pytest.raises(RuntimeError):
        prescriptions.void_tx(db, replacement["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
    with pytest.raises(RuntimeError):
        prescriptions.restore_tx(db, rx["prescription_id"], "x", expected_version=2, actor=actor)


def test_a_voided_prescription_is_reported_before_a_stale_version(db):
    actor = _staff(db)
    rx = _rx(db, _patient(db, actor), actor)
    prescriptions.void(db, rx["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
    # Whatever version the screen held, the answer is to restore first, not to reload.
    for stale in (1, 3):
        for call in (
                lambda: prescriptions.update(db, rx["prescription_id"], {"note": "x"}, expected_version=stale, actor=actor),
                lambda: prescriptions.void(db, rx["prescription_id"], "entry_error", "", expected_version=stale,
                                           actor=actor),
                lambda: prescriptions.confirm_periods(db, rx["prescription_id"], expected_version=stale, actor=actor,
                                                      registry=REGISTRY)):
            with pytest.raises(ValueError, match="prescription_voided"):
                call()
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        prescriptions.restore(db, rx["prescription_id"], "合成", expected_version=1, actor=actor)
    assert prescriptions.prescription(db, rx["prescription_id"])["version"] == 2
