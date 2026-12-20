"""在宅業務の内部関数は SQLite の整数範囲を超える ID を入力エラーとして扱う — 完全合成。"""
import pytest

import homecare_conditions
import homecare_facilities
import homecare_links
import homecare_meetings
import homecare_organizations
import homecare_records
import homecare_memos
import homecare_notices
import homecare_scope
import homecare_sessions
import homecare_store
import homecare_suggestions
import homecare_visits
import pharmacy_care_plans
import pharmacy_cooperation
import pharmacy_count_exceptions
import pharmacy_counting
import pharmacy_module
import pharmacy_prescriptions
import pharmacy_records_reports
from homecare_testkit import REGISTRY, connect, first_staff, patient
from rx_testkit import line as rx_line

TOO_LARGE = 2**63


@pytest.fixture
def world(tmp_path):
    db = connect(tmp_path / "homecare.db")
    actor = first_staff(db)["staff_id"]
    patient_id = patient(db, actor)["patient_id"]
    homecare_visits.create(db, REGISTRY, {"patient_id": patient_id, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": "2026-12-10", "start_time": "10:00"}, actor=actor)
    yield db, actor, patient_id
    db.close()


WRITES = {
    "memo": lambda db, actor, pid: homecare_memos.add_tx(db, TOO_LARGE, "合成", actor=actor),
    "notice_unack": lambda db, actor, pid: homecare_notices.unack_tx(db, TOO_LARGE, actor=actor),
    "meeting_organization": lambda db, actor, pid: homecare_meetings.create_tx(
        db, REGISTRY, pid, {"caremanager_organization_id": TOO_LARGE}, actor=actor),
    "link": lambda db, actor, pid: homecare_links.link_tx(db, pid, TOO_LARGE, actor=actor),
    "visit_patient": lambda db, actor, pid: homecare_visits.create_tx(
        db, REGISTRY, {"patient_id": TOO_LARGE, "kind": "pharmacy.home_visit", "visit_date": "2026-12-01"}, actor=actor),
    "visit_staff": lambda db, actor, pid: homecare_visits.create_tx(
        db, REGISTRY, {"patient_id": pid, "staff_id": TOO_LARGE, "kind": "pharmacy.home_visit",
                       "visit_date": "2026-12-01"}, actor=actor),
    "suggestion": lambda db, actor, pid: homecare_suggestions.propose_tx(
        db, "合成", TOO_LARGE, {}, {}, "synthetic-dedupe", actor=actor),
    "prescription": lambda db, actor, pid: pharmacy_prescriptions.create_tx(
        db, {"patient_id": TOO_LARGE, "issued_on": "2026-12-01",
             "lines": [rx_line(days=7, code_system="yj", drug_code="9999999Z1001")]}, actor=actor),
    "care_plan": lambda db, actor, pid: pharmacy_care_plans.create_tx(db, {"patient_id": TOO_LARGE}, actor=actor),
    "count_exception": lambda db, actor, pid: pharmacy_count_exceptions.create_tx(
        db, TOO_LARGE, {"started_on": "2026-12-01"}, actor=actor),
    "visit_record": lambda db, actor, pid: pharmacy_records_reports.create_tx(
        db, {"visit_id": TOO_LARGE, "patient_id": pid}, actor=actor),
    "visit_record_visit_version": lambda db, actor, pid: pharmacy_records_reports.create_tx(
        db, {"visit_id": homecare_visits.for_patient(db, pid)[0]["visit_id"], "patient_id": pid}, actor=actor,
        expected_visit_version=TOO_LARGE),
    "scope_mine": lambda db, actor, pid: homecare_scope.visit_filter(db, "mine", actor=TOO_LARGE),
    "enrollment": lambda db, actor, pid: homecare_sessions.issue_enrollment(db, staff_id=TOO_LARGE),
    "month_counts": lambda db, actor, pid: pharmacy_counting.month_counts(
        db, pharmacy_module.MODULE, TOO_LARGE, "2026-12"),
}


@pytest.mark.parametrize("name", sorted(WRITES))
def test_an_id_beyond_sqlite_range_is_an_input_error_not_an_overflow(world, name):
    db, actor, pid = world
    with pytest.raises(ValueError):
        with homecare_store.transaction(db):
            WRITES[name](db, actor, pid)


def test_lookups_skip_an_id_beyond_sqlite_range(world):
    db, actor, pid = world
    assert homecare_conditions.primary_of(db, [TOO_LARGE]) == {}
    assert homecare_conditions.allergies_of(db, [TOO_LARGE]) == {}
    assert homecare_facilities.residencies_on(db, [TOO_LARGE], "2026-12-01") == {}
    assert pharmacy_cooperation._patient_exists(db, TOO_LARGE) is False


def test_organization_link_rejects_ids_outside_the_sqlite_range(world):
    db, actor, patient_id = world
    for field, value in (("patient_id", TOO_LARGE), ("organization_id", TOO_LARGE), ("contact_id", TOO_LARGE),
                         ("patient_id", 0)):
        values = {"patient_id": patient_id, "organization_id": 1, "relation": "合成", "started_on": "2026-12-01",
                  field: value}
        with pytest.raises(homecare_records.InvalidFields) as rejected:
            with homecare_store.transaction(db):
                homecare_organizations.link_tx(db, values, actor=actor)
        assert field in rejected.value.fields
