"""残薬活用の二重控除、薬の同一性、日数案と確定の分離。"""
import pytest

import homecare_links
import homecare_testkit as kit
import pharmacy_api
import pharmacy_prescriptions as rx
from rx_testkit import historical, line


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "ledger.db")
    actor = kit.first_staff(db)["staff_id"]
    clerk = kit.staff(db, actor)["staff_id"]
    pid = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    drug = line("合成薬A", days=7, amount="2", started_on="2026-12-10")
    record = rx.create(db, {"patient_id": pid, "issued_on": "2026-12-10", "lines": [drug]}, actor=actor)
    saved = pharmacy_api.write(db, "residual.save", {"values": {
        "patient_id": pid, "drug_name": "合成薬A", "quantity": 14, "unit": "錠", "reuse": True,
        "code_system": drug["code_system"], "drug_code": drug["drug_code"]}}, actor=clerk)["record"]
    yield db, actor, clerk, saved, record
    db.close()


def use(db, actor, row, record, op="use", allowed=None, **values):
    body = {"item_key": row["item_key"], "expected_version": row["version"],
            "prescription": record["prescription_id"], **values}
    if op != "cancel-use":
        body["prescription_version"] = record["version"]
    return pharmacy_api.write(db, "residual." + op, body, actor=actor, registry=kit.REGISTRY, allowed=allowed)


@pytest.mark.parametrize("days", [6, 7])
def test_use_once_even_with_two_receipts_and_separate_confirmation(world, days):
    db, actor, clerk, row, record = world
    pid = row["patient_id"]
    rid = record["prescription_id"]
    for channel in ("fax", "original"):
        receipt = pharmacy_api.write(db, "receipt.record", {"values": {
            "patient_id": pid, "channel": channel, "received_at": "2026-12-10T09:00"}}, actor=clerk)["record"]
        pharmacy_api.write(db, "receipt.link", {"id": receipt["receipt_id"], "expected_version": 1,
                                              "prescription": rid}, actor=clerk)
    record = rx.prescription(db, rid)
    changes = db.total_changes
    plan = use(db, actor, row, record, "preview", days=days)["plan"]
    assert plan["suggested_days"] == days and plan["suggested_end"] == f"2026-12-{9 + days}"
    assert db.total_changes == changes
    used = use(db, actor, row, record, used_quantity=2 * days)["record"]
    assert used["remaining"] == 14 - 2 * days
    with pytest.raises(ValueError, match="version_conflict"):
        use(db, actor, row, record, days=days)
    with pytest.raises(ValueError, match="bad_transition"):
        use(db, actor, used, record, used_quantity=1)
    with pytest.raises(ValueError, match="bad_transition"):
        pharmacy_api.write(db, "residual.remove", {"item_key": used["item_key"], "expected_version": used["version"],
                                                  "reason": "合成"}, actor=clerk)
    assert rx.prescription(db, rid) == record
    with pytest.raises(ValueError, match="invalid_fields"):
        use(db, actor, used, record, "cancel-use", reason="")
    reverted = use(db, actor, used, record, "cancel-use", reason="合成の訂正")["record"]
    assert reverted["remaining"] == 14 and reverted["uses"][0]["cancelled_by"] == actor
    corrected = use(db, actor, reverted, record, used_quantity=3)["record"]
    assert corrected["remaining"] == 11 and corrected["uses"][0]["suggested_days"] is None
    with pytest.raises(ValueError, match="pharmacist_required"):
        rx.confirm_periods(db, rid, expected_version=record["version"], actor=clerk, registry=kit.REGISTRY)
    assert rx.confirm_periods(db, rid, expected_version=record["version"], actor=actor,
                              registry=kit.REGISTRY)["period_confirmed_by"] == actor


def test_reject_wrong_scope_drug_version_amount_and_actor(world):
    db, actor, clerk, row, record = world
    with pytest.raises(ValueError, match="pharmacist_required"):
        use(db, clerk, row, record, used_quantity=2)
    with pytest.raises(ValueError, match="project_not_allowed"):
        use(db, actor, row, record, allowed={12}, used_quantity=2)
    with pytest.raises(ValueError, match="version_conflict"):
        use(db, actor, row, {**record, "version": 2}, days=1)
    for amount in (0, -1, 15, True, float("nan")):
        with pytest.raises(ValueError, match="invalid_fields"):
            use(db, actor, row, record, used_quantity=amount)
    foreign = kit.patient(db, actor, name="合成 乙")["patient_id"]
    for patient in (foreign, row["patient_id"]):
        target = historical(db, {"patient_id": patient, "issued_on": "2026-12-11",
                            "lines": [{"drug_name": "合成薬A", "code_system": "synthetic", "drug_code": "B"}]}, actor=actor)
        with pytest.raises(ValueError, match="invalid_fields"):
            use(db, actor, row, target, used_quantity=1)
    disabled = pharmacy_api.write(db, "residual.save", {"item_key": row["item_key"], "expected_version": 1,
                                                       "values": {"reuse": False}}, actor=clerk)["record"]
    with pytest.raises(ValueError, match="bad_transition"):
        use(db, actor, disabled, record, used_quantity=1)


def test_name_fallback_without_daily_quantity_has_no_plan(world):
    db, actor, clerk, row, _ = world
    pid = row["patient_id"]
    old = historical(db, {"patient_id": pid, "issued_on": "2026-12-11", "lines": [{"drug_name": "合成薬B"}]}, actor=actor)
    saved = pharmacy_api.write(db, "residual.save", {"values": {
        "patient_id": pid, "drug_name": "合成薬B", "quantity": 3, "unit": "錠", "reuse": True}}, actor=clerk)["record"]
    with pytest.raises(ValueError, match="invalid_fields"):
        use(db, actor, saved, old, days=1)
    assert use(db, actor, saved, old, used_quantity=1)["record"]["uses"][0]["suggested_days"] is None
