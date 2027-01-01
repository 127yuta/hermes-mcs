"""算定要件の確認の補助 — 完全合成。点数計算・算定の可否は出さない。"""
import hashlib

import pytest

import homecare_catalog
import homecare_records
import homecare_store
import homecare_visits as visits
import pharmacy_care_plans
import pharmacy_requirements as requirements

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    actor = homecare_records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0",
                                                  "address": "合成市合成町1-2-3"}, actor=actor, registry=REGISTRY)["patient_id"]
    return db, actor, pid


def _done_visit(db, actor, pid, day, kind="pharmacy.home_visit"):
    created = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "visit_date": day, "kind": kind}, actor=actor)
    visits.update(db, REGISTRY, created["visit_id"], {"status": "done"},
                  expected_version=created["version"], actor=actor)


def test_contact_plan_only_records_the_date(world):
    db, actor, pid = world
    with homecare_store.transaction(db):
        pharmacy_care_plans.create_tx(db, {"patient_id": pid, "emergency_doc_on": "2026-01-12"}, actor=actor)
    before = db.total_changes
    doc = requirements.contact_document_status(db, REGISTRY, pid)
    assert (doc["patient_id"], doc["source"], doc["delivered_on"]) == (pid, "care_plan", "2026-01-12")
    assert not any(doc[k] for k in ("method", "method_label", "recipient", "delivered_version", "delivery_id"))
    assert db.total_changes == before


def test_monthly_count_over_limit_without_exception(world):
    db, actor, pid = world
    for day in ("2026-01-05", "2026-01-08", "2026-01-12", "2026-01-15", "2026-01-19"):
        _done_visit(db, actor, pid, day)
    result = requirements.check(db, REGISTRY, pid, "2026-01")
    assert result["monthly_count"] == 5
    assert "pharmacy.home_visit" in result["monthly_kinds"] and "pharmacy.delivery" not in result["monthly_kinds"]
    codes = [item["code"] for item in result["items"]]
    assert "monthly_over" in codes and "over_without_reason" in codes
    assert result["note"]


@pytest.mark.parametrize("month, week, count", [
    ("2026-02", "2026-02-01", 1), ("2026-01", "2025-12-28", 2), ("0001-01", "0001-01-01", 0)])  # 初日が日曜・木曜・下限
def test_staff_week_is_the_sunday_week_holding_the_first_of_the_month(world, month, week, count):
    db, actor, pid = world
    for day in ("2025-12-28", "2026-01-03", "2026-01-04", "2026-01-31", "2026-02-07"):
        _done_visit(db, actor, pid, day)
    staff_week = requirements.check(db, REGISTRY, pid, month)["staff_week"]
    assert (staff_week["week_start"], staff_week["per_staff"].get(actor, 0)) == (week, count)


def test_invalid_month_is_a_field_error(world):
    db, actor, pid = world
    for month in ("", "0000-01", "2026-13"):
        with pytest.raises(homecare_records.InvalidFields):
            requirements.check(db, REGISTRY, pid, month)


def test_exception_raises_limit(world):
    db, actor, pid = world
    import pharmacy_count_exceptions as exceptions
    with homecare_store.transaction(db):
        exceptions.create_tx(db, pid, {"started_on": "2026-01-01", "ended_on": "", "note": "合成の事情"}, actor=actor)
    for day in ("2026-01-05", "2026-01-08", "2026-01-12", "2026-01-15", "2026-01-19"):
        _done_visit(db, actor, pid, day)
    result = requirements.check(db, REGISTRY, pid, "2026-01")
    codes = [item["code"] for item in result["items"]]
    assert "monthly_over" not in codes and "over_without_reason" not in codes
    assert result["has_count_exception"] is True


def test_building_candidates_normalization_and_confirmation(world):
    db, actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 患者2", "phone": "0",
                                                    "address": "合成市合成町１−２−３ 101号室"},
                                    actor=actor, registry=REGISTRY)["patient_id"]
    different = homecare_records.create(db, "patient", {"name": "合成 患者3", "phone": "0",
                                                        "address": "合成市別町4-5-6"},
                                        actor=actor, registry=REGISTRY)["patient_id"]
    candidates = requirements.building_candidates(db, pid)
    ids = [c["patient_id"] for c in candidates]
    assert other in ids and different not in ids
    assert candidates[0]["confirmed"] is None
    with homecare_store.transaction(db):
        requirements.confirm_building_tx(db, pid, other, True, "", actor=actor)
    candidates = requirements.building_candidates(db, pid)
    assert candidates[0]["confirmed"] is True
    result = requirements.check(db, REGISTRY, pid, "2026-01")
    assert "building_unconfirmed" not in [i["code"] for i in result["items"]]


