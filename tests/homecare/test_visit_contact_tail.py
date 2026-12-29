"""訪問版が変わらない連絡の競合を、予定中の各訪問に結んだ最後の連絡で確かめる。"""
from contextlib import contextmanager

from contact_topic_testkit import Calls
import homecare_api
import homecare_contacts
import homecare_facilities as facilities
from homecare_records import InvalidFields
import homecare_rounds as rounds
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits as visits


@contextmanager
def _unchanged(db, error=Conflict):
    def counts():
        return tuple(db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in (
            "contact_logs", "contact_log_visits", "audit_events"))
    before = counts()
    try:
        yield
    except error:
        assert counts() == before
    else:
        raise AssertionError("表示した連絡と異なる続きは残せません")


def _call(c, staff, minute, result, **target):
    return c.write("visit-contact.record", actor=staff, session=dict(c.session, staff_id=staff), **target, values={
        "recipient_kind": "organization", "recipient_id": c.office, "channel": "phone", "direction": "out",
        "result": result, "decision": "undecided" if result == "reached" else "",
        "contacted_at": f"2026-12-20T09:{minute:02d}"})


def test_stale_previsit_callback_never_attaches_to_a_newer_contact(db):
    c = Calls(db)
    other = kit.staff(db, c.actor)["staff_id"]
    visit = visits.create(db, kit.REGISTRY, dict(patient_id=c.patient, staff_id=c.actor, kind="pharmacy.home_visit",
                          visit_date="2026-12-28", start_time="10:00"), actor=c.actor)
    ident = visit["visit_id"]
    target = dict(visit=ident, expected_version=visit["version"])
    empty = {str(ident): 0}
    first = _call(c, c.actor, 1, "callback", **target, expected_contacts=empty)
    shown = {str(ident): first["call_id"]}
    with _unchanged(db):
        _call(c, c.actor, 2, "callback", **target, expected_contacts=empty)
    newer = _call(c, other, 2, "reached", **target, expected_contacts=shown)
    assert newer["visits"][0]["version"] == visit["version"]
    assert newer["visits"][0]["contact"]["last_id"] == newer["call_id"]
    with _unchanged(db):
        _call(c, c.actor, 3, "callback", **target, expected_contacts=shown)
    for malformed in (None, {}, {str(ident): True}, {str(ident): -1}, {str(ident): newer["call_id"], "99": 0}):
        with _unchanged(db, InvalidFields):
            _call(c, c.actor, 3, "callback", **target, expected_contacts=malformed)
    with _unchanged(db, ValueError):
        _call(c, c.actor, 3, "callback", **target, expected_contacts=shown, allowed={12})
    current = {str(ident): newer["call_id"]}
    _call(c, c.actor, 4, "callback", **target, expected_contacts=current)
    _call(c, c.actor, 5, "reached", **target)  # Existing clients can still use the visit-only contract.
    assert db.execute("SELECT COUNT(DISTINCT thread_id),COUNT(*) FROM contact_logs").fetchone()[:] == (1, 4)


def test_one_changed_call_rejects_the_round_before_any_resident_is_updated(db):
    c = Calls(db)
    day = "2026-12-28"
    facility = facilities.create_facility(db, {"name": "合成施設"}, actor=c.actor)["facility_id"]
    desk = facilities.create_contact(db, {"facility_id": facility, "name": "合成 窓口", "role": "看護", "phone": "003"},
                                     actor=c.actor)
    for person in (c.patient, c.other):
        facilities.start_residency(db, {"patient_id": person, "facility_id": facility, "started_on": "2026-01-01"},
                                   actor=c.actor)
    rounds.create(db, kit.REGISTRY, dict(facility_id=facility, round_date=day, staff_id=c.actor, start_time="14:00",
                                        kind="pharmacy.home_visit"), actor=c.actor)
    row, = rounds.for_day(db, day)
    last = max(row["visits"], key=lambda v: v["visit_id"])
    expected = {str(v["visit_id"]): 0 for v in row["visits"]}
    body = dict(actor=c.actor, round=row["round_id"], expected_version=row["version"], expected_digest=row["visits_digest"],
                expected_contacts=expected, values=dict(recipient_kind="facility", recipient_id=desk["contact_id"],
                channel="phone", direction="out", result="reached", decision="confirmed", contacted_at="2026-12-20T09:30"))
    called = _call(c, c.actor, 5, "callback", visit=last["visit_id"], expected_version=last["version"])

    def save():
        return homecare_api.write(db, "visit-contact.record", body, registry=kit.REGISTRY,
                                  allowed=None, actor_context=c.session)
    with _unchanged(db):
        save()
    assert rounds.for_day(db, day)[0]["visits_digest"] == row["visits_digest"]
    expected[str(last["visit_id"])] = called["call_id"]
    assert len(save()["record"]["visits"]) == 2
    assert all(v["state"] == "confirmed" for v in homecare_contacts.visit_contacts(db, list(map(int, expected))).values())
