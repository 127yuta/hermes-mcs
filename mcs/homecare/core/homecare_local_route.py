"""職員1人の当日の訪問を、端末内の道路または手入力の移動時間だけで試算する。"""
from collections import defaultdict
from contextlib import contextmanager
from datetime import date
import threading
import time
from types import SimpleNamespace

import homecare_availability
import homecare_preferences
import homecare_records as records
import homecare_roads as roads
import homecare_route_order
import homecare_rounds
import homecare_schedule as schedule
import homecare_settings
import homecare_store as store
import homecare_visit_map as visit_map
from homecare_route import MAX_STOPS, WINDOW_SECONDS, _clock, _seconds
from mcs_util import positive

_CALCULATIONS = threading.BoundedSemaphore(1)
_WAIT_SECONDS = 5
_FIELDS = {"mode", "order", "version", "travel_minutes", "depart_time", "return_by", "break_start", "break_end",
           "lunch_return", "hold", "map_version"}
REVIEW_SECONDS = 300
_NOON = 12 * 3600
_LUNCH_SECONDS = 3600
_LOCATION_REASONS = {"missing_address", "missing", "stale", "unconnected"}


@contextmanager
def calculation():
    """Serialize CPU-intensive searches. Their own deadline starts after this bounded wait."""
    if not _CALCULATIONS.acquire(timeout=_WAIT_SECONDS):
        raise ValueError("route_busy")
    try:
        yield
    finally:
        _CALCULATIONS.release()


def _timing(text, fallback):
    if text is None:
        return fallback
    if not records.clock_time(text):
        raise ValueError("bad_request")
    return _seconds(text)


def _intervals(busy):
    """Disjoint half-open intervals in seconds."""
    merged = []
    for a, b in sorted(busy):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def _excluded(row, key, reason, conflict=None):
    return {"visit_id": row["visit_id"], "key": key, "reason": reason, "patient_id": row["patient_id"],
            "patient_name": row["patient_name"], "kind": row["kind"], "start_time": row["start_time"],
            "time_confirmed": bool(row["time_confirmed"]), "conflict": conflict}


def _refusal(registry, row, item, patient, *, draft, eligible, qualified, working):
    """Why this visit cannot be a stop at all, before any travel or time is considered."""
    needed = registry.done_requires.get(row["kind"], ())
    if draft and row["start_time"] and _seconds(row["start_time"]) < draft["cutoff"]:
        return "started"
    if draft and row["round_id"] and not row["start_time"]:
        return "round_time"
    if row["round_id"] and row["visit_id"] not in eligible:
        return "invalid_round"
    if patient["absent"]:
        return "absent"
    if patient["status"] != "active" or not item["active"]:
        return "inactive"
    if row["kind"] not in registry.visit_kinds or needed and not qualified.intersection(needed):
        return "unqualified"
    if not working:
        return "outside_work"
    return None if item["position"] else item["status"]


def _wishes(db, group, weekday):
    """The start times that suit everyone at the stop, visited one after another, and the wishes behind them."""
    lower, upper, elapsed, wishes = 0, 86400, 0, []
    for row, _ in group:
        pref = homecare_preferences.of_patient(db, row["patient_id"])
        wishes.append((pref["preferred_weekdays"], pref["preferred_start"], pref["preferred_end"], pref["version"]))
        if pref["preferred_weekdays"] and weekday not in pref["preferred_weekdays"].split(","):
            upper = -1
        if pref["preferred_start"]:
            lower = max(lower, _seconds(pref["preferred_start"]) - elapsed)
        elapsed += schedule.duration(row) * 60
        if pref["preferred_end"]:
            upper = min(upper, _seconds(pref["preferred_end"]) - elapsed)
    return lower, upper, wishes


