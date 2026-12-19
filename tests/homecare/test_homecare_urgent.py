"""緊急の訪問の人員の提案 — 完全合成。"""
import datetime

import pytest

import homecare_availability
import homecare_catalog
import homecare_records
import homecare_store
import homecare_urgent

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 職員", "qualifications": []}, actor=None, registry=REGISTRY)["staff_id"]
    other = homecare_records.create(db, "staff", {"name": "合成 職員2", "qualifications": []}, actor=actor, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, other, pid
    db.close()


def test_staffing_orders_by_window(world):
    db, actor, other, pid = world
    today = datetime.date.today()
    weekday = str(today.weekday())
    with homecare_store.transaction(db):
        homecare_availability.set_tx(db, actor, {"weekdays": weekday, "start_time": "09:00", "end_time": "18:00", "daily_target": 8},
                                     expected_version=0, actor=actor)
        homecare_availability.set_tx(db, other, {"weekdays": weekday, "start_time": "09:00", "end_time": "18:00", "daily_target": 8},
                                     expected_version=0, actor=actor)
    result = homecare_urgent.staffing(db, REGISTRY, today.isoformat(), 60)
    assert result["proposals"], "稼働中の職員が提案に出る"
    assert all(p["free_from"] for p in result["proposals"])
    ids = [p["staff_id"] for p in result["proposals"]]
    assert actor in ids and other in ids
    # 予定のない読取りなので台帳を書かない
    assert db.execute("SELECT COUNT(*) AS c FROM audit_events").fetchone()["c"] < 20


def test_urgent_search_uses_the_remaining_window(world):
    db, actor, _, _ = world
    monday = "2026-01-12"
    result = homecare_urgent.staffing(db, REGISTRY, monday, 60, not_before="09:30")
    assert next(item for item in result["proposals"] if item["staff_id"] == actor)["free_from"] == "09:30"
    assert not homecare_urgent.staffing(db, REGISTRY, monday, 60, not_before="23:30")["proposals"]
    with pytest.raises(ValueError, match="bad_request"):
        homecare_urgent.staffing(db, REGISTRY, monday, 60, not_before="12:60")


def test_unavailable_staff_not_proposed(world):
    db, actor, other, pid = world
    today = datetime.date.today()
    rest = str((today.weekday() + 1) % 7)
    with homecare_store.transaction(db):
        homecare_availability.set_tx(db, actor, {"weekdays": rest, "start_time": "09:00", "end_time": "18:00", "daily_target": 8},
                                     expected_version=0, actor=actor)
    result = homecare_urgent.staffing(db, REGISTRY, today.isoformat(), 60)
    assert actor not in [p["staff_id"] for p in result["proposals"]]


def test_each_proposal_counts_the_day_load_without_cancelled_visits(world):
    import homecare_visits
    db, actor, other, pid = world
    monday = "2026-01-12"
    for start, status in (("10:00", "planned"), ("11:00", "done"), ("12:00", "cancelled")):
        homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "core.other",
                                              "visit_date": monday, "start_time": start, "status": status}, actor=actor)
    proposals = {item["staff_id"]: item for item in homecare_urgent.staffing(db, REGISTRY, monday, 30)["proposals"]}
    assert (proposals[actor]["name"], proposals[actor]["visits_that_day"]) == ("合成 職員", 2)
    assert (proposals[other]["name"], proposals[other]["visits_that_day"]) == ("合成 職員2", 0)
