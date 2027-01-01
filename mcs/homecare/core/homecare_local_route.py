"""職員1人の当日の訪問を、端末内の道路または手入力の移動時間だけで試算する。"""
import bisect
from collections import defaultdict
from contextlib import contextmanager
from datetime import date
import threading
import time
from types import SimpleNamespace

import homecare_availability
import homecare_constraints as constraints
import homecare_preferences
import homecare_records as records
import homecare_roads as roads
import homecare_route_order
import homecare_rounds
import homecare_schedule as schedule
import homecare_settings
import homecare_store as store
import homecare_visit_map as visit_map
import homecare_visits as visits
from homecare_route import MAX_STOPS, WINDOW_SECONDS, _clock, _seconds
from mcs_util import positive

_CALCULATIONS = threading.BoundedSemaphore(1)
_WAIT_SECONDS = 5
_FIELDS = {"mode", "order", "version", "travel_minutes", "depart_time", "return_by", "break_start", "break_end",
           "lunch_return", "hold", "map_version", "pins"}
REVIEW_SECONDS = 300
_NOON = 12 * 3600
_LUNCH_SECONDS = 3600
_SENTINEL = (86400, 86400)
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


def _refusal(registry, row, item, patient, *, draft, eligible, qualified, weekday, workdays, protected):
    """Why this visit cannot be a stop at all, before any travel or time is considered."""
    return constraints.route_reason(constraints.evaluate(constraints.Placement(
        weekday=weekday, workdays=workdays, qualified=qualified,
        needed=registry.done_requires.get(row["kind"], ()), known_kind=row["kind"] in registry.visit_kinds,
        patient_status=patient["status"], absent=patient["absent"], place_active=item["active"],
        no_place=None if item["position"] else item["status"],
        started=bool(draft and row["start_time"]) and _seconds(row["start_time"]) < draft["cutoff"],
        round_undecided=bool(draft and row["round_id"]) and not row["start_time"],
        # Those who go along have plans this route does not know, so it neither sets nor moves the time.
        companions_undecided=bool(draft and row.get("companions")) and not row["start_time"],
        round_mismatch=bool(row["round_id"]) and row["visit_id"] not in eligible,
        progress_untimed=row["visit_id"] in protected and not row["start_time"])))


def _wishes(db, group, weekday, shares):
    """The start times that suit everyone at the stop, visited one after another, and the wishes behind them."""
    stored = [homecare_preferences.of_patient(db, row["patient_id"]) for row, _ in group]
    lower, upper = constraints.start_range(
        [(schedule.wish(pref), minutes * 60) for pref, minutes in zip(stored, shares)], weekday)
    return lower, upper, [(pref["preferred_weekdays"], pref["preferred_start"], pref["preferred_end"], pref["version"])
                          for pref in stored]