def _job(db, group, weekday, draft, companions):
    """Combine recorded spans once, and add separately booked or estimated minutes."""
    worked = [(a * 60, b * 60) for a, b in _intervals([span for _, _, span in companions if span])]
    shared_seconds = sum(b - a for a, b in worked) + sum(m * 60 for m, _, span in companions if not span)
    first, item = group[0]
    ids = [r["visit_id"] for r, _ in group]
    start = first["start_time"]
    if any(i["key"] != item["key"] or r["start_time"] != start for r, i in group):
        raise ValueError("route_failed")
    confirmed = any(r["time_confirmed"] for r, _ in group)
    # Moving some of the people met at one stop would silently split it.
    locked = bool(start and (confirmed or draft and (
        not draft["flexible"] or first["round_id"] or len(group) > 1 or companions or ids[0] < 0
        or first["kind"] == draft["joint"])))
    lower, upper, wishes = _wishes(db, group, weekday)
    outside = False
    if locked:
        booked = _seconds(start)
        # The time is already promised. A wish can only be pointed out, never drop the visit.
        outside = not lower <= booked <= upper
        lower = upper = booked
    elif start and not draft:
        booked = _seconds(start)
        lower, upper = max(lower, booked - WINDOW_SECONDS), min(upper, booked + WINDOW_SECONDS)
    shared = first["round_id"] is not None or len({r["patient_id"] for r, _ in group}) > 1
    job = {"id": ids[0], "key": item["key"], "visit_id": ids[0], "visit_ids": ids,
           "visits": len(ids), "round_id": first["round_id"], "facility_id": item["facility_id"],
           "patient_id": None if shared else first["patient_id"],
           "patient_name": item["name"] if shared else first["patient_name"],
           "start_time": start, "time_confirmed": confirmed, "lower": lower, "upper": upper,
           "kinds": list(dict.fromkeys(r["kind"] for r, _ in group)),
           "service_seconds": sum(schedule.duration(r) for r, _ in group) * 60 + shared_seconds,
           "worked": worked,
           "estimated": any(est for _, est, _ in companions) or any(r["planned_minutes"] is None for r, _ in group),
           "walk_seconds": item["walk_minutes"] * 60, "position": item["position"],
           "locked": locked, "urgent": bool(draft and draft["urgent"] in ids), "new": ids[0] < 0,
           "preferred": any(any(w[:3]) for w in wishes), "preferences": wishes, "outside_preference": outside}
    if len(wishes) == 1:
        job.update(preferred_start=wishes[0][1], preferred_end=wishes[0][2])
    if draft:
        job["buffer_seconds"] = draft["buffer"] * 60 * len(ids)
    return job


