"""職員1人の当日の訪問を、端末内の道路または手入力の移動時間だけで試算する。"""
from collections import defaultdict
from contextlib import contextmanager
from datetime import date
import threading
import time

import homecare_availability
import homecare_preferences
import homecare_records as records
import homecare_roads as roads
import homecare_route_order
import homecare_rounds
import homecare_schedule as schedule
import homecare_store as store
import homecare_visit_map as visit_map
from homecare_route import MAX_STOPS, WINDOW_SECONDS, _clock, _seconds
from mcs_util import positive

_CALCULATIONS = threading.BoundedSemaphore(1)
_WAIT_SECONDS = 5
_CONFIRM_SECONDS = 300  # the least time a same-day proposal leaves to check it before its departure
_FIELDS = {"mode", "order", "version", "travel_minutes", "depart_time", "return_by", "break_start", "break_end",
           "lunch_return", "hold", "map_version"}
_LOCATION_REASONS = {"missing_address", "missing", "stale", "unconnected"}


@contextmanager
def calculating():
    """One calculation at a time: threads only slow each other past the deadline, which starts after this wait."""
    if not _CALCULATIONS.acquire(timeout=_WAIT_SECONDS):
        raise ValueError("route_failed")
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


def _snapshot(db, registry, settings, day, actor, staff_id, patient_scope, allowed, *, draft=None):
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
    busy = [(a * 60, b * 60) for a, b in schedule.blocked_minutes(db, registry, staff_id, day)]
    rows = [row for item in items.values() for row in item["visits"]]
    eligible = homecare_rounds.routable_visits(db, [r["visit_id"] for r in rows if r["round_id"]])
    groups, excluded = defaultdict(list), []
    revisions = []
    for item in items.values():
        members = {p["patient_id"]: p for p in item["members"]}
        for row in item["visits"]:
            pid, vid = row["patient_id"], row["visit_id"]
            patient = members[pid]
            needed = registry.done_requires.get(row["kind"], ())
            reason = None
            if draft and row["start_time"] and _seconds(row["start_time"]) < draft["cutoff"]:
                reason = "started"
            elif draft and row["round_id"] and not row["start_time"]:
                reason = "round_time"
            elif row["round_id"] and vid not in eligible:
                reason = "invalid_round"
            elif patient["absent"]:
                reason = "absent"
            elif patient["status"] != "active" or not item["active"]:
                reason = "inactive"
            elif row["kind"] not in registry.visit_kinds or needed and not qualified.intersection(needed):
                reason = "unqualified"
            elif weekday not in work["weekdays"].split(","):
                reason = "outside_work"
            elif not item["position"]:
                reason = item["status"]
            revisions.append((vid, row["version"], item["version"], reason))
            if reason:
                excluded.append({"visit_id": vid, "key": item["key"], "reason": reason})
                continue
            key = schedule.stop_key(row, item["facility_id"])
            if draft and not row["round_id"] and not row["start_time"]:
                # An unscheduled resident needs an individual start time, even at a shared entrance.
                key = ("visit", vid)
            groups[key].append((row, item))
    if len(groups) > MAX_STOPS:
        raise ValueError("too_many_stops")
    # Exclusion from a route does not cancel a booking, including a visit with no confirmed point.
    selected = {r["visit_id"] for group in groups.values() for r, _ in group}
    companions = schedule.stop_companions(db, registry, staff_id, day, groups, selected=selected,
                                          tolerance=WINDOW_SECONDS // 60,
                                          since=draft["cutoff"] // 60 if draft else 0)
    busy.extend((a * 60, b * 60) for a, b in schedule.booked_minutes(
        db, staff_id, day, excluding=selected | companions.keys(), include_done=True))
    shared_seconds, guessed, worked = defaultdict(int), set(), defaultdict(list)
    for key, minutes, estimated, span in companions.values():
        if span:
            worked[key].append(span)
        else:
            shared_seconds[key] += minutes * 60
        if estimated:
            guessed.add(key)
    for key, spans in worked.items():       # two residents seen at once took that time once
        worked[key] = [(a * 60, b * 60) for a, b in _intervals(spans)]
        shared_seconds[key] += sum(b - a for a, b in worked[key])
    jobs = []
    for key, group in groups.items():
        first, item = group[0]
        ids = [r["visit_id"] for r, _ in group]
        if any(i["key"] != item["key"] or r["start_time"] != first["start_time"] for r, i in group):
            raise ValueError("route_failed")
        lower, upper = 0, 86400
        confirmed = any(r["time_confirmed"] for r, _ in group)
        # Moving a shared stop would leave its other bookings behind at the original time.
        locked = bool(first["start_time"] and (confirmed or draft and (
            not draft["flexible"] or first["round_id"] or len(group) > 1 or key in shared_seconds
            or ids[0] < 0 or first["kind"] == draft["joint"])))
        if first["start_time"] and (not draft or locked):
            booked = _seconds(first["start_time"])
            tolerance = 0 if locked else WINDOW_SECONDS
            lower, upper = max(0, booked - tolerance), min(86400, booked + tolerance)
        service = 0
        wishes = []
        # A fixed time is what was agreed on, so the usual wishes no longer move or refuse it.
        bound = not locked
        for row, _ in group:
            pref = homecare_preferences.of_patient(db, row["patient_id"])
            if draft:
                wishes.append((pref["preferred_weekdays"], pref["preferred_start"], pref["preferred_end"],
                               pref["version"]))
            if bound and pref["preferred_weekdays"] and weekday not in pref["preferred_weekdays"].split(","):
                upper = -1
            if bound and pref["preferred_start"]:
                lower = max(lower, _seconds(pref["preferred_start"]) - service)
            service += schedule.duration(row) * 60
            if bound and pref["preferred_end"]:
                upper = min(upper, _seconds(pref["preferred_end"]) - service)
        shared = first["round_id"] is not None or len({r["patient_id"] for r, _ in group}) > 1
        jobs.append({"id": ids[0], "key": item["key"], "visit_id": ids[0], "visit_ids": ids,
                     "visits": len(ids), "round_id": first["round_id"], "facility_id": item["facility_id"],
                     "patient_id": None if shared else first["patient_id"],
                     "patient_name": item["name"] if shared else first["patient_name"],
                     "start_time": first["start_time"], "time_confirmed": confirmed, "lower": lower, "upper": upper,
                     "kinds": list(dict.fromkeys(r["kind"] for r, _ in group)),
                     "service_seconds": service + shared_seconds[key],
                     "estimated": key in guessed or any(r["planned_minutes"] is None for r, _ in group),
                     "walk_seconds": item["walk_minutes"] * 60, "position": item["position"],
                     "worked": worked.get(key, [])})
        if draft:
            jobs[-1].update(locked=locked, urgent=draft["urgent"] in ids, new=ids[0] < 0,
                            preferred=any(any(p[:3]) for p in wishes), preferences=wishes,
                            buffer_seconds=draft["buffer"] * 60 * len(ids))
            if len(wishes) == 1:
                jobs[-1].update(preferred_start=wishes[0][1], preferred_end=wishes[0][2])
    jobs.sort(key=lambda job: (job["upper"], job["id"]))
    office = visit_map.origin(db, registry, settings)
    region = getattr(settings, "region", None)
    revision = visit_map.version((day, actor, staff_id, patient_scope, staff["version"], sorted(qualified),
                                  work, sorted(busy), sorted(revisions), jobs, office,
                                  getattr(settings, "depart", None), region.digest if region else None))
    data = {"version": revision, "jobs": jobs, "excluded": excluded, "office": office, "work": work,
            "busy": busy, "day": day, "staff": staff_id, "total": len(rows),
            "map_version": visit_map.map_version(items, office, region)}
    if draft:
        data.update(items=items, sources={r["visit_id"]: r for r in rows}, draft=draft,
                    planned_count=homecare_availability.planned_count(db, staff_id, day))
    return data


def _controls(data, settings, options):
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
    if draft and draft["cutoff"]:
        # A departure already past, or an open one about to pass, leaves time to check the proposal first.
        # A later one is kept, so confirming with the proposed departure plans the same day until it passes.
        cutoff = draft["cutoff"]
        soonest = cutoff + _CONFIRM_SECONDS
        if start < (soonest if options.get("depart_time") is None else cutoff):
            start = max(cutoff, min((soonest + 299) // 300 * 300, end - 60))
    close = _timing(options.get("return_by"), end)
    if not begin <= start < close <= end:
        raise ValueError("bad_request")
    rest = None
    lunch = options.get("lunch_return", False)
    if type(lunch) is not bool or lunch and mode == "manual":
        raise ValueError("bad_request")
    if "break_start" in options or "break_end" in options or lunch:
        a, b = _timing(options.get("break_start"), -1), _timing(options.get("break_end"), -1)
        if not start <= a < b <= close or any(a < y and x < b for x, y in data["busy"]):
            raise ValueError("bad_request")
        rest = (a, b)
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
            "rest": rest, "lunch": lunch, "minutes": minutes, "jobs": active, "held": [jobs[i] for i in hold]}


def _leave(cursor, seconds, unavailable):
    for start, end in unavailable:
        if cursor < end and cursor + seconds > start:
            cursor = end
    return cursor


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
            begin = (begin + 59) // 60 * 60
        # The stop cannot be left before the work already recorded there had ended.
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


def _calculate(data, settings, controls, deadline):
    base = data["office"]
    region = getattr(settings, "region", None)
    jobs = list(controls["jobs"])
    excluded = list(data["excluded"])
    mode, manual = controls["mode"], controls["minutes"]
    matrix = None

    def exclude(job, reason):
        excluded.extend({"visit_id": vid, "key": job["key"], "reason": reason} for vid in job["visit_ids"])

    for job in controls["held"]:
        exclude(job, "held")
    start_point = data.get("start_point") or base
    points = [base, start_point] + [j["position"] for j in jobs]
    if mode == "estimate" and jobs:
        if not base:
            raise ValueError("route_unavailable")
        matrix = homecare_route_order.Estimates(points)
    if mode == "roads" and jobs:
        if not region or not region.segments or not base:
            raise ValueError("route_unavailable")
        matrix = roads.Matrix(region, points, deadline=deadline, start=start_point)
        if matrix.snaps[base] is None or matrix.snaps[start_point] is None or not matrix.cost(start_point, base):
            raise ValueError("route_unavailable")
        for job in jobs[:]:
            point = job["position"]
            if matrix.snaps[point] is None:
                exclude(job, "unconnected")
            elif matrix.cost(start_point, point) is None or matrix.cost(point, base) is None:
                exclude(job, "unreachable")
            else:
                continue
            jobs.remove(job)
    if mode == "manual" and manual is None:
        for job in jobs:
            exclude(job, "travel_required")
        jobs.clear()

    # A timed appointment can drop out after checking the road or the arrival window.
    # Reserve its original slot and refit the remaining route, reusing the same road matrix.
    # Each repeat removes at least one stop. Manual plans are all-or-nothing.
    while True:
        active = {job["id"] for job in jobs}
        busy = list(data["busy"])
        for job in data["jobs"]:
            if job["id"] not in active and job["start_time"]:
                booked = _seconds(job["start_time"])
                busy += [(booked, booked + job["service_seconds"]), *job["worked"]]
        if data.get("draft") and not controls["fixed"]:
            fixed = dict(controls, fixed=True)

            def evaluate(trial):
                return _itinerary(data, fixed, deadline, matrix, trial.copy(), [], busy, probe=True)

            ordered = homecare_route_order.arrange(jobs, evaluate)
            chosen = {j["id"] for j in ordered}
            missed = [{"visit_id": vid, "key": j["key"], "reason": "window" if j["locked"] else "availability"}
                      for j in jobs if j["id"] not in chosen for vid in j["visit_ids"]]
            result = _itinerary(data, fixed, deadline, matrix, ordered, excluded + missed, busy)
        else:
            result = _itinerary(data, controls, deadline, matrix, jobs.copy(), excluded.copy(), busy)
        placed = {s["id"] for s in result["stops"]}
        omitted = {job["id"] for job in jobs if job["start_time"] and job["id"] not in placed}
        if not placed or not omitted:
            # Restoring a missed booking can eliminate the entire afternoon.
            # Only the break actually used in the final itinerary can conflict.
            pause = result["totals"]["break_seconds"]
            if pause:
                begin = controls["rest"][0]
                if any(begin < b and a < begin + pause for a, b in busy):
                    raise ValueError("bad_request")
            return result
        lost = {vid for job in jobs if job["id"] in omitted for vid in job["visit_ids"]}
        excluded.extend(row for row in result["excluded"] if row["visit_id"] in lost)
        jobs = [job for job in jobs if job["id"] not in omitted]


def _itinerary(data, controls, deadline, matrix, jobs, excluded, reservations, *, probe=False):
    base = data["office"]
    mode, manual = controls["mode"], controls["minutes"]
    start, close, rest = controls["start"], controls["end"], controls["rest"]
    busy = _intervals(reservations + ([rest] if rest else []))
    worked = {job["id"]: job["worked"] for job in jobs if job["worked"]}
    stops, legs = [], []

    def blocked(own=None):
        """Recorded work at one stop occupies the staff member for every other stop and drive."""
        spans = [span for vid, work in worked.items() if vid != own for span in work]
        return _intervals(busy + spans) if spans else busy

    def exclude(job, reason):
        excluded.extend({"visit_id": vid, "key": job["key"], "reason": reason} for vid in job["visit_ids"])

    cursor, previous = start, data.get("start_point") or base
    shape_left = roads.MAX_GEOMETRY
    travel = urgent_at = 0
    lunch_arrival = None
    returned_for_break = False

    def leg(target, duration, metres, depart, endpoint):
        nonlocal shape_left, travel
        travel += duration
        if probe:
            return
        line = matrix.geometry(previous, target, shape_left) if mode == "roads" else None
        shape_left -= len(line or ())
        legs.append({"index": len(legs) + 1, "to": endpoint, "travel_seconds": duration, "distance_m": metres,
                     "departure": _clock(depart), "arrival": _clock(depart + duration), "line": line})

    def back(destination):
        nonlocal previous, cursor
        cost = matrix.cost(previous, base) if matrix else (manual[-1] * 60, None)
        if cost is None:
            raise ValueError("route_failed")
        duration, metres = cost
        depart = _leave(cursor, duration, blocked())
        leg(base, duration, metres, depart, destination)
        previous, cursor = base, depart + duration

    while jobs:
        if time.monotonic() >= deadline:
            raise ValueError("route_failed")
        morning = controls["lunch"] and not returned_for_break
        limit = rest[0] if morning else close
        choices = []
        reasons = {}
        for job in (jobs[:1] if controls["fixed"] else jobs):
            target = job["position"]
            cost = matrix.cost(previous, target) if matrix else (manual[len(stops)] * 60, None)
            if cost is None:
                reasons[job["id"]] = "unreachable"
                continue
            drive, distance = cost
            taken = blocked(job["id"])
            fitted = _fit(cursor, job, drive, taken)
            if not fitted:
                reasons[job["id"]] = "window" if job["start_time"] else "availability"
                continue
            depart, arrival, begin, finish, leave = fitted
            home = matrix.cost(target, base)[0] if matrix else (manual[-1] * 60 if len(jobs) == 1 else 0)
            if _leave(leave, home, taken) + home > limit:
                reasons[job["id"]] = "return_limit"
                continue
            # Avoid starting an untimed visit that would make the next appointment impossible.
            risk = 0
            if matrix and not controls["fixed"]:
                for later in jobs:
                    if later is job or later["upper"] >= job["upper"]:
                        continue
                    onward = matrix.cost(target, later["position"])
                    if not onward or leave + onward[0] + later["walk_seconds"] > later["upper"]:
                        risk += 1
            choices.append(((risk, begin, job["upper"], drive, job["id"]), job, drive, distance, fitted))
        if not choices and morning:
            if stops or previous != base:
                back("lunch")
                if cursor > rest[0]:
                    if probe:
                        return None
                    raise ValueError("route_failed")
                lunch_arrival = cursor
            returned_for_break = True
            cursor = rest[1]
            continue
        if not choices:
            if probe:
                return None
            for job in jobs:
                exclude(job, reasons.get(job["id"], "previous_stop"))
            if manual:
                # The return duration supplied by the user belongs to the final selected
                # stop, never to a different prefix. No partial timetable is authoritative.
                for job in controls["jobs"][:len(stops)]:
                    exclude(job, "missing_return")
                stops.clear()
                legs.clear()
                cursor = start
            break
        _, job, drive, distance, fitted = min(choices, key=lambda c: c[0])
        depart, arrived, begin, finish, leave = fitted
        leg(job["position"], drive, distance, depart, job["id"])
        if job.get("urgent"):
            urgent_at = begin
        stops.append(job if probe else {**_public(job), "car_arrival": _clock(arrived), "arrival": _clock(begin),
                      "finish": _clock(finish), "leave": _clock(leave), "travel_seconds": drive,
                      "distance_m": distance, "wait_seconds": finish - arrived - job["walk_seconds"] - job["service_seconds"]})
        previous, cursor = job["position"], leave
        jobs.remove(job)
    if not stops:
        cursor = start
        legs.clear()
    elif not probe and legs[-1]["to"] == "lunch":
        # No afternoon visit fitted. The morning return was the final one.
        legs[-1]["to"] = "office"
        cursor = lunch_arrival
    else:
        back("office")
    if probe:
        if cursor > close:
            return None
        occupied = sum(max(0, min(cursor, b) - max(start, a)) for a, b in busy)
        return urgent_at, cursor - start - occupied, travel, cursor
    if cursor > close:
        raise ValueError("route_failed")
    placed = [vid for stop in stops for vid in stop["visit_ids"]]
    all_ids = placed + [r["visit_id"] for r in excluded]
    if len(set(all_ids)) != data["total"] or len(all_ids) != data["total"]:
        raise ValueError("route_failed")
    driving = sum(leg["travel_seconds"] for leg in legs)
    walking = sum(2 * s["walk_seconds"] for s in stops)
    service = sum(s["service_seconds"] for s in stops)
    elapsed = cursor - start
    pause = max(0, min(cursor, rest[1]) - rest[0]) if rest else 0
    other = sum(max(0, min(cursor, b) - max(start, a)) for a, b in busy) - pause
    reserve = sum(s.get("buffer_seconds", 0) for s in stops)
    wait = elapsed - driving - walking - service - pause - other - reserve
    if wait < 0:
        raise ValueError("route_failed")
    return {"date": data["day"], "staff_id": data["staff"], "version": data["version"], "mode": mode,
            "ready": bool(stops) and not excluded, "targets": data["total"], "placed": len(placed),
            "departure": _clock(start), "return_at": _clock(cursor) if stops else None,
            "stops": stops, "legs": legs, "choices": [_public(job) for job in data["jobs"]],
            "unlocated": [r["visit_id"] for r in excluded if r["reason"] in _LOCATION_REASONS],
            "unscheduled": [r["visit_id"] for r in excluded if r["reason"] not in _LOCATION_REASONS | {"invalid_round"}],
            "invalid_round_visits": [r["visit_id"] for r in excluded if r["reason"] == "invalid_round"],
            "excluded": excluded, "totals": {"elapsed_seconds": elapsed, "travel_seconds": driving,
                "walk_seconds": walking, "service_seconds": service, "wait_seconds": wait,
                **({"buffer_seconds": reserve} if data.get("draft") else {}),
                "break_seconds": pause, "blocked_seconds": other,
                "distance_m": sum(leg["distance_m"] for leg in legs) if matrix and legs else None}}


def plan(db, registry, settings, day, *, actor, staff_id, patient_scope, allowed, options):
    """Compute outside the ledger transaction. Revalidate the input in the audit transaction before answering."""
    with calculating():
        deadline = time.monotonic() + 5
        with store.read_snapshot(db):
            data = _snapshot(db, registry, settings, day, actor, staff_id, patient_scope, allowed)
        controls = _controls(data, settings, {} if options is None else options)
        result = _calculate(data, settings, controls, deadline)
        with store.transaction(db):
            latest = _snapshot(db, registry, settings, day, actor, staff_id, patient_scope, allowed)
            if latest["version"] != data["version"]:
                raise store.Conflict("version_conflict")
            store.audit(db, actor, "route.plan", staff_id, None,
                        {"date": day, "visits": data["total"], "placed": result["placed"], "mode": controls["mode"]})
        return result
