"""担当者の訪問候補日を、患者の希望・不在・既存の予定と職員の空き時間から選ぶ。"""
from collections import defaultdict
from datetime import date, timedelta

import homecare_absences as absences
import homecare_availability as availability
import homecare_constraints as constraints
import homecare_links as links
import homecare_locations as locations
import homecare_meetings as meetings
import homecare_records as records
import homecare_schedule as schedule
import homecare_settings
import homecare_store as store
import homecare_visit_batches as batches
import homecare_visit_map as visit_map
import homecare_visits as visits
from mcs_util import positive

HORIZON = 7
FIELDS = {"actor", "staff", "date", "module", "patient_scope", "minutes", "lead_days", "buffer"}


def margin(body):
    gap, buffer = body.get("lead_days", 2), body.get("buffer", 5)
    if type(gap) is not int or not 1 <= gap <= 7 or type(buffer) is not int or not 0 <= buffer <= 60:
        raise ValueError("bad_request")
    return gap, buffer


def context(db, body, ctx, now):
    """Recheck the actor and the selected professional independently, also when a plan is applied."""
    actor, staff = body.get("actor"), body.get("staff")
    visit_map.require_access(db, ctx.registry, actor)
    name, day = body.get("module"), body.get("date")
    if not positive(staff) or not isinstance(name, str) or not records.calendar_date(day):
        raise ValueError("bad_request")
    if day < now.date().isoformat():
        raise ValueError("bad_request")
    provider = getattr(ctx.registry.module(name).api, "route_rules", None)
    if provider is None:
        raise ValueError("module_disabled")
    rules = provider()
    needed = ctx.registry.done_requires[rules["regular"]]
    person = records.get(db, "staff", staff)
    if not person["active"] or not set(needed).intersection(person["qualifications"]):
        raise ValueError("not_qualified")
    scope = body.get("patient_scope", "all")
    visible = visit_map.patient_ids(db, actor, day, scope, ctx.allowed)
    return rules, visible, schedule.requested_minutes(db, body.get("minutes"))


def team(db, role, staff, visible):
    clause, values = links.patients_clause(visible, "p.patient_id")
    rows = db.execute(
        "SELECT c.assignment_id,p.patient_id,p.name,p.version,pf.preferred_start,pf.preferred_end,pf.preferred_weekdays "
        "FROM care_team c JOIN patients p USING(patient_id) LEFT JOIN patient_preferences pf USING(patient_id) "
        "WHERE c.role=? AND c.staff_id=? AND c.ended_at IS NULL AND p.status='active'" + clause +
        " ORDER BY p.patient_id LIMIT ?", (role, staff, *values, visit_map.MAX_TARGETS + 1)).fetchall()
    if len(rows) > visit_map.MAX_TARGETS:
        raise ValueError("payload_too_large")
    return {row["patient_id"]: dict(row) for row in rows}


def foreign_kinds(registry, module):
    """The visit kinds other enabled occupations own. Their visits are those occupations' work:
    they neither fulfil this module's need nor rule out a day for it, however close in time."""
    return sorted(kind for owned in registry.modules
                  if owned.name not in ("core", module)
                  for kind in owned.visit_kinds)


def _excluding(foreign):
    """SQL narrowing the visits that count as the same work, or nothing for a one-occupation office.
    A kind no enabled occupation owns (a shared or a past one) still counts: it cannot be told
    apart from this module's work, so the conservative reading keeps the legacy answer."""
    if not foreign:
        return "", ()
    return " AND kind NOT IN (%s)" % ",".join("?" * len(foreign)), tuple(foreign)


def upcoming(db, patients, first, last, foreign=()):
    """Even an unassigned or differently staffed appointment requires review before adding a duplicate."""
    clause, args = links.patients_clause(patients, "patient_id")
    narrow, kinds = _excluding(foreign)
    return dict(db.execute(
        f"SELECT patient_id, MIN(visit_date) FROM {visits.CARE_VISITS} WHERE status='planned' AND visit_date BETWEEN ? AND ?"
        + narrow + clause + " GROUP BY patient_id", (first, last, *kinds, *args)))


def visited(db, patients, first, last, foreign=()):
    """A completed visit of the same work rules out a second visit of it on its own day. Another
    occupation's visit does not; a staff member's time is accounted for separately from fulfilment."""
    clause, args = links.patients_clause(patients, "patient_id")
    narrow, kinds = _excluding(foreign)
    return {tuple(row) for row in db.execute(
        f"SELECT patient_id, visit_date FROM {visits.CARE_VISITS} WHERE status='done' AND visit_date BETWEEN ? AND ?"
        + narrow + clause, (first, last, *kinds, *args))}


