"""Visits and staff commitments other than visits, read together as one day's schedule."""
from __future__ import annotations

import datetime
from functools import cached_property
import hashlib
import itertools
import json
import time
from typing import NamedTuple

import homecare_absences
import homecare_availability
import homecare_constraints as constraints
import homecare_facilities as facilities
import homecare_links as links
import homecare_locations
import homecare_preferences
import homecare_records as records
from homecare_records import clock_minutes as _minutes_of
import homecare_series
import homecare_settings
import homecare_slot_travel
import homecare_store
import homecare_visits

FIELDS = ("staff_id", "kind", "event_date", "start_time", "end_time", "all_day", "title", "note")


def event(db, event_id):
    row = db.execute("SELECT e.*, s.name AS staff_name FROM staff_events e JOIN staff s USING(staff_id) "
                     "WHERE event_id=?", (event_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _clean(db, registry, values, *, held_kind=None, held_staff=None):
    bad = records.unknown_fields(values, FIELDS)
    row = {"title": records.text_field(values, bad, "title", 100, required=True),
           "note": records.text_field(values, bad, "note", 500)}
    try:
        row["staff_id"] = records.record_id(values.get("staff_id"))
    except ValueError:
        bad.append("staff_id")
        row["staff_id"] = None
    row["kind"] = values.get("kind")
    if not isinstance(row["kind"], str) or row["kind"] not in registry.event_kinds and row["kind"] != held_kind:
        bad.append("kind")
    row["event_date"] = values.get("event_date")
    if not records.calendar_date(row["event_date"]):
        bad.append("event_date")
    row["all_day"] = bool(values.get("all_day"))
    for field in ("start_time", "end_time"):
        row[field] = values.get(field) or None
        if row[field] is not None and not records.clock_time(row[field]):
            bad.append(field)
    # Two well-formed times whose end comes before the start describe an event running past midnight.
    crosses_midnight = (not row["all_day"] and "start_time" not in bad and "end_time" not in bad
                        and row["start_time"] is not None and row["end_time"] is not None
                        and row["end_time"] < row["start_time"])
    if row["all_day"]:
        if row["start_time"] is not None or row["end_time"] is not None:
            bad.extend(("start_time", "end_time"))
    elif row["start_time"] is None or row["end_time"] is None or row["end_time"] <= row["start_time"]:
        bad.extend(("start_time", "end_time"))
    if row["staff_id"] is not None and db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND (active=1 OR staff_id=?)",
            (row["staff_id"], held_staff)).fetchone() is None:
        bad.append("staff_id")
    if bad:
        if crosses_midnight and set(bad) == {"start_time", "end_time"}:
            raise _crosses_midnight()
        raise records.InvalidFields(bad)
    return row


def _crosses_midnight():
    """One row holds one day: an event past midnight is entered as two rows, up to 23:59 and from 00:00 next day."""
    refused = ValueError("event_crosses_midnight")
    refused.fields = ["end_time", "start_time"]
    return refused


def create_tx(db, registry, values, *, actor):
    """The checked staff-event creation inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("staff event write outside transaction")
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    records.require_actor(db, actor)
    row = _clean(db, registry, values)
    now = time.time()
    # SQLite can reuse the largest deleted rowid, and new events all start at version 1.
    # Include the indexed, append-only deletion history so a stale edit cannot target another event.
    event_id = db.execute(
        f"INSERT INTO staff_events(event_id,{','.join(row)},created_at,updated_at) "
        "SELECT 1 + max(coalesce((SELECT max(event_id) FROM staff_events), 0), "
        "coalesce((SELECT max(entity_id) FROM audit_events WHERE kind='staff_event.delete'), 0)), "
        f"{','.join('?' * len(row))},?,?", (*row.values(), now, now)).lastrowid
    created = event(db, event_id)
    homecare_store.audit(db, actor, "staff_event.create", event_id, None, created)
    return created


def create(db, registry, values, *, actor):
    with homecare_store.transaction(db):
        return create_tx(db, registry, values, actor=actor)


def update_tx(db, registry, event_id, values, *, expected_version, actor):
    """The checked staff-event update inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("staff event write outside transaction")
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise records.InvalidFields(["values"])
    records.require_actor(db, actor)
    before = event(db, event_id)
    if before["version"] != expected_version:
        raise homecare_store.Conflict("version_conflict")
    row = _clean(db, registry, {field: before[field] for field in FIELDS} | values,
                 held_kind=before["kind"], held_staff=before["staff_id"])
    db.execute(f"UPDATE staff_events SET {','.join(f'{field}=?' for field in row)},version=version+1,updated_at=? "
               "WHERE event_id=? AND version=?", (*row.values(), time.time(), event_id, expected_version))
    after = event(db, event_id)
    homecare_store.audit(db, actor, "staff_event.update", event_id, before, after)
    return after


def update(db, registry, event_id, values, *, expected_version, actor):
    with homecare_store.transaction(db):
        return update_tx(db, registry, event_id, values, expected_version=expected_version, actor=actor)


def delete(db, event_id, *, expected_version, actor):
    """Remove a wrongly entered staff event at the version the caller saw; the audit keeps what it held."""
    if type(expected_version) is not int:
        raise records.InvalidFields(["expected_version"])
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        before = event(db, event_id)
        if before["version"] != expected_version:
            raise homecare_store.Conflict("version_conflict")
        db.execute("DELETE FROM staff_events WHERE event_id=? AND version=?", (event_id, expected_version))
        homecare_store.audit(db, actor, "staff_event.delete", event_id, before, None)
    return before


def events_for_day(db, day):
    """One day's staff events: all-day ones first, then by start time (the day screen sorts the same way)."""
    return [dict(row) for row in db.execute(
        "SELECT e.*, s.name AS staff_name FROM staff_events e JOIN staff s USING(staff_id) "
        "WHERE event_date=? ORDER BY all_day DESC,start_time,event_id", (day,))]


def visits_for_day(db, day):
    """One day's visits in time order, each with the kind of the patient's absence that day, if any."""
    return homecare_absences.mark_visits(db, day, homecare_visits.for_day(db, day))


def for_day(db, day):
    """Visits and staff events of one day; the screen merges them with the day's rounds by time."""
    return {"visits": visits_for_day(db, day), "events": events_for_day(db, day)}


def weekday_set(text):
    """The numbers of a stored weekday list; nothing registered is an empty set."""
    return frozenset(int(day) for day in (text or "").split(",") if day)


def wish(preference):
    """A patient's stored preferences as the constraint check reads them."""
    start, end = preference["preferred_start"], preference["preferred_end"]
    return constraints.Wish(weekday_set(preference["preferred_weekdays"]),
                            _minutes_of(start) * 60 if start else None, _minutes_of(end) * 60 if end else None)


def _previous_or_first(day):
    date = datetime.date.fromisoformat(day)
    return (date - datetime.timedelta(days=1)).isoformat() if date > datetime.date.min else day


def _daily_spans(day, begin, end):
    """Half-open blocks for the starting day and any portion carried over to the next morning."""
    yield day, begin, min(end, 1440)
    if end > 1440 and day < datetime.date.max.isoformat():
        following = datetime.date.fromisoformat(day) + datetime.timedelta(days=1)
        yield following.isoformat(), 0, min(end - 1440, 1440)


def _event_span(event):
    if event["all_day"]:
        return 0, 1440
    return _minutes_of(event["start_time"]), _minutes_of(event["end_time"])


def _blocks(event, begin, end):
    start, finish = _event_span(event)
    return begin < finish and start < end


def visit_conflicts(db, registry, staff_id, day, start_time, minutes, *, events_by_staff_day=None):
    """Blocking staff events that overlap a planned visit; untimed visits conflict with any blocking event that day."""
    if staff_id is None:
        return []
    start = _minutes_of(start_time) if start_time else 0
    finish = start + minutes if start_time else 1440
    conflicts = []
    for date, begin, end in _daily_spans(day, start, finish):
        if events_by_staff_day is None:
            rows = db.execute("SELECT * FROM staff_events WHERE staff_id=? AND event_date=? ORDER BY all_day DESC,start_time,event_id",
                              (staff_id, date))
        else:
            rows = events_by_staff_day.get((staff_id, date), ())
        conflicts.extend(dict(row) for row in rows if row["kind"] in registry.unavailable_events and _blocks(row, begin, end))
    return conflicts


def event_warnings(db, registry, visit, *, check_visits=False):
    """Conflicts with staff events, meetings and optionally other visits. These never refuse a write.

    Everyone who goes is checked by the same rules. A companion's warning has a code of its own and names the person."""
    if visit["status"] != "planned":
        return []
    warnings = _person_warnings(db, registry, visit, check_visits)
    for person in visit.get("companions", ()):
        who, own = f"同行の職員（{person['name']}）", {**visit, "staff_id": person["staff_id"]}
        for row in _person_warnings(db, registry, own, check_visits, prefix="companion", who=who):
            if "event_id" in row:  # a screen words only the event of the visit's own staff member itself
                row["label"] = f"{who}の予定「{row['title']}」（{row['label']}）と重なります"
            warnings.append({**row, "staff_id": person["staff_id"]})
    return warnings


def _person_warnings(db, registry, visit, check_visits, *, prefix="staff", who="担当職員"):
    """The conflicts of the one staff member in ``visit``."""
    if visit["staff_id"] is None:
        return []
    staff, day, start = visit["staff_id"], visit["visit_date"], visit["start_time"]
    minutes, busy = _stop_calendar(db, visit, check_visits) if start else (None, [])
    if minutes == 0:  # A round without any remaining planned visits.
        return []
    warnings = [{"code": f"{prefix}_unavailable", "event_id": row["event_id"], "kind": row["kind"],
                 "label": registry.event_kinds.get(row["kind"], row["kind"]), "title": row["title"],
                 **({"event_date": row["event_date"]} if row["event_date"] != day else {})}
                for row in visit_conflicts(db, registry, staff, day, start, minutes)]
    if start and meeting_conflicts(db, staff, day, start, minutes):
        warnings.append({"code": f"{prefix}_meeting_overlap", "label": f"{who}の会議と重なります"})
    if busy:
        begin = _minutes_of(start)
        if any(begin < end and other < begin + minutes for other, end in busy):
            # A booking may be outside the launch scope. Never describe the other patient or the booked time.
            warnings.append({"code": f"{prefix}_visit_overlap", "label": f"{who}の別の訪問と重なります"})
    return warnings


def travel_warning(db, registry, visit, *, position_patient_ids=None):
    """A non-blocking warning when saved positions prove that travel cannot fit an exact manual time.

    Unknown positions and unknown working hours produce no warning: they never count as zero travel.
    The result carries neither coordinates nor another patient's identity."""
    staff_id, day, start_time = visit.get("staff_id"), visit.get("visit_date"), visit.get("start_time")
    if staff_id is None or not day or not start_time:
        return []
    hours = homecare_availability.working_hours(db, [staff_id], ()).get(staff_id)
    if hours is None or datetime.date.fromisoformat(day).weekday() not in weekday_set(hours["weekdays"]):
        return []
    start_min = _minutes_of(start_time)
    end_min = start_min + separate_minutes(db, visit, day).value
    if end_min > 1440:
        return []
    if visit.get("kind") in registry.manual_destinations or visit.get("kind") in registry.remote_visit_kinds:
        return []
    positions = _positions_on(db, day, patient_ids=position_patient_ids)
    patient_point = positions.get(visit.get("patient_id"))
    if patient_point is None:
        return []
    details = _fixed_detail_calendar(db, registry, [staff_id], day, day, include_done=True,
                                     moving_visit=visit.get("visit_id")).get((staff_id, day), [])
    fit = homecare_slot_travel.slot_travel_fit(
        start_min, end_min, details, positions, _travel_coefficient(db, registry),
        patient_point=patient_point, office_point=_office_point(db, registry),
        work_start=_minutes_of(hours["start_time"]), work_end=_minutes_of(hours["end_time"]))
    sides = []
    if fit["before_ok"] is False:
        sides.append("前の予定または出発")
    if fit["after_ok"] is False:
        sides.append("次の固定予定または帰着")
    if not sides:
        return []
    return [{"code": "staff_travel_tight",
             "label": "保存済みの位置から直線で見積もると、" + "と".join(sides) + "までの移動が入りません",
             "basis": "straight_line_estimate"}]


def planned_visit_warnings(db, registry, visit, *, preview_separate=False, position_patient_ids=None):
    """Give every planner the same non-blocking notices about staff, workload and patient preferences."""
    return (event_warnings(db, registry, visit, check_visits=True)
            + homecare_availability.warnings_for_visit(db, visit, preview_separate=preview_separate)
            + homecare_preferences.warnings_for_visit(db, visit)
            + travel_warning(db, registry, visit, position_patient_ids=position_patient_ids))


def event_conflicts(db, registry, event_row, *, patients=None):
    """The staff member's planned visits that a blocking event overlaps: the same rule as visit_conflicts, reversed."""
    if event_row["kind"] not in registry.unavailable_events:
        return []
    staff, day = event_row["staff_id"], event_row["event_date"]
    # The whole stop occupies the staff member, even if the caller sees only some residents.
    since = _previous_or_first(day)
    overlaps, rules = set(), VisitRules(db)
    for (_, date), timed in _booking_days(db, [staff], since, day):
        for start, finish, group in timed_stops(timed, rules):
            if any(d == day and _blocks(event_row, begin, end) for d, begin, end in _daily_spans(date, start, finish)):
                overlaps.update(row["visit_id"] for row in group)
    scope, args = links.patients_clause(patients, "v.patient_id")
    rows = db.execute("SELECT v.visit_id,v.kind,v.visit_date,v.start_time,v.planned_minutes,p.name AS patient_name "
                      f"FROM {homecare_visits.STAFF_VISITS} v JOIN patients p USING(patient_id) "
                      "WHERE v.staff_id=? AND v.visit_date BETWEEN ? AND ? AND v.status='planned' " + scope +
                      " ORDER BY v.visit_date,v.start_time IS NULL,v.start_time,v.visit_id", (staff, since, day, *args))
    return [dict(row) for row in rows if row["visit_id"] in overlaps or (row["visit_date"] == day and not row["start_time"])]


DEFAULT_VISIT_MINUTES = 60
MAX_VISIT_MINUTES = 600


def check_minutes(minutes):
    if type(minutes) is not int or not 1 <= minutes <= MAX_VISIT_MINUTES:
        raise ValueError("bad_request")
    return minutes


class Minutes(NamedTuple):
    """Minutes and where they come from: individual, office, or provisional while the office has set none."""
    value: int
    source: str

    def public(self):
        return {"minutes": self.value, "source": self.source}


PROVISIONAL = Minutes(DEFAULT_VISIT_MINUTES, "provisional")


class StopMinutes(NamedTuple):
    """Each visit's share of one stop, in order. ``repeated``: someone has several visits counted as one person."""
    shares: tuple
    source: str
    repeated: bool = False

    @property
    def total(self):
        return sum(self.shares)


def stop_minutes(rows, fixed=None, per_person=None, *, default=PROVISIONAL):
    """Time on site for the visits of one stop. The guide is never inferred from actuals.

    A visit's own minutes always count. With both facility values, the others take ``fixed`` once plus
    ``per_person`` for each patient not yet counted, whatever the order: someone with their own minutes
    is already counted. One value alone counts as unset, and each visit takes ``default``."""
    formula = fixed is not None and per_person is not None
    if formula:
        check_minutes(fixed)
        check_minutes(per_person)
    people = {row["patient_id"] for row in rows if row.get("planned_minutes")}
    shares, source, setup, repeated = [], "individual", fixed, False
    for row in rows:
        own = row.get("planned_minutes")
        if own:
            shares.append(own)
        elif not formula:
            shares.append(default.value)
            source = default.source
        elif row["patient_id"] in people:
            shares.append(0)
            source, repeated = "facility", True
        else:
            shares.append(setup + per_person)
            people.add(row["patient_id"])
            source, setup = "facility", 0
    return StopMinutes(tuple(shares), source, repeated)


class VisitRules:
    """The office's minutes for visits entered without their own, read once and only when one needs them."""

    def __init__(self, db):
        self._db = db

    def _setting(self, name):
        return homecare_settings.stored_value(self._db, homecare_settings.CORE_SCHEMA, "core.schedule." + name)

    @cached_property
    def default(self):
        minutes = self._setting("default_visit_minutes")
        return PROVISIONAL if minutes is None else Minutes(minutes, "office")

    @cached_property
    def facility(self):
        return self._setting("facility_fixed_minutes"), self._setting("facility_person_minutes")

    def inputs(self):
        """Every value a plan depends on, to detect a change of the settings before it is applied."""
        return [*self.default, *self.facility]

    def stop(self, rows, at_facility):
        if all(row.get("planned_minutes") for row in rows):
            return stop_minutes(rows)
        return stop_minutes(rows, *(self.facility if at_facility else ()), default=self.default)


def requested_minutes(db, minutes=None):
    """The checked minutes of a new visit, or the office's default when the caller names none."""
    return VisitRules(db).default if minutes is None else Minutes(check_minutes(minutes), "individual")


def stop_key(visit, facility_id):
    """One staff member on one day. A round or simultaneous visits to one facility share a stop."""
    if visit["round_id"]:
        return "round", visit["round_id"], visit["start_time"]
    if facility_id:
        return "site", facility_id, visit["start_time"]
    return "visit", visit["visit_id"]


def _at_facility(row):
    return bool(row["round_id"] or row["facility_id"])


def timed_stops(rows, rules):
    """Ordered stop intervals for a day's timed visits. Driving is shared; ``rules`` give the time on site."""
    groups = {}
    for row in rows:
        groups.setdefault(stop_key(row, row["facility_id"]), []).append(row)
    for group in groups.values():
        start = _minutes_of(group[0]["start_time"])
        yield start, start + rules.stop(group, _at_facility(group[0])).total, group


def _timed_bookings(db, staff_ids, day, *, include_done=False, at=None, through=None):
    """Read staff bookings without patient names for the calendar, routing and conflict checks."""
    marks, params = homecare_store.in_values(staff_ids)
    rows = db.execute(
        "SELECT v.staff_id,v.visit_id,v.patient_id,v.visit_date,v.kind,v.status,p.status AS patient_status,v.start_time,v.planned_minutes,v.round_id,"
        "r.facility_id,v.actual_start_time,v.actual_end_time,v.actual_end_next_day "
        f"FROM {homecare_visits.STAFF_VISITS} v JOIN patients p USING(patient_id) "
        "LEFT JOIN patient_residencies r ON r.patient_id=v.patient_id AND " + facilities.RESIDENT_ON_VISIT +
        f" WHERE v.staff_id IN ({marks}) AND v.visit_date BETWEEN ? AND ? AND ((v.status='planned' AND v.start_time IS NOT NULL)"
        " OR (? AND v.status='done' AND (v.start_time IS NOT NULL OR v.actual_start_time IS NOT NULL)))"
        " AND (? IS NULL OR v.start_time=?) ORDER BY v.visit_date,v.staff_id,v.start_time,v.visit_id",
        (*params, day, through or day, include_done, at, at))
    return (dict(row) for row in rows)


def _booking_days(db, staff_ids, first, last, *, include_done=False):
    rows = _timed_bookings(db, staff_ids, first, through=last, include_done=include_done)
    return itertools.groupby(rows, key=lambda row: (row["staff_id"], row["visit_date"]))


def _facility_on(db, patient_id, day):
    stay = facilities.residencies_on(db, [patient_id], day).get(patient_id)
    return stay["facility_id"] if stay else None


def separate_minutes(db, visit, day):
    """The minutes of one visit as a stop of its own on ``day``, away from its round or shared time."""
    stop = VisitRules(db).stop([visit], _facility_on(db, visit["patient_id"], day) is not None)
    return Minutes(stop.total, stop.source)


def _stop_calendar(db, visit, check_visits):
    """Separate a proposed stop from the rest of the calendar. A round header adds no time of its own."""
    day, staff = visit["visit_date"], visit["staff_id"]
    facility_id = None if visit["round_id"] else _facility_on(db, visit["patient_id"], day)
    key = stop_key(visit, facility_id)
    rules, members = VisitRules(db), [visit] if "visit_id" in visit else []

    def part_of_stop(row):
        if row["visit_id"] == visit.get("visit_id"):
            return True
        if row["status"] == "planned" and stop_key(row, row["facility_id"]) == key:
            members.append(row)
            return True
        return False

    def total():
        return rules.stop(members, bool(visit["round_id"] or facility_id)).total

    if not check_visits:
        if visit["round_id"] or facility_id:
            for row in _timed_bookings(db, [staff], day, at=visit["start_time"]):
                part_of_stop(row)
        return total(), []
    moving = visit.get("visit_id")
    busy = booked_minutes(db, staff, day, include_done=True, moving_visit=moving, shared=part_of_stop, rules=rules)
    begin, minutes = _minutes_of(visit["start_time"]), total()
    for date, _, _ in _daily_spans(day, begin, begin + minutes):
        if date != day:
            # Read only new starts. The overnight stop itself must not become a second booking.
            rows = _timed_bookings(db, [staff], date, include_done=True)
            spans = _booking_spans((row for row in rows if row["visit_id"] != moving), rules)
            busy.extend((1440 + start, 1440 + end) for start, end in spans)
    return minutes, busy


def _actual_span(row, rules):
    """Keep the end relative to the starting day, including an estimated end after midnight."""
    start = _minutes_of(row["actual_start_time"])
    if not row["actual_end_time"]:
        return start, start + rules.stop([row], _at_facility(row)).total
    return start, _minutes_of(row["actual_end_time"]) + (1440 if row["actual_end_next_day"] else 0)


def _booking_spans(rows, rules):
    """One starting day at a time: never join stops at the same time on different days."""
    planned = []
    for row in rows:
        if row["actual_start_time"]:
            yield _actual_span(row, rules)
        else:
            planned.append(row)
    for start, end, _ in timed_stops(planned, rules):
        yield start, end


def _booking_calendar(db, staff_ids, first, last, *, include_done, moving_visit, shared=None, rules=None):
    """Read the range once, including work carried over from the preceding day."""
    spans, rules = {}, rules or VisitRules(db)
    days = _booking_days(db, staff_ids, _previous_or_first(first), last, include_done=include_done)
    for (staff_id, day), rows in days:
        # A shared stop belongs to the day being planned, never to the preceding night.
        remaining = (row for row in rows if row["visit_id"] != moving_visit
                     and (shared is None or day != first or not shared(row)))
        for begin, end in _booking_spans(remaining, rules):
            for date, start, finish in _daily_spans(day, begin, end):
                if first <= date <= last:
                    spans.setdefault((staff_id, date), []).append((start, finish))
    return spans


def booked_minutes(db, staff_id, day, *, include_done=False, moving_visit=None, shared=None, rules=None):
    """Occupied spans, even outside the patient scope. Remove shared visits before summing each stop."""
    return _booking_calendar(db, [staff_id], day, day, include_done=include_done,
                             moving_visit=moving_visit, shared=shared, rules=rules).get((staff_id, day), [])


def _booking_detail_entries(rows, rules, registry=None):
    """Timed stops with the patient whose saved position represents the stop, if any."""
    planned = []

    def position_patient(group):
        if registry is None:
            return group[0]["patient_id"]
        positionless = registry.manual_destinations | registry.remote_visit_kinds
        row = next((row for row in group if row["kind"] not in positionless), None)
        return row["patient_id"] if row is not None else None

    for row in rows:
        if row["actual_start_time"]:
            start, end = _actual_span(row, rules)
            yield {"visit_id": row["visit_id"], "patient_id": position_patient([row]),
                   "start_min": start, "end_min": end}
        else:
            planned.append(row)
    for start, end, group in timed_stops(planned, rules):
        first = group[0]
        yield {"visit_id": first["visit_id"], "patient_id": position_patient(group),
               "start_min": start, "end_min": end}


def _fixed_detail_calendar(db, registry, staff_ids, first, last, *, include_done, moving_visit):
    """The fixed items surrounding open windows, keeping visits distinct from positionless commitments."""
    details, rules = {}, VisitRules(db)
    days = _booking_days(db, staff_ids, _previous_or_first(first), last, include_done=include_done)
    for (staff_id, day), rows in days:
        remaining = (row for row in rows if row["visit_id"] != moving_visit)
        for entry in _booking_detail_entries(remaining, rules, registry):
            for date, start, finish in _daily_spans(day, entry["start_min"], entry["end_min"]):
                if first <= date <= last:
                    details.setdefault((staff_id, date), []).append(
                        {**entry, "start_min": start, "end_min": finish})
    for (staff_id, date), span, _ in _blocked_calendar(db, registry, staff_ids, first, last):
        start, finish = span
        details.setdefault((staff_id, date), []).append(
            {"visit_id": None, "patient_id": None, "start_min": start, "end_min": finish})
    return details


def _saved_point(value):
    if (isinstance(value, tuple) and len(value) == 2
            and homecare_locations.valid_coordinates(value[1], value[0])):
        return {"lat": value[1], "lon": value[0]}
    return None


def _positions_on(db, day, *, patient_ids=None):
    positions = {}
    for patient_id, point, _ in homecare_locations.patient_points(db, day=day, parking=True):
        if patient_ids is not None and patient_id not in patient_ids:
            continue
        saved = _saved_point(point)
        if saved is not None:
            positions[patient_id] = saved
    return positions


def _office_point(db, registry):
    lat = homecare_settings.value(db, registry, "core.office.lat")
    lon = homecare_settings.value(db, registry, "core.office.lon")
    if homecare_locations.valid_coordinates(lat, lon):
        return {"lat": lat, "lon": lon}
    return None


def _travel_coefficient(db, registry):
    value = homecare_settings.value(db, registry, "core.schedule.travel_seconds_per_meter")
    fallback = homecare_settings.CORE_SCHEMA["core.schedule.travel_seconds_per_meter"]["default"]
    return value if type(value) in (int, float) and value > 0 else fallback


PATIENT_CONDITION_LABELS = {
    "patient_inactive": "患者が利用中ではありません",
    "patient_absent": "入院などで不在です",
    "outside_preferred_day": "患者の希望の曜日ではありません",
    "outside_preferred_time": "患者の希望の時間帯ではありません",
    "external_visit": "他の事業所の予定があります",
    "external_visit_untimed": "他の事業所の予定の時刻が未定です",
    "own_visit": "患者の別の訪問があります",
}


def _condition_day(days, day):
    return days.setdefault(day, {"blocked": [], "reasons": set(), "unknown": set()})


def _close_condition(days, day, code):
    condition = _condition_day(days, day)
    condition["blocked"].append((0, 1440))
    condition["reasons"].add(code)


def _patient_visit_rows(db, patient_id, first, last, *, include_done):
    rows = db.execute(
        "SELECT v.staff_id,v.visit_id,v.patient_id,v.visit_date,v.kind,v.status,p.status AS patient_status,"
        "v.start_time,v.planned_minutes,v.round_id,r.facility_id,v.actual_start_time,v.actual_end_time,"
        "v.actual_end_next_day "
        f"FROM {homecare_visits.STAFF_VISITS} v JOIN patients p USING(patient_id) "
        "LEFT JOIN patient_residencies r ON r.patient_id=v.patient_id AND " + facilities.RESIDENT_ON_VISIT +
        " WHERE v.patient_id=? AND v.visit_date BETWEEN ? AND ? AND ((v.status='planned' AND v.start_time IS NOT NULL)"
        " OR (? AND v.status='done' AND (v.start_time IS NOT NULL OR v.actual_start_time IS NOT NULL)))"
        " ORDER BY v.visit_date,v.start_time,v.visit_id",
        (patient_id, first, last, include_done))
    # STAFF_VISITS repeats one accompanied visit for every attendant. For the patient's own
    # occupancy the visit is one span, however many staff members go along.
    unique, seen = [], set()
    for row in rows:
        if row["visit_id"] in seen:
            continue
        seen.add(row["visit_id"])
        unique.append(dict(row))
    return unique


def _external_rows_for_patient(db, patient_id, day):
    """Active external rows for one scheduling day, including facility rows only while resident there."""
    own = [dict(row) for row in db.execute(
        "SELECT * FROM external_visits WHERE patient_id=? AND active=1", (patient_id,))]
    own_keys = {(row["kind"], row["organization_id"]) for row in own}
    rows = {row["external_id"]: row for row in own}
    stay = facilities.residencies_on(db, [patient_id], day).get(patient_id)
    if stay:
        for row in db.execute("SELECT * FROM external_visits WHERE facility_id=? AND active=1",
                              (stay["facility_id"],)):
            key = (row["kind"], row["organization_id"])
            if key not in own_keys:
                rows.setdefault(row["external_id"], dict(row))
    return rows.values()


def _patient_conditions(db, registry, patient_id, dates, *, include_done, moving_visit, kind=None):
    """Certain patient-side blocks and uncertain external appointments for the slot search.

    Preferences narrow the candidates, never refuse a manual choice. An untimed external appointment
    is uncertain rather than a whole-day block: the search must not invent a duration for it."""
    first, last = dates[0].isoformat(), dates[-1].isoformat()
    patient = db.execute("SELECT status FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
    if patient is None:
        raise ValueError("not_found")
    days = {}
    # Errands such as collection may remain after care ends. A manual destination errand
    # (bereavement collection) also does not depend on the patient's own presence or preference.
    errand = bool(kind and homecare_visits.is_errand(kind))
    manual_destination = kind in registry.manual_destinations
    if patient["status"] != "active" and not errand:
        for current in dates:
            _close_condition(days, current.isoformat(), "patient_inactive")
    if not manual_destination:
        for row in db.execute(
                "SELECT started_on,ended_on FROM patient_absences WHERE patient_id=? AND started_on<=? "
                "AND (ended_on IS NULL OR ended_on>=?)", (patient_id, last, first)):
            end = row["ended_on"] or last
            for current in dates:
                day = current.isoformat()
                if max(first, row["started_on"]) <= day <= min(last, end):
                    _close_condition(days, day, "patient_absent")
        preference = homecare_preferences.of_patient(db, patient_id)
        preferred_days = weekday_set(preference["preferred_weekdays"])
        pref_start = _minutes_of(preference["preferred_start"]) if preference["preferred_start"] else None
        pref_end = _minutes_of(preference["preferred_end"]) if preference["preferred_end"] else None
        for current in dates:
            day = current.isoformat()
            condition = _condition_day(days, day)
            if preferred_days and current.weekday() not in preferred_days:
                _close_condition(days, day, "outside_preferred_day")
            else:
                if pref_start:
                    condition["blocked"].append((0, pref_start))
                    condition["reasons"].add("outside_preferred_time")
                if pref_end:
                    condition["blocked"].append((pref_end, 1440))
                    condition["reasons"].add("outside_preferred_time")
        for current in dates:
            day = current.isoformat()
            for row in _external_rows_for_patient(db, patient_id, day):
                if row["rule"]:
                    occurred = homecare_series.expand_window(row["rule"], row["weekday"], row["start_date"],
                                                             row["end_date"], day, day)
                else:
                    occurred = [row["start_date"]] if row["start_date"] == day else []
                if day not in occurred:
                    continue
                condition = _condition_day(days, day)
                if row["start_time"] and row["end_time"]:
                    condition["blocked"].append((_minutes_of(row["start_time"]), _minutes_of(row["end_time"])))
                    condition["reasons"].add("external_visit")
                else:
                    condition["unknown"].add("external_visit_untimed")
    rules = VisitRules(db)
    rows = _patient_visit_rows(db, patient_id, _previous_or_first(first), last, include_done=include_done)
    for day, group in itertools.groupby(rows, key=lambda row: row["visit_date"]):
        remaining = (row for row in group if row["visit_id"] != moving_visit)
        for entry in _booking_detail_entries(remaining, rules):
            for date, start, finish in _daily_spans(day, entry["start_min"], entry["end_min"]):
                if first <= date <= last:
                    condition = _condition_day(days, date)
                    condition["blocked"].append((start, finish))
                    condition["reasons"].add("own_visit")
    return days


def _public_patient_conditions(days):
    public = {}
    for day, condition in days.items():
        reasons = sorted(condition["reasons"])
        unknown = sorted(condition["unknown"])
        if reasons or unknown:
            public[day] = {"reasons": [PATIENT_CONDITION_LABELS[code] for code in reasons],
                           "unknown": [PATIENT_CONDITION_LABELS[code] for code in unknown]}
    return {"days": public} if public else None


def around_stops(db, registry, staff_id, day, stops, *, tolerance, since=0, rules=None):
    """Separate the work at selected stops from other bookings, without exposing identities.

    Actual spans are retained even for a now-absent resident. Only work near the booked time and
    ending after the draft cutoff can share a stop. Other completed work stays on the calendar.
    Each peer keeps only what ``stop_minutes`` reads, whether it is a guide, and any recorded span.
    """
    selected = set().union(*stops.values())
    peers, rules = [], rules or VisitRules(db)

    def same_stop(row):
        if row["visit_id"] in selected:
            return True
        key = stop_key(row, row["facility_id"])
        if not row["start_time"] or key not in stops or row["kind"] in registry.manual_destinations:
            return False
        span = None
        if row["actual_start_time"]:
            start, end = _actual_span(row, rules)
            if (row["actual_end_next_day"] or end <= since
                    or abs(start - _minutes_of(row["start_time"])) > tolerance):
                return False
            if row["actual_end_time"]:  # a missing end cannot prove an overlap
                span = (start, end)
        peers.append((key, row, span))
        return True

    busy = booked_minutes(db, staff_id, day, include_done=True, shared=same_stop, rules=rules)
    away = homecare_absences.active_on(db, day, [row["patient_id"] for _, row, _ in peers])
    shared = {}
    for key, row, span in peers:
        if not row["actual_start_time"] and (row["patient_status"] != "active" or row["patient_id"] in away):
            continue
        estimated = row["planned_minutes"] is None and not row["actual_end_time"]
        shared.setdefault(key, []).append(({name: row[name] for name in ("patient_id", "planned_minutes")}, estimated, span))
    return shared, busy


def _meeting_span(meeting):
    if not meeting["start_time"] or not meeting["end_time"]:
        return 0, 24 * 60
    return (_minutes_of(meeting["start_time"]) - meeting["travel_before"],
            _minutes_of(meeting["end_time"]) + meeting["travel_after"])


def meeting_conflicts(db, staff_id, day, start_time, minutes, *, meetings_by_staff_day=None):
    """Meetings that block this slot."""
    import homecare_meetings as meetings
    start = _minutes_of(start_time)
    conflicts = []
    for date, left, right in _daily_spans(day, start, start + minutes):
        rows = (meetings.staff_busy_rows(db, staff_id, date)
                if meetings_by_staff_day is None else meetings_by_staff_day.get((staff_id, date), ()))
        for meeting in rows:
            begin, end = _meeting_span(meeting)
            if left < end and begin < right:
                conflicts.append(meeting)
    return conflicts


def _blocked_calendar(db, registry, staff_ids, first, last):
    """Yield unavailable staff periods once, keeping leave distinct from work."""
    import homecare_meetings as meetings
    for meeting in meetings.staff_busy_times(db, staff_ids, first, last):
        yield (meeting["staff_id"], meeting["meeting_date"]), _meeting_span(meeting), False
    marks, params = homecare_store.in_values(staff_ids)
    for event in db.execute(
            "SELECT staff_id,event_date,kind,all_day,start_time,end_time FROM staff_events "
            f"WHERE staff_id IN ({marks}) AND event_date BETWEEN ? AND ?", (*params, first, last)):
        if event["kind"] in registry.unavailable_events:
            yield (event["staff_id"], event["event_date"]), _event_span(event), event["kind"] == "core.leave"


def staff_commitments(db, registry, staff_id, day):
    """Return half-open intervals in minutes and whether each one is off duty."""
    return [(span, leave) for _, span, leave in _blocked_calendar(db, registry, [staff_id], day, day)]


def blocked_minutes(db, registry, staff_id, day):
    """Half-open meeting and non-visit commitments for the calendar and the local route planner."""
    return [span for span, _ in staff_commitments(db, registry, staff_id, day)]


def _busy_calendar(db, registry, working, *, include_done, moving_visit):
    """Load each source once for the roster, including overnight work before members' first shifts."""
    roster = [staff_id for staff_id, days in working.items() if days]
    if not roster:
        return {}
    first = min(working[staff][0] for staff in roster)
    last = max(working[staff][-1] for staff in roster)
    busy = _booking_calendar(db, roster, first, last, include_done=include_done, moving_visit=moving_visit)
    for key, span, _ in _blocked_calendar(db, registry, roster, first, last):
        busy.setdefault(key, []).append(span)
    return busy


def _cut_patient_condition_rows(row, condition, minutes):
    """Split one travel-checked window by patient-side blocks, without moving travel into those blocks."""
    start, end = _minutes_of(row["start"]), _minutes_of(row["end"])
    spans, cursor = [], start
    for left, right in sorted(condition.get("blocked", ())):
        left, right = max(start, left), min(end, right)
        if right <= left:
            continue
        if left > cursor:
            spans.append((cursor, left))
        cursor = max(cursor, right)
    if cursor < end:
        spans.append((cursor, end))
    labels = [PATIENT_CONDITION_LABELS[code] for code in sorted(condition.get("reasons", ()))]
    if not row["feasible"]:
        blocked = dict(row)
        blocked["reasons"] = [*row["reasons"], *(label for label in labels if label not in row["reasons"])]
        return [], blocked
    rows = []
    for left, right in spans:
        piece = dict(row)
        piece.update(start=clock_text(left), end=clock_text(right), minutes=right - left,
                     fit_minutes=right - left)
        if row["headroom_minutes"] is not None:
            piece["headroom_minutes"] = max(0, row["headroom_minutes"] - (left - start))
        piece["feasible"] = right - left >= minutes
        if (left, right) != (start, end):
            piece["reasons"] = [*row["reasons"], *(label for label in labels if label not in row["reasons"])]
        rows.append(piece)
    if any(piece["feasible"] for piece in rows):
        return [piece for piece in rows if piece["feasible"]], None
    blocked = dict(row)
    blocked["feasible"] = False
    blocked["reasons"] = [*row["reasons"], *(label for label in labels if label not in row["reasons"])]
    return [], blocked


def free_slots(db, registry, day, minutes, *, kind=None, staff_ids=None, horizon_days=1, not_before=None,
               include_done=False, include_empty=False, moving_visit=None, patient_id=None,
               position_patient_ids=None):
    """Staff members' open windows of at least ``minutes`` on ``day`` (up to horizon_days, at most 7).

    Working hours come from the member's availability. Visits occupy their planned duration
    (the office's minutes, or a provisional 60, if absent), blocking events occupy their own span.
    With ``patient_id``, saved positions narrow each window by the straight-line travel estimate
    before and after the visit. Unknown positions stay provisional and are never read as zero
    travel. A read only: nothing leaves the machine."""
    first = datetime.date.fromisoformat(day)
    if not_before is not None and not records.clock_time(not_before):
        raise ValueError("bad_request")
    if patient_id is not None:
        try:
            patient_id = records.record_id(patient_id)
        except ValueError:
            raise ValueError("bad_request") from None
    horizon = min(max(horizon_days, 1), 7, (datetime.date.max - first).days + 1)
    dates = [first + datetime.timedelta(days=offset) for offset in range(horizon)]
    needed = set()
    if kind:
        for module in registry.modules:
            needed.update(module.done_requires.get(kind, ()))
    hours = homecare_availability.working_hours(db, staff_ids, needed)
    working = {}
    for staff_id, row in hours.items():
        days = weekday_set(row["weekdays"])
        working[staff_id] = [current.isoformat() for current in dates if current.weekday() in days]
    calendar = _busy_calendar(db, registry, working, include_done=include_done, moving_visit=moving_visit)
    travel = None
    patient_conditions = None
    if patient_id is not None:
        roster = [staff_id for staff_id, days in working.items() if days]
        details = _fixed_detail_calendar(db, registry, roster, dates[0].isoformat(), dates[-1].isoformat(),
                                         include_done=include_done, moving_visit=moving_visit) if roster else {}
        positions = {current.isoformat(): _positions_on(db, current.isoformat(), patient_ids=position_patient_ids)
                     for current in dates}
        travel = {"positions": positions, "office": _office_point(db, registry),
                  "coefficient": _travel_coefficient(db, registry), "details": details}
        patient_conditions = _patient_conditions(db, registry, patient_id, dates, include_done=include_done,
                                                 moving_visit=moving_visit, kind=kind)
    out = {}
    excluded = {}
    for staff_id, workdays in working.items():
        availability_row = hours[staff_id]
        windows = []
        for day_text in workdays:
            busy = sorted(calendar.get((staff_id, day_text), ()))
            cursor = _minutes_of(availability_row["start_time"])
            if not_before is not None and day_text == first.isoformat():
                cursor = max(cursor, _minutes_of(not_before))
            close = _minutes_of(availability_row["end_time"])
            for start_min, end_min in busy + [(close, close)]:
                end_cap = min(start_min, close)
                if end_cap - cursor >= minutes:
                    windows.append({"date": day_text, "start": clock_text(cursor), "end": clock_text(end_cap),
                                    "minutes": end_cap - cursor})
                cursor = max(cursor, end_min)
                if cursor >= close:
                    break
        if travel is not None:
            checked = []
            for window in windows:
                day_positions = travel["positions"].get(window["date"], {})
                positionless = kind in registry.manual_destinations or kind in registry.remote_visit_kinds
                patient_point = None if positionless else day_positions.get(patient_id)
                row = homecare_slot_travel.annotate_windows(
                    [window], travel["details"].get((staff_id, window["date"]), []), day_positions,
                    travel["coefficient"], minutes, patient_point=patient_point,
                    moving_visit_id=moving_visit, office_point=travel["office"])[0]
                condition = patient_conditions.get(window["date"], {})
                if condition.get("unknown"):
                    row["patient_unknown"] = [PATIENT_CONDITION_LABELS[code] for code in sorted(condition["unknown"])]
                    row["reasons"].extend(row["patient_unknown"])
                pieces, blocked = _cut_patient_condition_rows(row, condition, minutes)
                checked.extend(pieces)
                if blocked is not None:
                    excluded.setdefault(staff_id, []).append(blocked)
            windows = checked
        if windows or include_empty:
            out[staff_id] = windows
    result = {"day": day, "minutes": minutes, "staff": out,
              "note": "所要時間が未入力の訪問は、事業所の設定か60分の目安で計算します。"}
    if travel is not None:
        result["travel"] = {"basis": "straight_line_estimate",
                            "coefficient_seconds_per_meter": travel["coefficient"],
                            "note": homecare_slot_travel.NOTE}
        patient_public = _public_patient_conditions(patient_conditions)
        if patient_public is not None:
            result["patient"] = patient_public
        if excluded:
            result["excluded"] = excluded
    return result


def busy_spans(db, registry, staff_ids, day, *, horizon_days, moving_visit):
    """When any of these people is taken, as ``[date, start, end]`` in minutes. Says neither who nor by what."""
    first = datetime.date.fromisoformat(day)
    dates = [(first + datetime.timedelta(days=offset)).isoformat() for offset in range(horizon_days)]
    calendar = _busy_calendar(db, registry, dict.fromkeys(staff_ids, dates), include_done=True, moving_visit=moving_visit)
    return [list(span) for span in sorted({(date, max(start, 0), min(end, 1440))
                                           for (_, date), spans in calendar.items() for start, end in spans})]


def clock_text(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def visit_day(db, row):
    """The patient's other visits and absence on the visit's day, with a token of what the screen showed."""
    patient, day = row["patient_id"], row["visit_date"]
    others = [v for v in homecare_visits.for_dates(db, patient, [day])[day] if v["visit_id"] != row["visit_id"]]
    absence = homecare_absences.active_on(db, day, [patient]).get(patient)
    kind = absence["kind"] if absence else None
    snapshot = json.dumps([patient, day, others, kind], sort_keys=True).encode()
    return {"same_day": others, "absence_kind": kind, "day_token": hashlib.sha256(snapshot).hexdigest()}


def warning_token(warnings):
    """Bind the preview to just the warnings shown, never to another patient's booking details."""
    return hashlib.sha256(json.dumps(warnings, sort_keys=True).encode()).hexdigest()


def checked_visit_warnings(db, registry, body, record, *, position_patient_ids=None):
    """Check the saved state in the write transaction. Older clients may omit either token."""
    if "expected_day_token" in body and body["expected_day_token"] != visit_day(db, record)["day_token"]:
        raise homecare_store.Conflict("version_conflict")
    warnings = planned_visit_warnings(db, registry, record, position_patient_ids=position_patient_ids)
    if "expected_warning_token" in body and body["expected_warning_token"] != warning_token(warnings):
        raise homecare_store.Conflict("visit_warnings_changed")
    return warnings