def test_reviewed_building_pair_checks_both_patient_versions_and_latest_answer(world):
    db, actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0",
                                                    "address": "合成市合成町1-2-3 201号室"},
                                    actor=actor, registry=REGISTRY)["patient_id"]
    pair = requirements.building_pair(db, other, pid)

    def confirm(reviewed):
        with homecare_store.transaction(db):
            requirements.confirm_building_tx(db, other, pid, False, "合成の理由", actor=actor,
                                             expected_version=reviewed["version"],
                                             expected_patient_versions=[reviewed[key]["version"] for key in ("patient", "other")])

    assert pair["version"] == 0 and pair["patient"]["patient_id"] == other and pair["other"]["patient_id"] == pid
    confirm(pair)
    assert requirements.building_candidates(db, pid)[0]["confirmed"] is False
    with pytest.raises(homecare_store.Conflict):
        confirm(pair)
    pair = requirements.building_pair(db, other, pid)
    assert pair["note"] == "合成の理由"
    homecare_records.update(db, "patient", pid, {"name": "合成の訂正"},
                            expected_version=pair["other"]["version"], actor=actor, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict):
        confirm(pair)
    pair = requirements.building_pair(db, other, pid)
    homecare_records.update(db, "patient", other, {"address": "合成市別町"},
                            expected_version=pair["patient"]["version"], actor=actor, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict):
        confirm(pair)
    assert not requirements.building_candidates(db, pid)


def _office(db, actor, lat, lon, version):
    import homecare_settings as settings
    with homecare_store.transaction(db):
        settings.update_tx(db, REGISTRY, actor,
                           [{"key": f"core.office.{key}", "value": value, "expected_version": version}
                            for key, value in (("lat", lat), ("lon", lon))], reason="合成", admin=True, resident=True)


def test_distance_and_unknown(world):
    db, actor, pid = world
    result = requirements.check(db, REGISTRY, pid, "2026-01")
    assert result["distance_status"] == "unknown" and result["distance_km"] is None
    # 合成の位置を直接登録（外部サービスは使わない）
    address = homecare_records.get(db, "patient", pid)["address"]
    db.execute("INSERT INTO patient_locations(patient_id,address_sha256,lon,lat,located_at) VALUES(?,?,?,?,?)",
               (pid, hashlib.sha256(address.encode()).hexdigest(), 135.0, 34.0, 0.0))
    _office(db, actor, 34.01, 135.01, 0)
    near = requirements.check(db, REGISTRY, pid, "2026-01")
    assert near["distance_status"] == "within" and near["distance_km"] < 2
    _office(db, actor, 35.6, 139.7, 1)
    far = requirements.check(db, REGISTRY, pid, "2026-01")
    assert far["distance_status"] == "over"
    assert "distance_over" in [i["code"] for i in far["items"]]
    homecare_records.update(db, "patient", pid, {"address": "合成市別町"}, expected_version=1,
                            actor=actor, registry=REGISTRY)
    moved = requirements.check(db, REGISTRY, pid, "2026-01")
    assert moved["distance_status"] == "unknown" and moved["distance_km"] is None
    assert "distance_over" not in [i["code"] for i in moved["items"]]


def test_filing_states(world):
    db, actor, pid = world
    result = requirements.check(db, REGISTRY, pid, "2026-01")
    assert result["filing"]["filed"] is False
    assert "filing_missing" in [i["code"] for i in result["items"]]
    import homecare_settings as settings
    with homecare_store.transaction(db):
        settings.update_tx(db, REGISTRY, actor,
                           [{"key": "pharmacy.filing.filed", "value": True, "expected_version": 0},
                            {"key": "pharmacy.filing.filed_on", "value": "2025-12-01", "expected_version": 0}],
                           reason="合成", admin=True, resident=True)
    result = requirements.check(db, REGISTRY, pid, "2026-01")
    assert result["filing"]["filed"] is True and result["filing"]["needs_review"] is True


def test_invalid_office_cannot_report_within_range(world):
    db, _, pid = world
    address = homecare_records.get(db, "patient", pid)["address"]
    db.execute("INSERT INTO patient_locations(patient_id,address_sha256,lon,lat,located_at) VALUES(?,?,?,?,?)",
               (pid, hashlib.sha256(address.encode()).hexdigest(), 135.0, 34.0, 0.0))
    assert requirements.distance_km(db, pid, (float("nan"), 135.0)) is None


def test_only_the_saved_office_position_measures_the_distance(world):
    import pharmacy_api
    db, actor, pid = world
    address = homecare_records.get(db, "patient", pid)["address"]
    db.execute("INSERT INTO patient_locations(patient_id,address_sha256,lon,lat,located_at) VALUES(?,?,?,?,?)",
               (pid, hashlib.sha256(address.encode()).hexdigest(), 135.0, 34.0, 0.0))
    _office(db, actor, 34.01, 135.01, 0)
    # A position in the query is never used, so an old page cannot move the pharmacy.
    params = {"patient": pid, "month": "2026-01", "office_lat": 0, "office_lon": 0}
    result = pharmacy_api.read(db, "requirements", params, registry=REGISTRY)
    assert result["requirements"]["distance_status"] == "within"
