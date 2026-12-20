"""Dosing periods: the end-date calculation, pharmacist confirmation, and the missing-start read."""
import pytest

import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_api
import pharmacy_prescriptions as prescriptions
from rx_testkit import historical, line

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _staff(db, qualifications=("pharmacy.pharmacist",), name="合成 薬剤師"):
    return records.create(db, "staff", {"name": name, "qualifications": list(qualifications)},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor):
    return records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]


def test_the_period_end_calculation():
    # the first day is the start itself: start + days - 1
    assert prescriptions.period_end("2026-01-04", 14) == "2026-01-17"
    assert prescriptions.period_end("2026-01-30", 7) == "2026-02-05"  # across a month
    assert prescriptions.period_end("2024-02-28", 2) == "2024-02-29"  # leap day
    assert prescriptions.period_end("2026-01-04", 1) == "2026-01-04"
    assert prescriptions.period_end("", 14) is None and prescriptions.period_end("2026-01-04", None) is None
    assert prescriptions.period_end("2026-01-04", 0) is None


def test_confirmations_are_pharmacist_only_and_edits_drop_them(db):
    pharmacist = _staff(db)
    clerk = records.create(db, "staff", {"name": "合成 事務", "qualifications": []}, actor=pharmacist, registry=REGISTRY)["staff_id"]
    patient = _patient(db, pharmacist)
    rx = prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-20",
                                   "lines": [line("合成錠", days=14, started_on="2026-11-21")]}, actor=pharmacist)
    assert rx["period_confirmed_at"] is None
    # office staff cannot confirm
    with pytest.raises(ValueError, match="pharmacist_required"):
        prescriptions.confirm_periods(db, rx["prescription_id"], expected_version=1, actor=clerk, registry=REGISTRY)
    # the version the pharmacist looked at is required and must still be current
    with pytest.raises(records.InvalidFields) as refused:
        prescriptions.confirm_periods(db, rx["prescription_id"], expected_version=None, actor=pharmacist, registry=REGISTRY)
    assert refused.value.fields == ["expected_version"]
    edited = prescriptions.update(db, rx["prescription_id"], {"note": "見た後の編集"}, expected_version=1, actor=clerk)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        prescriptions.confirm_periods(db, rx["prescription_id"], expected_version=1, actor=pharmacist, registry=REGISTRY)
    confirmed = prescriptions.confirm_periods(db, rx["prescription_id"], expected_version=edited["version"],
                                              actor=pharmacist, registry=REGISTRY)
    assert confirmed["period_confirmed_by"] == pharmacist and confirmed["period_confirmed_at"]
    assert confirmed["version"] == edited["version"] + 1
    # editing a note keeps the confirmation
    kept = prescriptions.update(db, rx["prescription_id"], {"note": "合成メモ"}, expected_version=confirmed["version"],
                                actor=pharmacist)
    assert kept["period_confirmed_by"] == pharmacist
    # editing a line's dates or days drops it
    dropped = prescriptions.update(db, rx["prescription_id"],
                                   {"lines": [line("合成錠", days=7, started_on="2026-11-21")],
                                    "prep_groups": [], "mixes": []},
                                   expected_version=kept["version"], actor=pharmacist)
    assert dropped["period_confirmed_by"] is None and dropped["period_confirmed_at"] is None
    # a voided prescription cannot be confirmed
    prescriptions.void(db, rx["prescription_id"], "entry_error", "", expected_version=dropped["version"], actor=pharmacist)
    with pytest.raises(ValueError, match="prescription_voided"):
        prescriptions.confirm_periods(db, rx["prescription_id"], expected_version=dropped["version"] + 1,
                                      actor=pharmacist, registry=REGISTRY)
    with pytest.raises(RuntimeError, match="prescription write outside transaction"):
        prescriptions.confirm_periods_tx(db, rx["prescription_id"], expected_version=dropped["version"] + 1,
                                         actor=pharmacist, registry=REGISTRY)


def test_a_line_without_a_start_cannot_be_confirmed(db):
    pharmacist = _staff(db)
    patient = _patient(db, pharmacist)
    rx = prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-20",
                                   "lines": [line("合成錠A", days=14, started_on="2026-11-21"),
                                             line("合成錠B", 2, days=14)]}, actor=pharmacist)
    with pytest.raises(records.InvalidFields) as refused:
        pharmacy_api.write(db, "prescription.confirm-periods", {"id": rx["prescription_id"], "expected_version": 1},
                           actor=pharmacist, registry=REGISTRY)
    assert refused.value.fields == ["lines.2.started_on"]
    assert prescriptions.prescription(db, rx["prescription_id"])["period_confirmed_by"] is None


