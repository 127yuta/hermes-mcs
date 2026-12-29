"""訪問前の連絡を患者の履歴上限とは別に特定し、同じ連絡の続きを記録する。"""
from unittest import TestCase

from contact_topic_testkit import Calls
import homecare_api
import homecare_contacts as contacts
import homecare_facilities as facilities
import homecare_rounds as rounds
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits as visits


def _read(c, patient, **params):
    return homecare_api.read(c.db, "patient-contacts", dict(patient=patient, **params), registry=kit.REGISTRY, allowed={11})


def _record(c, target, expected, **fields):
    values = dict(recipient_kind="organization", recipient_id=c.office, channel="phone", direction="out",
                  result="reached", decision="undecided", contacted_at="2026-12-20T09:00")
    return c.write("visit-contact.record", **target, expected_contacts=expected, values={**values, **fields})


def _tail(c, patient, visit, expected):
    for _ in range(contacts.THREADS_SHOWN):
        c.start(patient=patient)
    before = c.db.total_changes
    ordinary = _read(c, patient)
    assert ordinary["omitted"] == 1 and len(ordinary["items"]) == 50
    assert all(item["open"] and not item.get("of_visit") for item in ordinary["items"])
    queries = []
    c.db.set_trace_callback(queries.append)
    try:
        result = _read(c, patient, visit=str(visit))
    finally:
        c.db.set_trace_callback(None)
    thread, = result["items"]
    assert thread["of_visit"] and thread["last_id"] == expected and not result["omitted"]
    assert thread["rows"][0]["visit_id"] == visit
    assert sum("FROM contact_logs WHERE patient_id=" in sql for sql in queries) == 1
    assert c.db.total_changes == before
    return {str(visit): thread["last_id"]}


def test_single_visit_outside_the_ordinary_thread_limit(db):
    c = Calls(db)
    v = visits.create(db, kit.REGISTRY, dict(patient_id=c.patient, staff_id=c.actor, kind="pharmacy.home_visit",
                      visit_date="2026-12-28", start_time="10:00"), actor=c.actor)
    ident = v["visit_id"]
    target = dict(visit=ident, expected_version=v["version"])
    saved = _record(c, target, {str(ident): 0})
    expected = _tail(c, c.patient, ident, saved["call_id"])
    _record(c, target, expected)
    with TestCase().assertRaises(Conflict):
        _record(c, target, expected)
    with TestCase().assertRaisesRegex(ValueError, "project_not_allowed"):
        _read(c, c.other, visit=ident)
    assert not _read(c, c.patient, visit=ident + 100)["items"]


def test_round_representative_outside_the_ordinary_thread_limit(db):
    c = Calls(db)
    facility = facilities.create_facility(db, {"name": "合成施設"}, actor=c.actor)["facility_id"]
    desk = facilities.create_contact(db, dict(facility_id=facility, name="合成 窓口", role="看護", phone="003"),
                                     actor=c.actor)
    for patient in (c.patient, c.other):
        facilities.start_residency(db, dict(patient_id=patient, facility_id=facility, started_on="2026-01-01"), actor=c.actor)
    day = "2026-12-28"
    rounds.create(db, kit.REGISTRY, dict(facility_id=facility, round_date=day, staff_id=c.actor, start_time="14:00",
                                        kind="pharmacy.home_visit"), actor=c.actor)
    row, = rounds.for_day(db, day)
    target = dict(round=row["round_id"], expected_version=row["version"], expected_digest=row["visits_digest"])
    where = dict(recipient_kind="facility", recipient_id=desk["contact_id"])
    expected = {str(v["visit_id"]): 0 for v in row["visits"]}
    _record(c, target, expected, **where)
    tails = contacts.visit_contacts(db, [v["visit_id"] for v in row["visits"]])
    first = next(v["visit_id"] for v in row["visits"] if v["patient_id"] == c.patient)
    expected = {str(ident): v["last_id"] for ident, v in tails.items()}
    expected.update(_tail(c, c.patient, first, expected[str(first)]))
    other = next(ident for ident in tails if ident != first)
    assert not _read(c, c.patient, visit=other)["items"]
    assert len(_record(c, target, expected, **where)["visits"]) == 2
    with TestCase().assertRaises(Conflict):
        _record(c, target, expected, **where)