def _job(db, group, weekday, draft, companions, rules, protected):
    """Combine recorded spans once, and add separately booked or estimated minutes."""
    worked = [(a * 60, b * 60) for a, b in _intervals([span for _, _, span in companions if span])]
    first, item = group[0]
    # The members come first, so their shares give the order of the visits within the stop.
    stay = rules.stop([r for r, _ in group] + [row for row, _, span in companions if not span],
                      bool(first["round_id"] or item["facility_id"]))
    ids = [r["visit_id"] for r, _ in group]
    start = first["start_time"]
    if any(i["key"] != item["key"] or r["start_time"] != start for r, i in group):
        raise ValueError("route_failed")
    confirmed = any(r["time_confirmed"] for r, _ in group)
    # Moving some of the people met at one stop would silently split it.
    locked = bool(start and (confirmed or protected.intersection(ids) or draft and (
        not draft["flexible"] or first["round_id"] or len(group) > 1 or companions or ids[0] < 0
        or first.get("companions")
        or first["kind"] == draft["joint"])))
    lower, upper, wishes = _wishes(db, group, weekday, stay.shares)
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
           "service_seconds": stay.total * 60 + sum(b - a for a, b in worked), "minutes_source": stay.source,
           "worked": worked,
           "estimated": any(est for _, est, _ in companions) or any(r["planned_minutes"] is None for r, _ in group),
           "walk_seconds": item["walk_minutes"] * 60, "position": item["position"],
           "locked": locked, "urgent": bool(draft and draft["urgent"] in ids), "new": ids[0] < 0,
           "preferred": any(any(w[:3]) for w in wishes), "preferences": wishes, "outside_preference": outside}
    if len(wishes) == 1:
        job.update(preferred_start=wishes[0][1], preferred_end=wishes[0][2])
    if stay.repeated:
        job["minutes_review"] = True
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
    weekday, workdays = date.fromisoformat(day).weekday(), schedule.weekday_set(work["weekdays"])
    qualified = set(records.qualifications(db, staff_id))
    rows = [row for item in items.values() for row in item["visits"]]
    eligible = homecare_rounds.routable_visits(db, [r["visit_id"] for r in rows if r["round_id"]])
    progress = visits.progress(db, registry, [row["visit_id"] for row in rows])
    protected = {vid for vid, record in progress.items() if visits.under_way(record)}
    groups, excluded, revisions = defaultdict(list), [], []
    for item in items.values():
        members = {p["patient_id"]: p for p in item["members"]}
        for row in item["visits"]:
            vid = row["visit_id"]
            reason = _refusal(registry, row, item, members[row["patient_id"]], draft=draft, eligible=eligible,
                              qualified=qualified, weekday=weekday, workdays=workdays, protected=protected)
            # Setting out or arriving leaves the visit's own version unchanged. Nothing else recorded there matters here.
            record = progress.get(vid)
            revisions.append((vid, row["version"], item["version"], reason, record["phase"] if record else "planned"))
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
    rules = schedule.VisitRules(db)
    shared, booked = schedule.around_stops(
        db, registry, staff_id, day, {key: {r["visit_id"] for r, _ in group} for key, group in groups.items()},
        tolerance=WINDOW_SECONDS // 60, since=draft["cutoff"] // 60 if draft else 0, rules=rules)
    calendar = schedule.staff_commitments(db, registry, staff_id, day)
    commitments = [(a * 60, b * 60) for (a, b), _ in calendar]
    off_duty = _intervals((a * 60, b * 60) for (a, b), leave in calendar if leave)
    busy = commitments + [(a * 60, b * 60) for a, b in booked]
    jobs = [_job(db, group, weekday, draft, shared.get(key, ()), rules, protected) for key, group in groups.items()]
    jobs.sort(key=lambda job: (job["upper"], job["id"]))
    office = visit_map.origin(db, registry, settings)
    lunch_fallback = homecare_settings.lunch_fallback(db, registry)
    region = getattr(settings, "region", None)
    revision = visit_map.version((day, actor, staff_id, patient_scope, staff["version"], sorted(qualified),
                                  work, sorted(busy), off_duty, sorted(revisions, key=lambda r: r[0]), jobs, office, lunch_fallback, rules.inputs(),
                                  getattr(settings, "depart", None), region.digest if region else None))
    data = {"version": revision, "jobs": jobs, "excluded": excluded, "office": office, "work": work,
            "busy": busy, "commitments": commitments, "day": day, "staff": staff_id, "total": len(rows),
            "lunch_fallback": lunch_fallback, "off_duty": off_duty, "protected": protected,
            "sources": {r["visit_id"]: r for r in rows}, "map_version": visit_map.map_version(items, office, region)}
    if draft:
        data.update(items=items, draft=draft, planned_count=homecare_availability.planned_count(db, staff_id, day))
    return data


def _validate_pins(pins, jobs, explicit, mode):
    """Staff and relative-order pins for one recompute (#1160). A pin names only visits of this plan,
    the relative pins form no cycle, and an explicit order must already respect them. The staff pin is
    declarative in the single-staff editor: every visit of the plan belongs to this staff member, so the
    pin holds by construction; the cross-staff reassignment that consumes it is #699/#700."""
    empty = {"order": [], "staff": set()}
    if pins is None:
        return empty
    if not isinstance(pins, dict) or set(pins) - {"order", "staff"}:
        raise ValueError("bad_request")
    order_pins = pins.get("order", [])
    if (not isinstance(order_pins, list) or len(order_pins) > MAX_STOPS
            or not all(isinstance(pair, list) and len(pair) == 2 and all(type(i) is int for i in pair)
                       and pair[0] != pair[1] for pair in order_pins)):
        raise ValueError("bad_request")
    if len({tuple(pair) for pair in order_pins}) != len(order_pins):
        raise ValueError("bad_request")
    if any(a not in jobs or b not in jobs for a, b in order_pins):
        raise ValueError("bad_request")
    if explicit is not None and any(explicit.index(a) > explicit.index(b) for a, b in order_pins):
        raise ValueError("bad_request")
    # Kahn's algorithm: a cycle leaves nodes unplaced.
    forward = {}
    indegree = {}
    for a, b in order_pins:
        forward.setdefault(a, []).append(b)
        indegree[b] = indegree.get(b, 0) + 1
        indegree.setdefault(a, indegree.get(a, 0))
    queue = [node for node in indegree if not indegree[node]]
    placed = 0
    while queue:
        node = queue.pop()
        placed += 1
        for nxt in forward.get(node, []):
            indegree[nxt] -= 1
            if not indegree[nxt]:
                queue.append(nxt)
    if placed != len(indegree):
        raise ValueError("bad_request")
    staff = pins.get("staff", [])
    if not isinstance(staff, list) or len(staff) > MAX_STOPS or not all(type(i) is int for i in staff) \
            or len(set(staff)) != len(staff) or set(staff) - jobs.keys():
        raise ValueError("bad_request")
    if mode == "manual" and (order_pins or staff):
        raise ValueError("bad_request")
    return {"order": [tuple(pair) for pair in order_pins], "staff": set(staff)}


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
    pins = _validate_pins(options.get("pins"), jobs, order if "order" in options else None, mode)
    active = [jobs[i] for i in order if i not in hold]
    minutes = options.get("travel_minutes")
    if minutes is not None:
        if (mode != "manual" or not isinstance(minutes, list) or len(minutes) != len(active) + 1
                or any(type(n) is not int or not 0 <= n <= 720 for n in minutes)):
            raise ValueError("bad_request")
    return {"mode": mode, "fixed": "order" in options or mode == "manual", "start": start, "end": close,
            "rest": rest, "lunch": lunch and bool(rest), "automatic_break": automatic,
            "minutes": minutes, "jobs": active, "held": [jobs[i] for i in hold], "pins": pins}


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


def _intervals_tuple(busy):
    if not busy:
        return ()
    if len(busy) == 1:
        return (busy[0],)
    merged = []
    for a, b in sorted(busy):
        if merged and a <= merged[-1][1]:
            if b > merged[-1][1]:
                merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return tuple(merged)


def _merge_interval(sorted_busy, interval):
    if not sorted_busy:
        return (interval,)
    a, b = interval
    out = []
    inserted = False
    for x, y in sorted_busy:
        if y < a:
            out.append((x, y))
        elif b < x:
            if not inserted:
                out.append((a, b))
                inserted = True
            out.append((x, y))
        else:
            if x < a:
                a = x
            if y > b:
                b = y
    if not inserted:
        out.append((a, b))
    return tuple(out)


def _occupied_seconds(start, cursor, busy):
    occ = 0
    for a, b in busy:
        lo = start if start > a else a
        hi = cursor if cursor < b else b
        if hi > lo:
            occ += hi - lo
    return occ


def _build_cost_matrix(matrix, base, start_point, jobs):
    if matrix is None:
        return None, {}
    pts = [base]
    pt_to_idx = {base: 0}
    if start_point not in pt_to_idx:
        pt_to_idx[start_point] = len(pts)
        pts.append(start_point)
    for job in jobs:
        pos = job["position"]
        if pos is not None and pos not in pt_to_idx:
            pt_to_idx[pos] = len(pts)
            pts.append(pos)
    m_size = len(pts)
    cost_fn = matrix.cost
    cost_mat = [
        [None if (c := cost_fn(pts[a], pts[b])) is None else c[0] for b in range(m_size)]
        for a in range(m_size)
    ]
    return cost_mat, pt_to_idx


def _compile_job(job, pt_idx, home_sec):
    has_buf = "buffer_seconds" in job
    buf = job["buffer_seconds"] if has_buf else 0
    min_dur = job["walk_seconds"] * 2 + job["service_seconds"] + buf
    return (
        job["id"],                # 0
        pt_idx,                   # 1
        job["walk_seconds"],      # 2
        job["lower"],             # 3
        job["upper"],             # 4
        job["service_seconds"],   # 5
        has_buf,                  # 6
        buf,                      # 7
        bool(job["urgent"]),      # 8
        bool(job["start_time"]),  # 9
        home_sec,                 # 10
        min_dur,                  # 11
    )


def _run_suffix(compiled_order, start_idx, cursor, prev_idx, total_drive, urgent_at,
                base_idx, close, cost_mat, busy, busy_s, suffix_min, *, collect_begins=False):
    n = len(compiled_order)
    begins = [] if collect_begins else None

    for idx in range(start_idx, n):
        if cursor + suffix_min[idx] > close:
            return None
        cj = compiled_order[idx]
        pidx = cj[1]
        travel = cost_mat[prev_idx][pidx]
        if travel is None:
            return None
        walk = cj[2]
        lower = cj[3]
        upper = cj[4]
        service = cj[5]
        has_buf = cj[6]
        buf = cj[7]
        home_sec = cj[10]

        depart = cursor
        fitted = False
        for s_a, s_b in busy_s:
            if s_b <= depart:
                continue
            begin = depart + travel + walk
            if lower > begin:
                begin = lower
            if has_buf:
                begin = (begin + 59) // 60 * 60
            if begin > upper:
                break
            depart_site = begin + service + walk + buf
            if depart_site <= s_a:
                lv = depart_site
                for ba, bb in busy:
                    if lv < bb and lv + home_sec > ba:
                        lv = bb
                if lv + home_sec <= close:
                    fitted = True
                break
            if s_b > depart:
                depart = s_b

        if not fitted:
            return None

        total_drive += travel
        if cj[8] and urgent_at == 0:
            urgent_at = begin
        if collect_begins:
            begins.append((begin, cj))
        prev_idx = pidx
        cursor = depart_site

    if n == 0:
        return cursor, 0, urgent_at, begins
    bt = cost_mat[prev_idx][base_idx]
    if bt is None:
        raise ValueError("route_failed")
    lv = cursor
    for ba, bb in busy:
        if lv < bb and lv + bt > ba:
            lv = bb
    cursor = lv + bt
    total_drive += bt
    if cursor > close:
        return None
    return cursor, total_drive, urgent_at, begins


def _eval_office_break(compiled_order, base_idx, start_pt_idx, start, close, cost_mat,
                       base_busy, rest0, rest1, suffix_min):
    """Exact fast evaluation of morning=True, rest=(rest0, rest1) without worked spans."""
    busy = _merge_interval(base_busy, (rest0, rest1))
    busy_s = busy + (_SENTINEL,)
    cursor = start
    prev_idx = start_pt_idx
    morning = True
    lunch_arrival = None
    total_drive = 0
    last_to_lunch = False
    urgent_at = 0
    stop_count = 0
    missed = False

    for idx, cj in enumerate(compiled_order):
        pidx = cj[1]
        walk = cj[2]
        lower = cj[3]
        upper = cj[4]
        service = cj[5]
        has_buf = cj[6]
        buf = cj[7]
        home_sec = cj[10]

        limit = rest0 if morning else close
        if not morning and cursor + suffix_min[idx] > close:
            missed = True
            break

        travel = cost_mat[prev_idx][pidx]
        fitted = False
        if travel is not None:
            depart = cursor
            for s_a, s_b in busy_s:
                if s_b <= depart:
                    continue
                begin = depart + travel + walk
                if lower > begin:
                    begin = lower
                if has_buf:
                    begin = (begin + 59) // 60 * 60
                if begin > upper:
                    break
                depart_site = begin + service + walk + buf
                if depart_site <= s_a:
                    lv = depart_site
                    for ba, bb in busy:
                        if lv < bb and lv + home_sec > ba:
                            lv = bb
                    if lv + home_sec <= limit:
                        fitted = True
                    break
                if s_b > depart:
                    depart = s_b

        if not fitted and morning:
            if stop_count > 0 or prev_idx != base_idx:
                bt = cost_mat[prev_idx][base_idx]
                if bt is None:
                    raise ValueError("route_failed")
                lv = cursor
                for ba, bb in busy:
                    if lv < bb and lv + bt > ba:
                        lv = bb
                prev_idx = base_idx
                cursor = lv + bt
                total_drive += bt
                last_to_lunch = True
                if cursor > rest0:
                    return None
                lunch_arrival = cursor
            morning = False
            cursor = rest1
            if cursor + suffix_min[idx] > close:
                missed = True
                break
            travel = cost_mat[prev_idx][pidx]
            if travel is not None:
                depart = cursor
                for s_a, s_b in busy_s:
                    if s_b <= depart:
                        continue
                    begin = depart + travel + walk
                    if lower > begin:
                        begin = lower
                    if has_buf:
                        begin = (begin + 59) // 60 * 60
                    if begin > upper:
                        break
                    depart_site = begin + service + walk + buf
                    if depart_site <= s_a:
                        lv = depart_site
                        for ba, bb in busy:
                            if lv < bb and lv + home_sec > ba:
                                lv = bb
                        if lv + home_sec <= close:
                            fitted = True
                        break
                    if s_b > depart:
                        depart = s_b

        if not fitted:
            missed = True
            break

        total_drive += travel
        last_to_lunch = False
        if cj[8] and urgent_at == 0:
            urgent_at = begin
        stop_count += 1
        prev_idx = pidx
        cursor = depart_site

    if stop_count == 0:
        cursor = start
        total_drive = 0
    elif last_to_lunch:
        cursor = lunch_arrival
    else:
        bt = cost_mat[prev_idx][base_idx]
        if bt is None:
            raise ValueError("route_failed")
        lv = cursor
        for ba, bb in busy:
            if lv < bb and lv + bt > ba:
                lv = bb
        cursor = lv + bt
        total_drive += bt
    if cursor > close:
        return None
    return missed, cursor, total_drive, urgent_at, stop_count


class _RouteEvaluator:
    """Exact fast evaluator for arrange() when no job carries worked spans."""

    def __init__(self, data, opts, cost_mat, base_idx, start_pt_idx, compiled_by_id,
                 base_busy, late, deadline):
        self.cost_mat = cost_mat
        self.base_idx = base_idx
        self.start_pt_idx = start_pt_idx
        self.compiled_by_id = compiled_by_id
        self.base_busy = base_busy
        self.base_busy_s = base_busy + (_SENTINEL,)
        self.late = late
        self.deadline = deadline
        self.start = opts["start"]
        self.close = opts["end"]
        self.automatic = opts["automatic_break"]
        self.rest = opts["rest"]
        self.lunch = opts["lunch"]
        self.work_end = _seconds(data["work"]["end_time"])
        self.nearby = data["lunch_fallback"] == "near_stop"
        self.noon_blocked = _leave(_NOON, _LUNCH_SECONDS, base_busy) != _NOON
        self.morning_blocked = _leave(self.start, 1, base_busy) >= _NOON
        if start_pt_idx != base_idx:
            bt = cost_mat[start_pt_idx][base_idx]
            self.start_return = None if bt is None else _leave(self.start, bt, base_busy) + bt
            self.start_return_drive = bt
        else:
            self.start_return = self.start
            self.start_return_drive = 0
        self._cached_base_ids = None
        self._cached_prefix = None

    def _compute_direct_partial(self, c_trial, reuse_prefix=None, reuse_len=0):
        n = len(c_trial)
        cost_mat = self.cost_mat
        busy = self.base_busy
        busy_s = self.base_busy_s
        close = self.close

        suffix_min = [0] * n
        acc = 0
        for i in range(n - 1, -1, -1):
            acc += c_trial[i][11]
            suffix_min[i] = acc

        if reuse_len > 0 and reuse_prefix is not None:
            p_leaves, p_begins, p_drives, p_urgents, p_rets, p_max_rets = reuse_prefix
            rl = min(reuse_len, len(p_leaves))
            leaves = p_leaves[:rl]
            begins = p_begins[:rl]
            drives = p_drives[:rl]
            urgents = p_urgents[:rl]
            rets = p_rets[:rl]
            max_rets = p_max_rets[:rl]
            cursor = leaves[rl - 1] if rl > 0 else self.start
            prev_idx = c_trial[rl - 1][1] if rl > 0 else self.start_pt_idx
            total_drive = drives[rl - 1] if rl > 0 else 0
            urgent_at = urgents[rl - 1] if rl > 0 else 0
            max_ret = max_rets[rl - 1] if rl > 0 else 0
            start_i = rl
        else:
            leaves, begins, drives, urgents, rets, max_rets = [], [], [], [], [], []
            cursor = self.start
            prev_idx = self.start_pt_idx
            total_drive = 0
            urgent_at = 0
            max_ret = 0
            start_i = 0

        missed = False
        for idx in range(start_i, n):
            cj = c_trial[idx]
            pidx = cj[1]
            travel = cost_mat[prev_idx][pidx]
            if travel is None:
                missed = True
                break
            walk = cj[2]
            lower = cj[3]
            upper = cj[4]
            service = cj[5]
            has_buf = cj[6]
            buf = cj[7]
            home_sec = cj[10]

            depart = cursor
            fitted = False
            ret_time = 0
            for s_a, s_b in busy_s:
                if s_b <= depart:
                    continue
                begin = depart + travel + walk
                if lower > begin:
                    begin = lower
                if has_buf:
                    begin = (begin + 59) // 60 * 60
                if begin > upper:
                    break
                depart_site = begin + service + walk + buf
                if depart_site <= s_a:
                    lv = depart_site
                    for ba, bb in busy:
                        if lv < bb and lv + home_sec > ba:
                            lv = bb
                    ret_time = lv + home_sec
                    if ret_time <= close:
                        fitted = True
                    break
                if s_b > depart:
                    depart = s_b

            if not fitted:
                missed = True
                break

            total_drive += travel
            if cj[8] and urgent_at == 0:
                urgent_at = begin
            if ret_time > max_ret:
                max_ret = ret_time
            leaves.append(depart_site)
            begins.append(begin)
            drives.append(total_drive)
            urgents.append(urgent_at)
            rets.append(ret_time)
            max_rets.append(max_ret)
            prev_idx = pidx
            cursor = depart_site

        k = len(leaves)
        if k == 0:
            fin = self.start
            total_drive = 0
        else:
            fin = rets[k - 1]
            total_drive += c_trial[k - 1][10]
        if fin > close:
            return None
        return missed, fin, total_drive, urgent_at, leaves, begins, drives, urgents, rets, max_rets, suffix_min

    def prepare_base(self, base_order):
        if not base_order:
            self._cached_base_ids = ()
            self._cached_prefix = None
            return
        ids = tuple(j["id"] for j in base_order)
        if ids == self._cached_base_ids:
            return
        c_base = [self.compiled_by_id[jid] for jid in ids]
        res = self._compute_direct_partial(c_base)
        if res is not None:
            self._cached_base_ids = ids
            self._cached_prefix = (res[4], res[5], res[6], res[7], res[8], res[9])
        else:
            self._cached_base_ids = None
            self._cached_prefix = None

    def __call__(self, trial, *, reuse_len=0):
        if time.monotonic() >= self.deadline:
            raise ValueError("route_timeout")
        if not trial:
            return 0, False, 0, 0, self.start
        c_trial = [self.compiled_by_id[j["id"]] for j in trial]
        if not self.automatic:
            return self._eval_fixed_break(c_trial)
        return self._eval_auto(c_trial, reuse_len=reuse_len)

    def _eval_fixed_break(self, c_trial):
        n = len(c_trial)
        smin = [0] * n
        acc = 0
        for i in range(n - 1, -1, -1):
            acc += c_trial[i][11]
            smin[i] = acc
        if self.rest and self.lunch:
            res = _eval_office_break(
                c_trial, self.base_idx, self.start_pt_idx, self.start, self.close, self.cost_mat,
                self.base_busy, self.rest[0], self.rest[1], smin,
            )
            if res is None or res[0]:
                return None
            _, fin, drv, urg, _ = res
            occ = _occupied_seconds(self.start, fin, _merge_interval(self.base_busy, self.rest))
            return urg, False, fin - self.start - occ, drv, fin
        b_use = _merge_interval(self.base_busy, self.rest) if self.rest else self.base_busy
        b_use_s = b_use + (_SENTINEL,)
        suf = _run_suffix(
            c_trial, 0, self.start, self.start_pt_idx, 0, 0,
            self.base_idx, self.close, self.cost_mat, b_use, b_use_s, smin,
        )
        if suf is None:
            return None
        fin, drv, urg, _ = suf
        occ = _occupied_seconds(self.start, fin, b_use)
        return urg, False, fin - self.start - occ, drv, fin

    def _eval_auto(self, c_trial, *, reuse_len=0):
        base_idx = self.base_idx
        start_pt_idx = self.start_pt_idx
        start = self.start
        close = self.close
        busy = self.base_busy
        cost_mat = self.cost_mat
        nearby = self.nearby
        late = self.late
        n = len(c_trial)

        urgent = c_trial[0][8] and self.morning_blocked

        best_score = None
        best_stops = -1
        if not self.noon_blocked:
            smin = [0] * n
            acc = 0
            for i in range(n - 1, -1, -1):
                acc += c_trial[i][11]
                smin[i] = acc
            b_res = _eval_office_break(
                c_trial, base_idx, start_pt_idx, start, close, cost_mat,
                busy, self.rest[0], self.rest[1], smin,
            )
            if b_res is not None:
                b_missed, b_fin, b_drv, b_urg, b_cnt = b_res
                best_stops = b_cnt
                if not b_missed:
                    occ = _occupied_seconds(start, b_fin, _merge_interval(busy, self.rest))
                    best_score = (b_urg, False, b_fin - start - occ, b_drv, b_fin)
                    if not urgent:
                        return best_score

        direct = self._compute_direct_partial(
            c_trial,
            reuse_prefix=self._cached_prefix if reuse_len > 0 else None,
            reuse_len=reuse_len,
        )
        if direct is None:
            return best_score

        d_missed, d_fin, d_drv, d_urg, leaves, begins, drives, urgents, return_times, max_returns, suffix_min = direct
        d_stops = len(leaves)

        if self.noon_blocked:
            if not d_missed and d_fin <= _NOON:
                occ = _occupied_seconds(start, d_fin, _merge_interval(busy, self.rest))
                best_score = (d_urg, False, d_fin - start - occ, d_drv, d_fin)
                if not urgent:
                    return best_score
            elif not urgent and d_missed and not nearby and (d_stops == 0 or max_returns[d_stops - 1] <= _NOON):
                # When noon is blocked, _with_lunch still retains `best` if it finishes <= _NOON.
                # If the missed stop also fails at 13:00 from the office, best has len == d_stops and returns None.
                if d_stops > 0 or start_pt_idx == base_idx or (
                        self.start_return is not None and self.start_return <= _NOON):
                    b_res = _eval_office_break(
                        c_trial, base_idx, start_pt_idx, start, close, cost_mat,
                        busy, self.rest[0], self.rest[1], suffix_min,
                    )
                    if b_res is not None and b_res[1] <= _NOON and d_stops <= b_res[4]:
                        return None

        if not urgent and best_stops >= 0 and d_stops <= best_stops:
            return best_score

        if nearby and d_missed:
            return best_score

        times = set()
        for a, b in busy:
            if a >= _NOON + _LUNCH_SECONDS:
                break
            if b > _NOON:
                early = a // 60 * 60 - _LUNCH_SECONDS
                if start <= early and _leave(early, _LUNCH_SECONDS, busy) == early:
                    times.add(early)

        for index in range(d_stops + 1):
            if index == 0:
                lv, pidx = start, start_pt_idx
            else:
                lv, pidx = leaves[index - 1], c_trial[index - 1][1]
            if not nearby:
                if index > 0:
                    lv = return_times[index - 1]
                    pidx = base_idx
                else:
                    if self.start_return is None:
                        continue
                    lv = self.start_return
                    pidx = base_idx
            ceil_lv = (lv + 59) // 60 * 60
            b_cand = _leave(_NOON if _NOON > ceil_lv else ceil_lv, _LUNCH_SECONDS, busy)
            times.add(b_cand)
            if index == d_stops:
                continue
            cj = c_trial[index]
            onward = cost_mat[pidx][cj[1]]
            if onward is not None:
                latest = cj[4] - cj[2] - onward
                early = latest // 60 * 60 - _LUNCH_SECONDS
                if lv <= early < _NOON <= early + _LUNCH_SECONDS and _leave(early, _LUNCH_SECONDS, busy) == early:
                    times.add(early)
        if not nearby:
            times.discard(_NOON)

        lunch_candidates = sorted(times, key=lambda t: (abs(t - _NOON), t < _NOON))
        failed_min_begin = {}
        work_end = self.work_end

        for begin in lunch_candidates:
            if time.monotonic() >= self.deadline:
                raise ValueError("route_timeout")
            end = begin + _LUNCH_SECONDS
            if end > work_end or (end > close and nearby):
                continue

            if not nearby:
                m = bisect.bisect_right(max_returns, begin)
                if m == n:
                    fin = return_times[n - 1]
                    if _NOON < fin <= begin:
                        ceil_fin = (fin + 59) // 60 * 60
                        if begin != _leave(ceil_fin, _LUNCH_SECONDS, busy):
                            continue
                        bad = False
                        for k in range(n):
                            if begins[k] >= _NOON + _LUNCH_SECONDS and not (urgent and c_trial[k][8]):
                                if not (late and c_trial[k][9]):
                                    bad = True
                                    break
                        if bad:
                            continue
                    drv = drives[n - 1] + c_trial[n - 1][10]
                    urg = urgents[n - 1]
                    occ = _occupied_seconds(start, fin, _merge_interval(busy, (begin, end)))
                    c_score = (urg, begin != _NOON, fin - start - occ, drv, fin)
                    if not urgent:
                        return c_score
                    if best_score is None or c_score < best_score:
                        best_score = c_score
                    continue

                if m == 0 and start_pt_idx != base_idx:
                    if self.start_return is None:
                        raise ValueError("route_failed")
                    if self.start_return > begin:
                        continue
                if end + suffix_min[m] > close:
                    continue
                prev_fail = failed_min_begin.get(m)
                if prev_fail is not None and begin >= prev_fail:
                    continue

                drv_p = drives[m - 1] + c_trial[m - 1][10] if m > 0 else self.start_return_drive
                urg_p = urgents[m - 1] if m > 0 else 0
                busy_r = _merge_interval(busy, (begin, end))
                busy_rs = busy_r + (_SENTINEL,)
                cand = _run_suffix(
                    c_trial, m, end, base_idx, drv_p, urg_p,
                    base_idx, close, cost_mat, busy_r, busy_rs, suffix_min, collect_begins=True,
                )
                if cand is None:
                    if prev_fail is None or begin < prev_fail:
                        failed_min_begin[m] = begin
                    continue
                fin, drv, urg, aft_begins = cand
                if _NOON < fin <= begin:
                    ceil_fin = (fin + 59) // 60 * 60
                    if begin != _leave(ceil_fin, _LUNCH_SECONDS, busy):
                        continue
                    bad = False
                    for k in range(m):
                        if begins[k] >= _NOON + _LUNCH_SECONDS and not (urgent and c_trial[k][8]):
                            if not (late and c_trial[k][9]):
                                bad = True
                                break
                    if not bad:
                        for sb, cj in aft_begins:
                            if sb >= _NOON + _LUNCH_SECONDS and not (urgent and cj[8]):
                                if not (late and cj[9]):
                                    bad = True
                                    break
                    if bad:
                        continue
                occ = _occupied_seconds(start, fin, busy_r)
                c_score = (urg, begin != _NOON, fin - start - occ, drv, fin)
                if not urgent:
                    return c_score
                if best_score is None or c_score < best_score:
                    best_score = c_score
            else:
                m = bisect.bisect_right(leaves, begin)
                if m == n:
                    busy_r = _merge_interval(busy, (begin, end))
                    home = c_trial[n - 1][10]
                    fin = _leave(leaves[n - 1], home, busy_r) + home
                    if fin > close or (_NOON < fin <= begin):
                        continue
                    drv = drives[n - 1] + home
                    urg = urgents[n - 1]
                    occ = _occupied_seconds(start, fin, busy_r)
                    c_score = (urg, True, fin - start - occ, drv, fin)
                    if not urgent:
                        return c_score
                    if best_score is None or c_score < best_score:
                        best_score = c_score
                    continue

                if end + suffix_min[m] > close:
                    continue
                prev_fail = failed_min_begin.get(m)
                if prev_fail is not None and begin >= prev_fail:
                    continue
                busy_r = _merge_interval(busy, (begin, end))
                busy_rs = busy_r + (_SENTINEL,)
                if m > 0:
                    cur_m = leaves[m - 1]
                    prev_m = c_trial[m - 1][1]
                    drv_m = drives[m - 1]
                    urg_m = urgents[m - 1]
                else:
                    cur_m = start
                    prev_m = start_pt_idx
                    drv_m = 0
                    urg_m = 0
                suf = _run_suffix(
                    c_trial, m, cur_m, prev_m, drv_m, urg_m,
                    base_idx, close, cost_mat, busy_r, busy_rs, suffix_min,
                )
                if suf is None:
                    if prev_fail is None or begin < prev_fail:
                        failed_min_begin[m] = begin
                    continue
                fin, drv, urg, _ = suf
                if _NOON < fin <= begin:
                    continue
                occ = _occupied_seconds(start, fin, busy_r)
                c_score = (urg, True, fin - start - occ, drv, fin)
                if not urgent:
                    return c_score
                if best_score is None or c_score < best_score:
                    best_score = c_score

        return best_score


def calculate(data, settings, options, deadline):
    """Order the stops (or keep the given order), and account for every visit left out."""
    matrix = _matrix(data, settings, options["mode"], options["jobs"], deadline)
    base = data["office"]
    start_point = data.get("start_point") or base
    cost_mat, pt_to_idx = _build_cost_matrix(matrix, base, start_point, options["jobs"])
    plan = _fit_route(data, options, matrix, deadline, late=False, cost_mat=cost_mat, pt_to_idx=pt_to_idx)
    unavailable = False
    if options["automatic_break"] and (plan is None or plan.missed_booking):
        if data["lunch_fallback"] == "shift_return":
            # Compare complete plans. Restoring a dropped booking's slot can invalidate later drives.
            other = _fit_route(data, options, matrix, deadline, late=True, cost_mat=cost_mat, pt_to_idx=pt_to_idx)
            if other and (plan is None or (other.confirmed, other.booked) > (plan.confirmed, plan.booked)):
                plan = other
        # An announced appointment must remain visible if lunch alone prevents it. Never
        # drop a break for an untimed stop or allow this diagnostic timetable to be applied.
        if (plan is None or plan.missed_confirmed) and any(job["time_confirmed"] for job in options["jobs"]):
            direct = _fit_route(data, {**options, "automatic_break": False, "rest": None, "lunch": False},
                                matrix, deadline, late=False, cost_mat=cost_mat, pt_to_idx=pt_to_idx)
            if direct and direct.trip.finish > _NOON and direct.confirmed > (plan.confirmed if plan else 0):
                plan, unavailable = direct, True
    if plan is None:
        raise ValueError("route_failed")
    return _report(data, options, matrix, plan, break_unavailable=unavailable)


def _confirmed_count(data, jobs):
    # A shared stop is locked even if only one of the residents was promised a time.
    return sum(bool(data["sources"][vid]["time_confirmed"]) for job in jobs for vid in job["visit_ids"])


def _fit_route(data, options, matrix, deadline, *, late, cost_mat=None, pt_to_idx=None):
    """Refit a single lunch policy to completion, keeping its exclusions and reserved slots private."""
    base, manual = data["office"], options["minutes"]
    start_point = data.get("start_point") or base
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
            reason = _no_access(matrix, start_point, job["position"], base)
        if reason:
            drop(job, reason)
        else:
            jobs.append(job)

    # A timed appointment can drop out after checking the road or the arrival window.
    # Reserve its original slot and refit the remaining route, reusing the same road matrix.
    # Each repeat removes at least one stop. Manual plans are all-or-nothing.
    bookings = sum(job["visits"] for job in jobs if job["start_time"])
    promised = _confirmed_count(data, jobs)
    base_idx = pt_to_idx.get(base, 0) if pt_to_idx else 0
    start_pt_idx = pt_to_idx.get(start_point, 0) if pt_to_idx else 0
    compiled_by_id = {}
    can_fast = (cost_mat is not None and pt_to_idx is not None
                and not any(job["worked"] for job in jobs))
    if can_fast:
        for job in jobs:
            pidx = pt_to_idx[job["position"]]
            compiled = _compile_job(job, pidx, cost_mat[pidx][base_idx])
            if compiled[11] == 0:
                can_fast = False
                break
            compiled_by_id[job["id"]] = compiled
    while True:
        busy = data["busy"] + [span for job in reserved for span in [_slot(job), *job["worked"]]]
        missed = {}
        order = jobs
        if not options["fixed"]:
            if can_fast:
                evaluator = _RouteEvaluator(
                    data, options, cost_mat, base_idx, start_pt_idx, compiled_by_id,
                    _intervals_tuple(busy), late, deadline,
                )
                order = homecare_route_order.arrange(jobs, evaluator, options.get("pins", {}).get("order", ()))
            else:
                order = homecare_route_order.arrange(jobs, lambda trial: _score(drive(trial, busy), options["start"]),
                                                        options.get("pins", {}).get("order", ()))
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
    stop_ids = [s.job["id"] for s in trip.stops]
    positions = {job_id: i for i, job_id in enumerate(stop_ids)}
    broken = [{"before": a, "after": b} for a, b in options.get("pins", {}).get("order", ())
              if a in positions and b in positions and positions[a] > positions[b]]
    if broken:
        # A pin is a hard constraint: the solver never produces one, so this is a defect, not a plan.
        raise ValueError("route_failed")
    pins = options.get("pins", {})
    dropped = [{"before": a, "after": b, "missing": b if a in positions else a}
               for a, b in pins.get("order", ()) if (a in positions) != (b in positions)]
    return {"date": data["day"], "staff_id": data["staff"], "version": data["version"], "mode": mode,
            "ready": bool(stops) and not excluded and not break_unavailable, "break_unavailable": break_unavailable,
            "targets": data["total"], "placed": len(placed),
            "departure": _clock(start), "return_at": legs[-1]["arrival"] if stops else None,
            "stops": stops, "legs": legs, "break_info": _break_info(data, options, trip, pause),
            "choices": [_public(job) for job in data["jobs"]],
            "unlocated": [r["visit_id"] for r in excluded if r["reason"] in _LOCATION_REASONS],
            "unscheduled": [r["visit_id"] for r in excluded if r["reason"] not in untimely],
            "invalid_round_visits": [r["visit_id"] for r in excluded if r["reason"] == "invalid_round"],
            "excluded": excluded,
            "pins": {"order": [list(pair) for pair in pins.get("order", ())],
                     "staff": sorted(pins.get("staff", ())), "dropped": dropped},
            "totals": {"elapsed_seconds": elapsed, "travel_seconds": driving,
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