def unassigned(db, patients, day, registry):
    """Offer only stops the planner can route, both for display and for a submitted selection.

    A visit others go along on is assigned by hand: the proposal knows one person's calendar."""
    clause, args = links.patients_clause(patients, "v.patient_id")
    rows = [visits.visit_row(r) for r in db.execute(
        "SELECT v.*,p.name AS patient_name FROM visits v JOIN patients p USING(patient_id) "
        "WHERE v.visit_date=? AND v.staff_id IS NULL AND v.status='planned' AND v.round_id IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM visit_staff c WHERE c.visit_id=v.visit_id)" + clause +
        " ORDER BY v.start_time IS NULL,v.start_time,v.visit_id", (day, *args))
        if r["kind"] in registry.visit_kinds and r["kind"] not in registry.manual_destinations]
    # A visit someone has already set out for is assigned by hand, never by a proposal.
    progress = visits.progress(db, registry, [r["visit_id"] for r in rows])
    return [r for r in rows if not visits.under_way(progress.get(r["visit_id"]))]


def week(first):
    start = date.fromisoformat(first)
    return [(start + timedelta(days=i)).isoformat() for i in range(min(HORIZON, (date.max - start).days + 1))]


def minute_from(now):
    """The first whole minute of the day that is not already past."""
    return now.hour * 60 + now.minute + bool(now.second or now.microsecond)


def _windows(db, ctx, now, days, minutes, *, staff=None, kind=None):
    not_before = None
    if days[0] == now.date().isoformat():
        not_before = schedule.clock_text(min(1439, minute_from(now)))
    return schedule.free_slots(db, ctx.registry, days[0], minutes, staff_ids={staff} if staff else None, kind=kind,
                               horizon_days=len(days), not_before=not_before, include_done=True)["staff"]


def _by_day(windows):
    """Open windows of each date in seconds."""
    free = defaultdict(list)
    for slot in windows:
        free[slot["date"]].append((records.clock_minutes(slot["start"]) * 60, records.clock_minutes(slot["end"]) * 60))
    return free


def _calendar(db, body, ctx, days, patients, foreign=()):
    """Resolve the display scope again on each date, e.g. when a residency ends during the week."""
    scope = body.get("patient_scope", "all")
    done = visited(db, patients, days[0], days[-1], foreign)
    allowed = {}
    for day in days:
        available = {pid for pid in patients if (pid, day) not in done}
        available -= absences.active_on(db, day, list(patients)).keys()
        if scope != "all" and day != days[0]:
            available &= visit_map.patient_ids(db, body["actor"], day, scope, ctx.allowed)
        allowed[day] = available
    return allowed


def _inside(wish, day, windows, minutes, buffer):
    """The open window and the start in it that suit the wish. The buffer may run past the wished end, the visit may not."""
    lower, upper = constraints.start_range([(wish, minutes * 60)], date.fromisoformat(day).weekday())
    return constraints.first_start(windows, lower, upper, (minutes + buffer) * 60)


def _reserve(windows, index, begin, seconds):
    start, end = windows[index]
    windows[index:index + 1] = [(a, b) for a, b in ((start, begin), (begin + seconds, end)) if a < b]


def _candidate(person, need):
    return {"patient_id": person["patient_id"], "name": person["name"], "runout": need["runout"],
            "preferred_start": person["preferred_start"], "preferred_end": person["preferred_end"],
            "preferred_weekdays": person["preferred_weekdays"], "source": need["source"],
            "partial": need["partial"], "day": None, "reason": None}


def last_stop(db, visible, staff, day, now, registry):
    """Only the last completed visit, with a current confirmed point. No browser geolocation or old caches."""
    if day != now.date().isoformat():
        return None
    row = db.execute(
        "SELECT v.visit_id,v.patient_id,v.version,p.name,p.status,v.kind,v.actual_end_next_day,"
        "COALESCE(v.actual_end_time,v.actual_start_time,v.start_time) AS finished "
        f"FROM {visits.STAFF_VISITS} v JOIN patients p USING(patient_id) "
        "WHERE v.staff_id=? AND v.visit_date=? AND v.status='done' "
        "ORDER BY COALESCE(v.actual_end_next_day,0) DESC,finished DESC,v.updated_at DESC,v.visit_id DESC LIMIT 1",
        (staff, day)).fetchone()
    if (not row or row["status"] != "active" or row["kind"] in registry.manual_destinations
            or visible is not None and row["patient_id"] not in visible or row["actual_end_next_day"]
            or not row["finished"] or row["finished"] > now.strftime("%H:%M")):
        return None
    found = next(locations.patient_points(db, patient_id=row["patient_id"], day=day, parking=True), None)
    if not found or not found[1] or found[2][1] is None:
        return None
    return {**dict(row), "position": found[1], "revision": found[2]}


def _alternatives(db, ctx, rules, wishes, requests, allowed, staff, now, days, minutes, buffer):
    """Only propose a substitute after testing all dates of the primary. Do not change the care team."""
    if not requests:
        return
    windows = _windows(db, ctx, now, days, minutes + buffer, kind=rules["regular"])
    by_staff = {sid: _by_day(slots) for sid, slots in windows.items() if sid != staff}
    for row, order in requests:
        pid = row["patient_id"]
        for day in order:
            if pid not in allowed[day]:
                continue
            for sid, free in by_staff.items():
                fit = _inside(wishes[pid], day, free[day], minutes, buffer)
                if fit is not None:
                    _reserve(free[day], *fit, (minutes + buffer) * 60)
                    row["alternative"] = {"staff_id": sid, "day": day}
                    break
            if "alternative" in row:
                break


