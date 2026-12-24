"""Regression tests for v1.5.2 homecare scope, validation and error-code fixes (synthetic only)."""
import pytest

import homecare_api
import homecare_catalog
import homecare_external_visits as external
import homecare_facilities as facilities
import homecare_links as links
import homecare_records as records
import homecare_store
import pharmacy_counting
import pharmacy_prescriptions as prescriptions
from rx_testkit import line as rx_line

REGISTRY = homecare_catalog.registry(["pharmacy"])
ROOMS = [{"project_id": 11, "patient_name": "合成 内", "project_type": "patient"},
         {"project_id": 12, "patient_name": "合成 外", "project_type": "patient"}]


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    inside = records.create(db, "patient", {"name": "合成 内", "phone": "0"},
                            actor=actor, registry=REGISTRY)["patient_id"]
    outside = records.create(db, "patient", {"name": "合成 外", "phone": "0"},
                             actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    yield db, actor, inside, outside
    db.close()


def test_pharmacy_sources_restricted_launch_hides_out_of_scope_sources_and_candidates(world):
    db, actor, inside, outside = world
    prescriptions.create(db, {"patient_id": inside, "issued_on": "2026-11-01",
                              "institution": "合成内側病院", "department": "内科",
                              "lines": [rx_line("合成錠A", days=7)]}, actor=actor)
    prescriptions.create(db, {"patient_id": outside, "issued_on": "2026-11-02",
                              "institution": "合成外側秘密病院", "department": "外科",
                              "lines": [rx_line("合成錠B", days=7)]}, actor=actor)
    prescriptions.create(db, {"patient_id": outside, "issued_on": "2026-11-03",
                              "institution": "医療法人合成外側秘密病院", "department": "外科",
                              "lines": [rx_line("合成錠B", days=7)]}, actor=actor)
    res = homecare_api.read(db, "pharmacy/sources", {}, registry=REGISTRY,
                            allowed={11}, mcs_patients=lambda: ROOMS)
    assert [row["name"] for row in res["items"]] == ["合成内側病院"]
    assert res["candidates"] == []


def test_facility_wide_external_visit_requires_all_active_residents_in_scope(world, monkeypatch):
    db, actor, inside, outside = world
    monkeypatch.setattr(homecare_api.visits, "site_today", lambda: "2026-11-10")
    inside2 = records.create(db, "patient", {"name": "合成 内2", "phone": "0"},
                             actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, inside2, 13, actor=actor)
    rooms = ROOMS + [{"project_id": 13, "patient_name": "合成 内2", "project_type": "patient"}]
    fac_mixed = facilities.create_facility(db, {"name": "合成混在施設", "address": "合成市1"}, actor=actor)["facility_id"]
    fac_in = facilities.create_facility(db, {"name": "合成範囲内施設", "address": "合成市2"}, actor=actor)["facility_id"]
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES(?,?,?)",
               (inside, fac_mixed, "2026-01-01"))
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on,ended_on) VALUES(?,?,?,?)",
               (outside, fac_mixed, "2026-01-01", "2026-11-10"))
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on,ended_on) VALUES(?,?,?,?)",
               (inside2, fac_in, "2026-01-01", "2026-11-11"))
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on) VALUES(?,?,?)",
               (outside, fac_in, "2026-11-11"))
    with homecare_store.transaction(db):
        ext_mixed = external.create_tx(db, {"facility_id": fac_mixed, "kind": "house_call",
                                            "start_date": "2026-11-10"}, actor=actor)
        ext_in = external.create_tx(db, {"facility_id": fac_in, "kind": "house_call",
                                         "start_date": "2026-11-10"}, actor=actor)
    ctx = {"registry": REGISTRY, "allowed": {11, 13}, "mcs_patients": lambda: rooms}
    shared = homecare_api.read(db, "external-visits", {"patient": str(inside)}, **ctx)["items"][0]
    assert shared["from_facility"] and shared["facility_read_only"] is True
    editable = homecare_api.read(db, "external-visits", {"patient": str(inside2)}, **ctx)["items"][0]
    assert editable["from_facility"] and not editable.get("facility_read_only")
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, "external-visit-occurrences", {"id": str(ext_mixed["external_id"])},
                          registry=REGISTRY, allowed={11, 13}, mcs_patients=lambda: rooms)
    assert homecare_api.read(db, "external-visit-occurrences", {"id": str(ext_in["external_id"])},
                             registry=REGISTRY, allowed={11, 13}, mcs_patients=lambda: rooms)["dates"] == ["2026-11-10"]
    created = homecare_api.write(db, "external-visit.create",
                                {"actor": actor, "values": {"facility_id": fac_in, "kind": "house_call",
                                                            "start_date": "2026-11-12"}}, **ctx)["record"]
    changed = homecare_api.write(db, "external-visit.update",
                                {"actor": actor, "id": created["external_id"], "expected_version": 1,
                                 "values": {"note": "更新"}}, **ctx)["record"]
    assert changed["version"] == 2
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.write(db, "external-visit.create",
                           {"actor": actor, "values": {"facility_id": fac_mixed, "kind": "house_call",
                                                       "start_date": "2026-11-11"}},
                           registry=REGISTRY, allowed={11, 13}, mcs_patients=lambda: rooms)
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.write(db, "external-visit.update",
                           {"actor": actor, "id": ext_mixed["external_id"], "expected_version": 1,
                            "values": {"note": "変更"}},
                           registry=REGISTRY, allowed={11, 13}, mcs_patients=lambda: rooms)
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.write(db, "external-visit.update",
                           {"actor": actor, "id": created["external_id"], "expected_version": 2,
                            "values": {"facility_id": fac_mixed}}, **ctx)
    # Once the other resident moves in, an older, editable screen is no longer authority to write.
    monkeypatch.setattr(homecare_api.visits, "site_today", lambda: "2026-11-11")
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.write(db, "external-visit.update",
                           {"actor": actor, "id": created["external_id"], "expected_version": 2,
                            "values": {"active": 0}}, **ctx)


def test_records_ascii_id_bounds_and_month_counts_validation(world):
    db, _actor, inside, _outside = world
    assert not records.calendar_month("٢٠٢٦-٠١")
    with pytest.raises(ValueError, match="bad_request"):
        records.record_id("١")
    with pytest.raises(ValueError, match="bad_request"):
        records.record_id(2**63)
    with pytest.raises(ValueError, match="invalid_fields"):
        pharmacy_counting.month_counts(db, REGISTRY.module("pharmacy"), inside, "2026-99")
    assert {"payload_too_large", "already_provided"} <= homecare_api.ERRORS
    assert {"supply_adjustment_exists", "already_cancelled"} <= REGISTRY.module("pharmacy").errors