def snapshot(db, registry, settings, day, actor, staff_id, patient_scope, allowed, *, draft=None):
    if getattr(settings, "recheck", None):
        settings.recheck()
    if not positive(staff_id):
        raise ValueError("bad_request")
    items = visit_map.targets(db, registry, actor, day, allowed=allowed, staff_id=staff_id,
                              patient_scope=patient_scope, additions=draft["additions"] if draft else ())
    staff = db.execute("SELECT active,version FROM staff WHERE staff_id=?", (staff_id,)).fetchone()
    if staff is None or not staff["active"]:
        raise ValueError("not_found")
    work = homecare_availability.of_staff(db, staff_id)
    weekday = str(date.fromisoformat(day).weekday())
    qualified = set(records.qualifications(db, staff_id))
    rows = [row for item in items.values() for row in item["visits"]]
    eligible = homecare_rounds.routable_visits(db, [r["visit_id"] for r in rows if r["round_id"]])
    groups, excluded, revisions = defaultdict(list), [], []
    for item in items.values():
        members = {p["patient_id"]: p for p in item["members"]}
        for row in item["visits"]:
            vid = row["visit_id"]
            reason = _refusal(registry, row, item, members[row["patient_id"]], draft=draft, eligible=eligible,
                              qualified=qualified, working=weekday in work["weekdays"].split(","))
            revisions.append((vid, row["version"], item["version"], reason))
            if reason:
                excluded.append(_excluded(row, item["key"], reason))
                continue
            key = schedule.stop_key(row, item["facility_id"])
            if draft and not row["round_id"] and not row["start_time"]:
                # An unscheduled resident needs an individual start time, even at a shared entrance.
                key = ("visit", vid)
            groups[key].append((row, item))
    if len(groups) > MAX_STOPS:
        raise ValueError("too_many_stops")
    # Where these take place is agreed each time. Count them, but never suggest a former home (no key, no address).
    for row in visit_map.planned(db, registry, day, staff_id,
                                 visit_map.patient_ids(db, actor, day, patient_scope, allowed), manual=True):
        rows.append(row)
        revisions.append((row["visit_id"], row["version"], None, "manual_destination"))
        excluded.append(_excluded(row, None, "manual_destination"))
    # Exclusion from a route does not cancel a booking, including a visit with no confirmed point.
    shared, booked = schedule.around_stops(
        db, registry, staff_id, day, {key: {r["visit_id"] for r, _ in group} for key, group in groups.items()},
        tolerance=WINDOW_SECONDS // 60, since=draft["cutoff"] // 60 if draft else 0)
    calendar = schedule.staff_commitments(db, registry, staff_id, day)
    commitments = [(a * 60, b * 60) for (a, b), _ in calendar]
    off_duty = _intervals((a * 60, b * 60) for (a, b), leave in calendar if leave)
    busy = commitments + [(a * 60, b * 60) for a, b in booked]
    jobs = [_job(db, group, weekday, draft, shared.get(key, ())) for key, group in groups.items()]
    jobs.sort(key=lambda job: (job["upper"], job["id"]))
    office = visit_map.origin(db, registry, settings)
    lunch_fallback = homecare_settings.lunch_fallback(db, registry)
    region = getattr(settings, "region", None)
    revision = visit_map.version((day, actor, staff_id, patient_scope, staff["version"], sorted(qualified),
                                  work, sorted(busy), off_duty, sorted(revisions, key=lambda r: r[0]), jobs, office, lunch_fallback,
                                  getattr(settings, "depart", None), region.digest if region else None))
    data = {"version": revision, "jobs": jobs, "excluded": excluded, "office": office, "work": work,
            "busy": busy, "commitments": commitments, "day": day, "staff": staff_id, "total": len(rows),
            "lunch_fallback": lunch_fallback, "off_duty": off_duty,
            "sources": {r["visit_id"]: r for r in rows}, "map_version": visit_map.map_version(items, office, region)}
    if draft:
        data.update(items=items, draft=draft, planned_count=homecare_availability.planned_count(db, staff_id, day))
    return data


def controls(data, settings, options, *, confirming=False):
    if not isinstance(options, dict) or set(options) - _FIELDS:
        raise ValueError("bad_request")
    mode = options.get("mode", "roads")
    draft = data.get("draft")
    if mode not in (("roads", "estimate") if draft else ("roads", "manual")):
        raise ValueError("bad_request")
    if "version" in options and options["version"] != data["version"]:
        raise store.Conflict("version_conflict")
    if "map_version" in options and options["map_version"] != data["map_version"]:
        raise store.Conflict("version_conflict")
    if set(options).intersection(("order", "hold", "travel_minutes")) and not options.get("version"):
        raise ValueError("bad_request")
    work = data["work"]
    begin, end = _seconds(work["start_time"]), _seconds(work["end_time"])
    start = _timing(options.get("depart_time"), max(getattr(settings, "depart", begin), begin))
    cutoff = draft["cutoff"] if draft else 0
    if cutoff and (start < cutoff or "depart_time" not in options):
        if confirming and "depart_time" in options:
            raise ValueError("route_plan_expired")
        # Leave time to read and confirm the plan before its departure passes.
        soon = (cutoff + REVIEW_SECONDS + 299) // 300 * 300
        start = max(start, min(soon, end - 60) if cutoff < end else cutoff)
    close = _timing(options.get("return_by"), end)
    if not begin <= start < close <= end:
        raise ValueError("bad_request")
    lunch = options.get("lunch_return", False)
    if type(lunch) is not bool or lunch and mode == "manual":
        raise ValueError("bad_request")
    rest, automatic = None, False
    if "break_start" in options or "break_end" in options:
        a, b = _timing(options.get("break_start"), -1), _timing(options.get("break_end"), -1)
        if not start <= a < b <= close or any(a < y and x < b for x, y in data["busy"]):
            raise ValueError("bad_request")
        rest = (a, b)
    elif mode != "manual" and start < _NOON < close and _leave(start, 1, data["off_duty"]) < _NOON:
        # An entire morning of meetings is still work. Only leave can make this an afternoon shift.
        if data["lunch_fallback"] is None:
            raise ValueError("invalid_fields")
        rest = (_NOON, _NOON + _LUNCH_SECONDS)
        automatic = lunch = True
    jobs = {j["id"]: j for j in data["jobs"]}
    order, hold = options.get("order", list(jobs)), options.get("hold", [])
    for ids in (order, hold):
        if (not isinstance(ids, list) or len(ids) > MAX_STOPS or not all(type(i) is int for i in ids)
                or len(set(ids)) != len(ids) or set(ids) - jobs.keys()):
            raise ValueError("bad_request")
    if draft and any(not jobs[i]["new"] or jobs[i]["urgent"] or jobs[i]["locked"] for i in hold):
        raise ValueError("bad_request")
    if set(order) != jobs.keys():
        raise ValueError("bad_request")
    active = [jobs[i] for i in order if i not in hold]
    minutes = options.get("travel_minutes")
    if minutes is not None:
        if (mode != "manual" or not isinstance(minutes, list) or len(minutes) != len(active) + 1
                or any(type(n) is not int or not 0 <= n <= 720 for n in minutes)):
            raise ValueError("bad_request")
    return {"mode": mode, "fixed": "order" in options or mode == "manual", "start": start, "end": close,
            "rest": rest, "lunch": lunch and bool(rest), "automatic_break": automatic,
            "minutes": minutes, "jobs": active, "held": [jobs[i] for i in hold]}


def _leave(cursor, seconds, unavailable):
    for start, end in unavailable:
        if cursor < end and cursor + seconds > start:
            cursor = end
    return cursor


def _ceil_minute(seconds):
    return (seconds + 59) // 60 * 60


def _fit(cursor, job, travel, busy):
    """Fit driving, arrival, waiting, walking in both directions and the entire visit, in seconds."""
    walk = job["walk_seconds"]
    depart = cursor
    for start, end in [*busy, (86400, 86400)]:
        if end <= depart:
            continue
        arrived = depart + travel
        begin = max(arrived + walk, job["lower"])
        if "buffer_seconds" in job:
            # A stored appointment has minute precision. Never round a late arrival down into its window.
            begin = _ceil_minute(begin)
        finish = max([begin + job["service_seconds"], *(b for _, b in job["worked"])])
        depart_site = finish + walk + job.get("buffer_seconds", 0)
        if begin > job["upper"]:
            return None
        if depart_site <= start:
            return depart, arrived, begin, finish, depart_site
        depart = max(depart, end)
    return None


def _public(job):
    return {key: value for key, value in job.items() if key not in ("position", "lower", "upper", "preferences", "worked")}


def _matrix(data, settings, mode, jobs, deadline):
    """Travel between every pair of points. None if there is nothing to drive or every leg was entered by hand."""
    if mode == "manual" or not jobs:
        return None
    base, region = data["office"], getattr(settings, "region", None)
    if not base or mode == "roads" and (not region or not region.segments):
        raise ValueError("route_unavailable")
    origin = data.get("start_point") or base
    points = [base, origin] + [job["position"] for job in jobs]
    if mode == "estimate":
        return homecare_route_order.Estimates(points)
    matrix = roads.Matrix(region, points, deadline=deadline, start=origin)
    if matrix.snaps[base] is None or matrix.snaps[origin] is None or not matrix.cost(origin, base):
        raise ValueError("route_unavailable")
    return matrix


def _no_access(matrix, origin, point, base):
    if matrix.snaps[point] is None:
        return "unconnected"
    if matrix.cost(origin, point) is None or matrix.cost(point, base) is None:
        return "unreachable"
    return None


def _slot(job):
    booked = _seconds(job["start_time"])
    return booked, booked + job["service_seconds"]


def _conflict(data, job, taken):
    """What occupies the booked time. Only visits already shown in this plan are named."""
    if not job["start_time"]:
        return None
    begin, end = _slot(job)
    for other, a, b in taken:
        if a < end and begin < b:
            return {"type": "visit", "name": other["patient_name"], "start_time": other["start_time"], "id": other["id"]}
    if any(a < end and begin < b for a, b in data["commitments"]):
        return {"type": "commitment"}
    return None


def calculate(data, settings, options, deadline):
    """Order the stops (or keep the given order), and account for every visit left out."""
    matrix = _matrix(data, settings, options["mode"], options["jobs"], deadline)
    plan = _fit_route(data, options, matrix, deadline, late=False)
    unavailable = False
    if options["automatic_break"] and (plan is None or plan.missed_booking):
        if data["lunch_fallback"] == "shift_return":
            # Compare complete plans. Restoring a dropped booking's slot can invalidate later drives.
            other = _fit_route(data, options, matrix, deadline, late=True)
            if other and (plan is None or (other.confirmed, other.booked) > (plan.confirmed, plan.booked)):
                plan = other
        # An announced appointment must remain visible if lunch alone prevents it. Never
        # drop a break for an untimed stop or allow this diagnostic timetable to be applied.
        if (plan is None or plan.missed_confirmed) and any(job["time_confirmed"] for job in options["jobs"]):
            direct = _fit_route(data, {**options, "automatic_break": False, "rest": None, "lunch": False},
                                matrix, deadline, late=False)
            if direct and direct.trip.finish > _NOON and direct.confirmed > (plan.confirmed if plan else 0):
                plan, unavailable = direct, True
    if plan is None:
        raise ValueError("route_failed")
    return _report(data, options, matrix, plan, break_unavailable=unavailable)


def _confirmed_count(data, jobs):
    # A shared stop is locked even if only one of the residents was promised a time.
    return sum(bool(data["sources"][vid]["time_confirmed"]) for job in jobs for vid in job["visit_ids"])


def _fit_route(data, options, matrix, deadline, *, late):
    """Refit a single lunch policy to completion, keeping its exclusions and reserved slots private."""
    base, manual = data["office"], options["minutes"]
    excluded, reserved, jobs = list(data["excluded"]), [], []

    def drop(job, reason, conflict=None):
        excluded.extend(_excluded(data["sources"][vid], job["key"], reason, conflict) for vid in job["visit_ids"])
        if job["start_time"]:
            reserved.append(job)

    def drive(order, busy, *, allow_late=late):
        def run(rest, lunch):
            return _itinerary(data, options, deadline, matrix, order, busy, rest, lunch)

        if not options["automatic_break"] or not order:
            return run(options["rest"], options["lunch"])
        return _with_lunch(data, options, matrix, order, busy, run, allow_late)

    def alone(job):
        """Blame the other appointments only for a visit that would fit on an otherwise free day."""
        trip = drive([job], data["busy"], allow_late=True)
        if trip is None:
            return "return_limit", False
        if trip.missed:
            return trip.missed, False
        return "window" if job["start_time"] else "availability", True

    for job in options["held"]:
        drop(job, "held")
    for job in options["jobs"]:
        if options["mode"] == "manual":
            reason = "travel_required" if manual is None else None
        else:
            reason = _no_access(matrix, data.get("start_point") or base, job["position"], base)
        if reason:
            drop(job, reason)
        else:
            jobs.append(job)

    # A timed appointment can drop out after checking the road or the arrival window.
    # Reserve its original slot and refit the remaining route, reusing the same road matrix.
    # Each repeat removes at least one stop. Manual plans are all-or-nothing.
    bookings = sum(job["visits"] for job in jobs if job["start_time"])
    promised = _confirmed_count(data, jobs)
    while True:
        busy = data["busy"] + [span for job in reserved for span in [_slot(job), *job["worked"]]]
        missed = {}
        order = jobs
        if not options["fixed"]:
            order = homecare_route_order.arrange(jobs, lambda trial: _score(drive(trial, busy), options["start"]))
            chosen = {job["id"] for job in order}
            missed = {job["id"]: alone(job) for job in jobs if job["id"] not in chosen}
        trip = drive(order, busy)
        if trip is None:
            return None
        if trip.missed:
            count = len(trip.stops)
            missed = {job["id"]: ("previous_stop", True) for job in order[count:]}
            missed[order[count]["id"]] = trip.missed, True
            if manual:
                # The return duration supplied by the user belongs to the final selected
                # stop, never to a different prefix. No partial timetable is authoritative.
                missed.update((job["id"], ("missing_return", True)) for job in order[:count])
                trip = drive([], busy)
        lost = [job for job in jobs if job["id"] in missed]
        final = not trip.stops or not any(job["start_time"] for job in lost)
        taken = [(s.job, s.arrived, s.leave) for s in trip.stops]
        taken += [(job, *_slot(job)) for job in reserved]
        for job in lost:
            if final or job["start_time"]:
                reason, contested = missed[job["id"]]
                drop(job, reason, _conflict(data, job, taken if contested else ()))
        if final:
            # The other visit may have moved, or dropped out too, since it was named: give the time this plan shows for it.
            shown = {s.job["id"]: _clock(s.begin) for s in trip.stops}
            for row in excluded:
                clash = row["conflict"]
                if clash and "id" in clash:
                    # An untimed visit that dropped out has no time to show, so it is not named.
                    start = shown.get(clash["id"], clash["start_time"])
                    row["conflict"] = {"type": "visit", "name": clash["name"], "start_time": start} if start else None
            booked = sum(s.job["visits"] for s in trip.stops if s.job["start_time"])
            confirmed = _confirmed_count(data, (s.job for s in trip.stops))
            return SimpleNamespace(trip=trip, busy=busy, excluded=excluded, booked=booked,
                                   confirmed=confirmed, missed_booking=booked < bookings,
                                   missed_confirmed=confirmed < promised)
        jobs = [job for job in jobs if job["id"] not in missed or not job["start_time"]]


def _lunch_times(data, options, matrix, direct, busy, nearby):
    """Find break boundaries from real drives and appointment windows, not a minute-by-minute search."""
    base = data["office"]
    points = [(options["start"], data.get("start_point") or base)]
    points.extend((s.leave, s.job["position"]) for s in direct.stops)
    times = set()
    # A meeting across noon can leave the hour before it as the only way to keep
    # the next appointment. Check that boundary even if the appointment is much later.
    for start, end in busy:
        if start >= _NOON + _LUNCH_SECONDS:
            break
        if end > _NOON:
            early = start // 60 * 60 - _LUNCH_SECONDS
            if options["start"] <= early and _leave(early, _LUNCH_SECONDS, busy) == early:
                times.add(early)
    for index, (leave, point) in enumerate(points):
        if not nearby:
            back = matrix.cost(point, base)
            if back is None:
                continue
            leave = _leave(leave, back[0], busy) + back[0]
            point = base
        begin = _leave(max(_NOON, _ceil_minute(leave)), _LUNCH_SECONDS, busy)
        times.add(begin)
        if index == len(direct.stops):
            continue
        # A fixed afternoon visit can require leaving the break location just before 13:00.
        job = direct.stops[index].job
        onward = matrix.cost(point, job["position"])
        if onward is not None:
            latest = job["upper"] - job["walk_seconds"] - onward[0]
            early = latest // 60 * 60 - _LUNCH_SECONDS
            if leave <= early < _NOON <= early + _LUNCH_SECONDS and _leave(early, _LUNCH_SECONDS, busy) == early:
                times.add(early)
    if not nearby:
        times.discard(_NOON)
    return sorted(times, key=lambda t: (abs(t - _NOON), t < _NOON))


def _with_lunch(data, options, matrix, order, reservations, run, late):
    """Prefer a noon return while preserving commitments and the first possible urgent departure."""
    busy = _intervals(reservations + [span for job in order for span in job["worked"]])
    # When the whole morning is booked, compare lunch after the emergency visit
    # before delaying the first available drive by an hour.
    urgent = order[0]["urgent"] and _leave(options["start"], 1, busy) >= _NOON
    best = run(options["rest"], True)
    if best and best.finish > _NOON and _leave(_NOON, _LUNCH_SECONDS, busy) != _NOON:
        best = None  # A meeting or another booking cannot count as a break.
    if best and not best.missed and not urgent:
        return best

    # This pass supplies candidate times only. A blocked preview requires a separate
    # comparison of complete routes in calculate(), including restored reservations.
    direct = run(None, False)
    if not direct or not urgent and best and len(direct.stops) <= len(best.stops):
        return best
    nearby = data["lunch_fallback"] == "near_stop"
    for begin in _lunch_times(data, options, matrix, direct, busy, nearby):
        end = begin + _LUNCH_SECONDS
        # A return deadline controls the drive. A break at the end of the run may
        # continue beyond it, provided the entire break still fits the shift.
        if end > _seconds(data["work"]["end_time"]) or (end > options["end"] and nearby):
            continue
        candidate = run((begin, end), not nearby)
        if not candidate:
            continue
        # A morning prefix may be back just in time to take lunch at the office.
        # A visit without a time never moves an afternoon break past the end of a long route.
        if _NOON < candidate.finish <= begin:
            first_free = _leave(_ceil_minute(candidate.finish), _LUNCH_SECONDS, busy)
            afternoon = [stop.job for stop in candidate.stops
                         if stop.begin >= _NOON + _LUNCH_SECONDS and not (urgent and stop.job["urgent"])]
            if nearby or begin != first_free or afternoon and not (late and all(job["start_time"] for job in afternoon)):
                continue
        if not candidate.missed:
            if not urgent:
                return candidate
            if not best or best.missed or _score(candidate, options["start"]) < _score(best, options["start"]):
                best = candidate
        elif not best or len(candidate.stops) > len(best.stops):
            best = candidate
    return best


def _itinerary(data, options, deadline, matrix, order, reservations, rest, lunch):
    """Drive one given order up to the first visit that does not fit. None if the office is not reached in time."""
    if time.monotonic() >= deadline:
        raise ValueError("route_timeout")
    base, manual = data["office"], options["minutes"]
    start, close = options["start"], options["end"]
    busy = _intervals(reservations + ([rest] if rest else []))
    stops, legs = [], []
    cursor, previous = start, data.get("start_point") or base
    morning, lunch_arrival, missed = lunch, None, None

    worked = {job["id"]: job["worked"] for job in order if job["worked"]}

    def blocked(own=None):
        spans = [span for vid, work in worked.items() if vid != own for span in work]
        return _intervals(busy + spans) if spans else busy

    def back(destination):
        nonlocal previous, cursor
        cost = matrix.cost(previous, base) if matrix else (manual[-1] * 60, None)
        if cost is None:
            raise ValueError("route_failed")
        depart = _leave(cursor, cost[0], blocked())
        legs.append(SimpleNamespace(origin=previous, target=base, seconds=cost[0], metres=cost[1], depart=depart,
                                    to=destination))
        previous, cursor = base, depart + cost[0]

    def attempt(job, limit):
        """Return the reason it does not fit, or the drive and the visit."""
        cost = matrix.cost(previous, job["position"]) if matrix else (manual[len(stops)] * 60, None)
        if cost is None:
            return "unreachable", None
        taken = blocked(job["id"])
        fitted = _fit(cursor, job, cost[0], taken)
        if not fitted:
            return "window" if job["start_time"] else "availability", None
        depart, arrived, begin, finish, leave = fitted
        home = matrix.cost(job["position"], base)[0] if matrix else manual[-1] * 60 if job is order[-1] else 0
        if _leave(leave, home, taken) + home > limit:
            return "return_limit", None
        return None, SimpleNamespace(job=job, seconds=cost[0], metres=cost[1], depart=depart, arrived=arrived,
                                     begin=begin, finish=finish, leave=leave)

    for job in order:
        missed, stop = attempt(job, rest[0] if morning else close)
        if missed and morning:
            if stops or previous != base:
                back("lunch")
                if cursor > rest[0]:
                    return None
                lunch_arrival = cursor
            morning, cursor = False, rest[1]
            missed, stop = attempt(job, close)
        if missed:
            break
        legs.append(SimpleNamespace(origin=previous, target=job["position"], seconds=stop.seconds,
                                    metres=stop.metres, depart=stop.depart, to=job["id"]))
        stops.append(stop)
        previous, cursor = job["position"], stop.leave
    if not stops:
        cursor = start
        legs.clear()
    elif legs[-1].to == "lunch":
        # No afternoon visit fitted. The morning return was the final one.
        legs[-1].to = "office"
        cursor = lunch_arrival
    elif not (manual and missed):
        # Only the last selected stop has a duration for the drive home.
        # calculate() reports a missed manual stop without publishing the prefix.
        back("office")
    if cursor > close:
        return None
    occupied = sum(max(0, min(cursor, b) - max(start, a)) for a, b in busy)
    return SimpleNamespace(stops=stops, legs=legs, missed=missed, finish=cursor, occupied=occupied,
                           rest=rest, lunch=lunch, automatic=options["automatic_break"])


def _score(trip, start):
    """Reach an urgent patient first, then waste the least time and driving. None if any stop is missed."""
    if trip is None or trip.missed:
        return None
    urgent_at = next((stop.begin for stop in trip.stops if stop.job["urgent"]), 0)
    # For equally feasible orders prefer the office at noon, even when a shortcut would be faster.
    adjusted = bool(trip.automatic and trip.rest and (not trip.lunch or trip.rest[0] != _NOON))
    return urgent_at, adjusted, trip.finish - start - trip.occupied, sum(leg.seconds for leg in trip.legs), trip.finish


def _break_info(data, options, trip, pause):
    """Describe the pause without counting a break after the last drive as time on the road."""
    if not pause:
        if trip.automatic and trip.lunch and trip.stops and _NOON < trip.finish <= trip.rest[0]:
            return {"start": _clock(trip.rest[0]), "end": _clock(trip.rest[1]), "after_stop": len(trip.stops),
                    "location": "office", "automatic": True, "after_return": True}
        return None
    begin = trip.rest[0]
    after = sum(stop.leave <= begin for stop in trip.stops)
    location = "office"
    if not trip.lunch:
        if after:
            location = "stop"
        elif data.get("start_point"):
            location = "start"
    return {"start": _clock(begin), "end": _clock(begin + pause), "after_stop": after, "location": location,
            "automatic": options["automatic_break"]}


def _report(data, options, matrix, plan, *, break_unavailable):
    trip, busy, excluded = plan.trip, plan.busy, plan.excluded
    start, rest, mode = options["start"], trip.rest, options["mode"]
    pause = max(0, min(trip.finish, rest[1]) - rest[0]) if rest else 0
    # Restoring a missed booking can eliminate the entire afternoon.
    # Only the break actually used in the final itinerary can conflict.
    if pause and any(rest[0] < b and a < rest[0] + pause for a, b in busy):
        raise ValueError("bad_request")
    placed = [vid for stop in trip.stops for vid in stop.job["visit_ids"]]
    all_ids = placed + [r["visit_id"] for r in excluded]
    if len(set(all_ids)) != data["total"] or len(all_ids) != data["total"]:
        raise ValueError("route_failed")
    legs, shape_left = [], roads.MAX_GEOMETRY
    for index, leg in enumerate(trip.legs, 1):
        line = matrix.geometry(leg.origin, leg.target, shape_left) if mode == "roads" else None
        shape_left -= len(line or ())
        arrival = leg.depart + leg.seconds
        if leg.to in ("office", "lunch"):
            # The displayed return must also work as the minute-precision deadline on a new trial.
            arrival = _ceil_minute(arrival)
        legs.append({"index": index, "to": leg.to, "travel_seconds": leg.seconds, "distance_m": leg.metres,
                     "departure": _clock(leg.depart), "arrival": _clock(arrival), "line": line})
    stops = [{**_public(s.job), "car_arrival": _clock(s.arrived), "arrival": _clock(s.begin),
              "finish": _clock(s.finish), "leave": _clock(s.leave), "travel_seconds": s.seconds,
              "distance_m": s.metres,
              "wait_seconds": s.finish - s.arrived - s.job["walk_seconds"] - s.job["service_seconds"]} for s in trip.stops]
    driving = sum(leg["travel_seconds"] for leg in legs)
    walking = sum(2 * s["walk_seconds"] for s in stops)
    service = sum(s["service_seconds"] for s in stops)
    reserve = sum(s.get("buffer_seconds", 0) for s in stops)
    elapsed, other = trip.finish - start, trip.occupied - pause
    wait = elapsed - driving - walking - service - pause - other - reserve
    if wait < 0:
        raise ValueError("route_failed")
    untimely = _LOCATION_REASONS | {"invalid_round", "manual_destination"}
    return {"date": data["day"], "staff_id": data["staff"], "version": data["version"], "mode": mode,
            "ready": bool(stops) and not excluded and not break_unavailable, "break_unavailable": break_unavailable,
            "targets": data["total"], "placed": len(placed),
            "departure": _clock(start), "return_at": legs[-1]["arrival"] if stops else None,
            "stops": stops, "legs": legs, "break_info": _break_info(data, options, trip, pause),
            "choices": [_public(job) for job in data["jobs"]],
            "unlocated": [r["visit_id"] for r in excluded if r["reason"] in _LOCATION_REASONS],
            "unscheduled": [r["visit_id"] for r in excluded if r["reason"] not in untimely],
            "invalid_round_visits": [r["visit_id"] for r in excluded if r["reason"] == "invalid_round"],
            "excluded": excluded, "totals": {"elapsed_seconds": elapsed, "travel_seconds": driving,
                "walk_seconds": walking, "service_seconds": service, "wait_seconds": wait,
                **({"buffer_seconds": reserve} if data.get("draft") else {}),
                "break_seconds": pause, "blocked_seconds": other,
                "distance_m": sum(leg["distance_m"] for leg in legs) if matrix and legs else None}}


def plan(db, registry, settings, day, *, actor, staff_id, patient_scope, allowed, options):
    """Compute outside the ledger transaction. Revalidate the input in the audit transaction before answering."""
    with calculation():
        deadline = time.monotonic() + 5
        with store.read_snapshot(db):
            data = snapshot(db, registry, settings, day, actor, staff_id, patient_scope, allowed)
        chosen = controls(data, settings, {} if options is None else options)
        result = calculate(data, settings, chosen, deadline)
        with store.transaction(db):
            latest = snapshot(db, registry, settings, day, actor, staff_id, patient_scope, allowed)
            if latest["version"] != data["version"]:
                raise store.Conflict("version_conflict")
            store.audit(db, actor, "route.plan", staff_id, None,
                        {"date": day, "visits": data["total"], "placed": result["placed"], "mode": chosen["mode"]})
        return result