def find(db, body, ctx, now):
    rules, visible, (minutes, source) = context(db, body, ctx, now)
    staff, first = body["staff"], body["date"]
    gap, buffer = margin(body)
    days = week(first)
    work = availability.of_staff(db, staff)
    roster = team(db, rules["role"], staff, visible)
    needs = rules["needs"](db, roster)
    latest = min(date.max.toordinal(), date.fromisoformat(days[-1]).toordinal() + gap)
    until = date.fromordinal(latest).isoformat()
    foreign = foreign_kinds(ctx.registry, body["module"])
    existing = upcoming(db, roster, now.date().isoformat(), until, foreign)
    free = _by_day(_windows(db, ctx, now, days, minutes + buffer, staff=staff).get(staff, []))
    allowed = _calendar(db, body, ctx, days, roster, foreign)
    rows = [_candidate(person, needs[pid]) for pid, person in roster.items()
            if pid in needs and needs[pid]["runout"] <= until]
    # Allocate the tightest deadlines first. A time used for capacity is not a promised appointment.
    rows.sort(key=lambda row: (row["runout"], not row["preferred_end"], row["preferred_end"] or "",
                               row["patient_id"]))
    wishes = {row["patient_id"]: schedule.wish(roster[row["patient_id"]]) for row in rows}
    unplaced = []
    for row in rows:
        pid, due = row["patient_id"], row["runout"]
        if pid in existing and existing[pid] <= due:
            row.update(reason="scheduled", existing=existing[pid])
        elif due <= first:
            row["reason"] = "due"
        elif row["partial"]:
            row["reason"] = "incomplete"
        else:
            goal = date.fromordinal(max(1, date.fromisoformat(due).toordinal() - gap)).isoformat()
            # If the preferred lead is already too short, explicitly flag a later feasible day.
            order = [d for d in reversed(days) if d <= goal] + [d for d in days if goal < d < due]
            row["reason"] = "no_slot"
            for day in order:
                if pid not in allowed[day]:
                    continue
                fit = _inside(wishes[pid], day, free[day], minutes, buffer)
                if fit is None:
                    continue
                _reserve(free[day], *fit, (minutes + buffer) * 60)
                row.update(day=day, reason=None, short_notice=day > goal)
                break
            if not row["day"]:
                unplaced.append((row, order))
    _alternatives(db, ctx, rules, wishes, unplaced, allowed, staff, now, days, minutes, buffer)
    # The selection identity a proposal is built and restored on: patient, visit, its day and version (#1153).
    pending = [{k: row[k] for k in ("patient_id", "patient_name", "visit_id", "visit_date", "version", "start_time", "time_confirmed",
                                    "kind", "planned_minutes")} for row in unassigned(db, roster, first, ctx.registry)]
    for row in pending:
        row["can_prioritize"] = row["kind"] in (rules["regular"], rules["urgent"])
    previous = last_stop(db, visible, staff, first, now, ctx.registry)
    history = batches.list_batches(db, day=first, route_staff=staff, patients=visible, limit=10)
    commitments = [{"kind": r["kind"], "start": r["start_time"], "end": r["end_time"], "place": r["place"],
                    "travel_before": r["travel_before"], "travel_after": r["travel_after"]}
                   for r in meetings.staff_busy_rows(db, staff, first)
                   if visible is None or r["patient_id"] in visible]
    commitments.extend({"kind": r["kind"], "start": r["start_time"], "end": r["end_time"], "place": ""}
                       for r in schedule.events_for_day(db, first)
                       if r["staff_id"] == staff and r["kind"] in ctx.registry.unavailable_events)
    commitments.sort(key=lambda r: r["start"] or "")
    missing = [{"patient_id": pid, "name": person["name"]} for pid, person in roster.items() if pid not in needs]
    return {"date": first, "staff_id": staff, "minutes": minutes, "minutes_source": source, "days": days, "items": rows, "unassigned": pending,
            "lunch_fallback": homecare_settings.lunch_fallback(db, ctx.registry),
            "activities": list(rules["activities"]), "commitments": commitments,
            "previous": {k: previous[k] for k in ("visit_id", "patient_id", "name")} if previous else None,
            "unknown": len(missing), "missing": missing, "target": work["daily_target"],
            "history": [{k: r[k] for k in ("batch_id", "at", "actor_name", "item_count", "status")} for r in history],
            "work_start": work["start_time"], "work_end": work["end_time"], "until": until}


def handle(db, body, op, ctx):
    """POST only. Keep the roster and prescription evidence out of URLs and the access history."""
    if set(body) - FIELDS:
        raise ValueError("bad_request")
    now = visits.site_now()
    with store.read_snapshot(db):
        _, visible, _ = context(db, body, ctx, now)
        result = find(db, body, ctx, now)
    with store.transaction(db):
        if context(db, body, ctx, now)[1] != visible:
            raise store.Conflict("version_conflict")
        store.audit(db, body["actor"], op, body["staff"], None, {"date": result["date"], "count": len(result["items"])})
    return result
