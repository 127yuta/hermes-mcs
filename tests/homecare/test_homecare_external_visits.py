"""他の事業所の訪問の予定 — 完全合成。"""
import pytest

import homecare_catalog
import homecare_external_visits as external
import homecare_records
import homecare_store
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, pid
    db.close()


def test_biweekly_expansion(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = external.create_tx(db, {"patient_id": pid, "kind": "house_call", "rule": "biweekly", "weekday": 2,
                                      "start_date": "2026-01-07", "end_date": "2026-03-31"}, actor=actor)
    dates = external.occurrences(row, horizon_days=120, today="2026-01-01")
    assert dates[0] == "2026-01-07" and dates[1] == "2026-01-21"
    assert len(dates) == 6  # 1/7, 1/21, 2/4, 2/18, 3/4, 3/18
    assert all(d <= "2026-03-31" for d in dates)


def test_single_date_and_target_xor(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = external.create_tx(db, {"patient_id": pid, "kind": "nursing", "start_date": "2026-01-10"}, actor=actor)
    assert external.occurrences(row) == ["2026-01-10"]
    with pytest.raises(Exception):
        with homecare_store.transaction(db):
            external.create_tx(db, {"patient_id": pid, "facility_id": 1, "kind": "nursing",
                                    "start_date": "2026-01-10"}, actor=actor)


def test_facility_rows_default_to_residents_with_individual_exception(world):
    db, actor, pid = world
    import homecare_facilities as facilities
    facility = facilities.create_facility(db, {"name": "合成施設", "address": "合成市1-1"}, actor=actor)
    fid = facility["facility_id"]
    with homecare_store.transaction(db):
        external.create_tx(db, {"facility_id": fid, "kind": "house_call", "rule": "weekly",
                                               "weekday": 4, "start_date": "2026-01-08"}, actor=actor)
    # 入居していない患者には出ない
    assert external.of_patient(db, pid) == []
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES(?,?,?)",
               (pid, fid, "2026-01-01"))
    rows = external.of_patient(db, pid)
    assert len(rows) == 1 and rows[0].get("from_facility") is True
    # 患者個別の行があると施設の行は隠れる
    with homecare_store.transaction(db):
        external.create_tx(db, {"patient_id": pid, "kind": "house_call", "rule": "weekly", "weekday": 4,
                                "start_date": "2026-01-08"}, actor=actor)
    rows = external.of_patient(db, pid)
    assert len(rows) == 1 and not rows[0].get("from_facility")


@pytest.mark.parametrize("invalid,field", [
    ({"start_date": "2026-02-29"}, "start_date"), ({"end_date": "2026-02-31"}, "end_date"),
    ({"start_time": "26:15"}, "start_time"), ({"start_time": "15:00", "end_time": "14:00"}, "end_time"),
    ({"end_time": "15:60"}, "end_time"), ({"rule": "weekly", "weekday": True}, "weekday"),
])
def test_off_schedule_data_is_rejected_before_insert(world, invalid, field):
    db, actor, pid = world
    values = {"patient_id": pid, "kind": "house_call", "start_date": "2026-02-28"}
    with pytest.raises(homecare_records.InvalidFields) as exc, homecare_store.transaction(db):
        external.create_tx(db, {**values, **invalid}, actor=actor)
    assert field in exc.value.fields
    assert not external.of_patient(db, pid)


def test_occurrence_preview_keeps_the_patient_and_month_end(world, monkeypatch):
    db, actor, pid = world
    monkeypatch.setattr(visits, "site_today", lambda: "2028-02-01")
    with homecare_store.transaction(db):
        row = external.create_tx(db, {"patient_id": pid, "kind": "house_call", "start_date": "2028-01-31",
                                      "rule": "monthly", "weekday": 0, "end_date": "2028-04-30"}, actor=actor)
    assert external.preview(db, row, pid)["dates"] == ["2028-02-29", "2028-03-31"]
    assert not external.preview(db, row, pid, day="2028-03-29")["days"]
    assert external.preview(db, row, pid, day="2028-04-30")["dates"] == ["2028-04-30"]
    with pytest.raises(homecare_records.InvalidFields):
        external.preview(db, row, pid, day="2028-02-30")
    with pytest.raises(ValueError, match="not_found"):
        external.preview(db, row, pid + 1)


def test_shared_occurrence_follows_residency_through_the_last_day(world, monkeypatch):
    db, actor, pid = world
    import homecare_facilities as facilities
    fid = facilities.create_facility(db, {"name": "合成施設", "address": "合成市2"}, actor=actor)["facility_id"]
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on,ended_on) VALUES(?,?,?,?)",
               (pid, fid, "2027-02-01", "2027-02-28"))
    with homecare_store.transaction(db):
        row = external.create_tx(db, {"facility_id": fid, "kind": "helper", "start_date": "2027-03-02"}, actor=actor)
    monkeypatch.setattr(visits, "site_today", lambda: "2027-01-31")
    assert not external.of_patient(db, pid)
    monkeypatch.setattr(visits, "site_today", lambda: "2027-02-28")
    shared, = external.of_patient(db, pid)
    assert shared["from_facility"] and shared["facility_name"] == "合成施設"
    with pytest.raises(homecare_records.InvalidFields), homecare_store.transaction(db):
        external.update_tx(db, row["external_id"], {"patient_id": pid, "facility_id": None},
                           expected_version=row["version"], actor=actor, context_patient=pid)
    monkeypatch.setattr(visits, "site_today", lambda: "2027-03-01")
    assert not external.of_patient(db, pid)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"), homecare_store.transaction(db):
        external.update_tx(db, row["external_id"], {"active": 0},
                           expected_version=row["version"], actor=actor, context_patient=pid)
    assert external.get(db, row["external_id"])["active"]


def test_update_keeps_done_visits(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        row = external.create_tx(db, {"patient_id": pid, "kind": "house_call", "start_date": "2026-01-10"}, actor=actor)
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.physician_joint",
                                         "visit_date": "2026-01-10", "status": "done"}, actor=actor)
    with homecare_store.transaction(db):
        external.update_tx(db, row["external_id"], {"start_date": "2026-01-17"},
                           expected_version=row["version"], actor=actor)
    unchanged = db.execute("SELECT visit_date FROM visits WHERE visit_id=?", (visit["visit_id"],)).fetchone()
    assert unchanged["visit_date"] == "2026-01-10"
