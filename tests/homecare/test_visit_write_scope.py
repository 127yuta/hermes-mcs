"""A restricted launch neither creates nor changes a visit of a patient outside its scope — fully synthetic."""
import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = "2026-06-10"


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    patients = {}
    for key, project in (("inside", 11), ("outside", 12)):
        patients[key] = records.create(db, "patient", {"name": f"合成 {key}", "phone": "000", "address": "合成市1-1"},
                                       actor=actor, registry=REGISTRY)["patient_id"]
        links.link(db, patients[key], project, actor=actor)
    yield db, actor, patients
    db.close()


def _write(world, op, body, allowed={11}):
    db, actor, _patients = world
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed)


def _values(pid):
    return {"patient_id": pid, "kind": "pharmacy.home_visit", "visit_date": DAY, "start_time": "10:00"}


def test_visit_writes_follow_the_launch_scope(world):
    db, actor, patients = world
    for extra in ({}, {"request_key": "synthetic-request-key"}):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(world, "visit.create", {"values": _values(patients["outside"]), **extra})
    assert not db.execute("SELECT 1 FROM visits").fetchone()
    kept = visits.create(db, REGISTRY, _values(patients["outside"]), actor=actor)
    edit = {"id": kept["visit_id"], "expected_version": kept["version"], "values": {"start_time": "11:00"}}
    for visit_id in (kept["visit_id"], str(kept["visit_id"])):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(world, "visit.update", {**edit, "id": visit_id})
    assert visits.visit(db, kept["visit_id"]) == kept
    assert _write(world, "visit.update", edit, allowed=None)["record"]["start_time"] == "11:00"


def test_a_stale_day_token_saves_nothing_inside_the_scope(world):
    db, _actor, patients = world
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(world, "visit.create", {"values": _values(patients["inside"]), "expected_day_token": "stale"})
    assert not db.execute("SELECT 1 FROM visits").fetchone()
    made = _write(world, "visit.create", {"values": _values(patients["inside"])})["record"]
    edit = {"id": made["visit_id"], "expected_version": made["version"], "values": {"start_time": "11:00"}}
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(world, "visit.update", {**edit, "expected_day_token": "stale"})
    assert visits.visit(db, made["visit_id"])["start_time"] == "10:00"
    assert _write(world, "visit.update", edit)["record"]["start_time"] == "11:00"
