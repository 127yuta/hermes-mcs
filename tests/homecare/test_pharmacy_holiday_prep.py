"""休みの前のまとめ: 期間に見込み日が来る患者だけが出る — 完全合成。"""
import pytest

import homecare_catalog
import homecare_records
import homecare_store
import pharmacy_holiday_prep as prep
import pharmacy_prescriptions as prescriptions

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    other = homecare_records.create(db, "patient", {"name": "別の 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, pid, other
    db.close()


def _prescription(db, actor, pid, issued_on, days):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                                     "department": "", "prescriber": "合成医", "note": "",
                                     "lines": [{"drug_name": "合成薬", "code_system": "", "drug_code": "",
                                                "dose": "", "usage": "", "days": days, "started_on": issued_on,
                                                "ended_on": "", "timings": []}]}, actor=actor)


def test_only_patients_due_in_period(world):
    db, actor, pid, other = world
    _prescription(db, actor, pid, "2026-12-01", 28)   # 見込み 2026-12-29 → 年末年始に当たる
    _prescription(db, actor, other, "2026-12-01", 7)  # 見込み 2026-12-08 → 当たらない
    result = prep.due_during(db, "2026-12-28", "2027-01-04")
    ids = [row["patient_id"] for row in result["patients"]]
    assert pid in ids and other not in ids


def test_uncomputable_patients_are_returned_apart_not_dropped(world):
    db, actor, pid, other = world
    # 日数のない処方だけの患者は見込み日を計算できない。処方のない患者は数えない。
    prescriptions.create(db, {"patient_id": other, "issued_on": "2026-12-01", "lines": [{"drug_name": "合成薬"}]}, actor=actor)
    homecare_records.create(db, "patient", {"name": "処方なし 患者", "phone": "0"}, actor=actor, registry=REGISTRY)
    result = prep.due_during(db, "2026-12-28", "2027-01-04")
    assert result["patients"] == []
    assert result["uncomputable"] == [{"patient_id": other, "name": "別の 患者"}]
    _prescription(db, actor, pid, "2026-12-01", 28)
    result = prep.due_during(db, "2026-12-28", "2027-01-04")
    assert [row["patient_id"] for row in result["patients"]] == [pid]
    assert [row["patient_id"] for row in result["uncomputable"]] == [other]


def test_overdue_lists_patients_past_their_expected_day_oldest_first(world):
    db, actor, pid, other = world
    third = homecare_records.create(db, "patient", {"name": "三人目 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    _prescription(db, actor, pid, "2026-12-01", 7)     # 見込み 2026-12-08
    _prescription(db, actor, other, "2026-11-01", 14)  # 見込み 2026-11-15
    _prescription(db, actor, third, "2026-12-10", 14)  # 見込み 2026-12-24 → まだ来ない
    result = prep.overdue(db, "2026-12-19")
    assert [(row["patient_id"], row["days_past"]) for row in result["patients"]] == [(other, 34), (pid, 11)]
    assert result["patients"][0]["name"] == "別の 患者"
    # 見込み日当日は「過ぎた」に入らない
    assert [row["patient_id"] for row in prep.overdue(db, "2026-11-15")["patients"]] == []


def test_overdue_route_uses_the_site_day(world, monkeypatch):
    import homecare_visits
    import pharmacy_api
    db, actor, pid, _ = world
    _prescription(db, actor, pid, "2026-12-01", 7)
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-19")
    reply = pharmacy_api.read(db, "expected-overdue", {})["overdue"]
    assert reply["today"] == "2026-12-19"
    assert [row["patient_id"] for row in reply["patients"]] == [pid]