def test_changing_an_interval_or_alternate_day_instruction_requires_a_new_confirmation(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    drug = line(days=7, started_on="2026-11-21", interval_days=2)
    made = prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-20", "lines": [drug]}, actor=actor)
    key = made["prescription_id"]
    for interval, supplemental in ((None, ""), (None, "奇数日"), (None, "偶数日"), (3, "")):
        checked = prescriptions.confirm_periods(db, key, expected_version=made["version"], actor=actor, registry=REGISTRY)
        unchanged = prescriptions.update(db, key, {"note": "合成メモ"}, expected_version=checked["version"], actor=actor)
        assert unchanged["period_confirmed_at"] == checked["period_confirmed_at"]
        drug["interval_days"] = interval
        drug["direction"]["supplements"] = [{"kind": "3", "text": supplemental}] if supplemental else []
        made = prescriptions.update(db, key, {"lines": [drug], "prep_groups": [], "mixes": []},
                                    expected_version=unchanged["version"], actor=actor)
        assert made["period_confirmed_by"] is None and made["period_confirmed_at"] is None


def test_the_missing_start_and_period_end_reads(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    missing = prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-20", "lines": [line("合成錠A", days=14)]},
                                   actor=actor)
    prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-21",
                                        "lines": [line("合成錠B", days=14, started_on="2026-11-21")]}, actor=actor)
    rows = pharmacy_api.read(db, "missing-starts", {})["items"]
    assert [row["prescription_id"] for row in rows] == [missing["prescription_id"]]
    assert pharmacy_api.read(db, "period-end", {"started_on": "2026-01-04", "days": "14"})["ended_on"] == "2026-01-17"
    assert pharmacy_api.read(db, "period-end", {"started_on": "", "days": "14"})["ended_on"] is None
    # voided prescriptions drop out of the missing-start read
    prescriptions.void(db, missing["prescription_id"], "duplicate", "", expected_version=1, actor=actor)
    assert pharmacy_api.read(db, "missing-starts", {})["items"] == []


def test_office_lists_say_when_they_are_cut(db, monkeypatch):
    actor = _staff(db)
    patient = _patient(db, actor)
    monkeypatch.setattr(pharmacy_api, "OFFICE_LIST_LIMIT", 2)
    # 未分類行の一覧は、電子式導入前の記録で検証する。
    values = {"patient_id": patient, "institution": "合成医院", "lines": [{"drug_name": "合成錠"}]}
    made = [historical(db, {**values, "issued_on": f"2026-11-0{day}"}, actor=actor) for day in (1, 2)]
    for route in ("missing-starts", "usage-review"):
        reply = pharmacy_api.read(db, route, {})
        assert reply["truncated"] is False and len(reply["items"]) == 2
        assert reply["items"][0]["name"] == "合成 花子" and reply["items"][0]["institution"] == "合成医院"
        assert [row["issued_on"] for row in reply["items"]] == ["2026-11-02", "2026-11-01"]
    made.append(historical(db, {**values, "issued_on": "2026-11-03"}, actor=actor))
    for route in ("missing-starts", "usage-review"):
        reply = pharmacy_api.read(db, route, {})
        assert reply["truncated"] is True and reply["limit"] == 2
        assert [row["prescription_id"] for row in reply["items"]] == [made[2]["prescription_id"], made[1]["prescription_id"]]


@pytest.mark.parametrize("route,params", [
    ("holiday-prep", {"start": "2026-02-29", "end": "2026-03-02"}),
    ("holiday-prep", {"start": "2026-03-02", "end": "2026-03-01"}),
    ("staff-week-counts", {"week": "2026-02-29"}),
    ("staff-week-counts", {"week": "9999-12-31"}),
])
def test_invalid_report_period_is_not_an_empty_report(db, route, params):
    with pytest.raises(ValueError, match="bad_request"):
        pharmacy_api.read(db, route, params)


def test_unrepresentable_end_is_not_suggested(db):
    for start, days in [("9999-12-31", "2"), ("2026-02-29", "1"), ("2026-01-01", "999999999999")]:
        assert pharmacy_api.read(db, "period-end", {"started_on": start, "days": days})["ended_on"] is None
