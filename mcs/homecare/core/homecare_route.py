"""訪問の順序と移動時間を端末内で計算する。旧方式は明示的に渡されたスタブでの互換検証専用。"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict

from mcs_util import NoRedirect, no_proxy_opener, positive, strict_json
from safe_io import read_regular_nofollow
from homecare_records import clock_time, require_actor
from homecare_store import audit, in_values, transaction
from homecare_facilities import RESIDENT_ON
import homecare_links
import homecare_locations as locations
import homecare_roads as roads
import homecare_rounds
import homecare_scope
import homecare_visits as visits

GEOCODE_URL = "https://msearch.gsi.go.jp/address-search/AddressSearch"
OPTIMIZE_URL = "https://api.openrouteservice.org/optimization"
SERVICE_SECONDS = 20 * 60
WINDOW_SECONDS = 15 * 60   # a booked visit is reached within 15 minutes either side of its time
SAME_PLACE_METRES = 300    # several search results count as one place only when they lie this close
MAX_STOPS = 40
DAY_END = 24 * 3600        # the route, including the drive back, fits inside the visit day
_TIMEOUT = 15
_SETTINGS_LIMIT = 64 * 1024
_PRIVATE = "route settings must be a regular file readable only by its owner (chmod 600)"
_HOSTS = ("msearch.gsi.go.jp", "api.openrouteservice.org")


class RouteSettings:
    """An explicitly local private file. A legacy key can never enable routing on the server."""

    def __init__(self, path, *, server=False):
        # A symlink fails to open (OSError); the checks run on the opened descriptor, not on the path.
        raw, info = read_regular_nofollow(path, _SETTINGS_LIMIT, lambda: SystemExit(_PRIVATE),
                                         check_size=False, with_stat=True)
        if info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise SystemExit(_PRIVATE)
        if len(raw) > _SETTINGS_LIMIT:
            raise SystemExit("route settings file is too large")
        try:
            data = strict_json(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise SystemExit("route settings must be a JSON object") from None
        if not isinstance(data, dict):
            raise SystemExit("route settings must be a JSON object")
        self.region = self.office = None
        self.local = False
        self.state = "legacy"
        if "mode" in data:
            if data.get("mode") != "local" or set(data) - {"mode", "depart_time", "origin", "region_sha256"}:
                raise SystemExit("訪問ルートの設定には端末内計算の項目だけを指定してください。")
            depart = data.get("depart_time", "09:00")
            if not clock_time(depart):
                raise SystemExit("route settings depart_time must be HH:MM")
            self.local = True
            self.depart = _seconds(depart)
            self.state = "manual"
            if "origin" in data:
                try:
                    self.office = roads.point(data["origin"])
                except ValueError:
                    raise SystemExit("出発地の経度・緯度を確認してください。") from None
            if "region_sha256" in data:
                try:
                    self.region = roads.load(path, data["region_sha256"])
                except (OSError, ValueError, RecursionError, OverflowError):
                    self.state = "invalid_region"
                else:
                    self.state = "ready" if self.region.segments else "addresses"
            return
        key, origin = data.get("openrouteservice_key"), data.get("origin_address")
        if not isinstance(key, str) or not 10 <= len(key) <= 200 or not isinstance(origin, str) \
                or not 1 <= len(origin.strip()) <= 200:
            raise SystemExit("route settings need openrouteservice_key and origin_address")
        depart = data.get("depart_time", "09:00")
        if not clock_time(depart):
            raise SystemExit("route settings depart_time must be HH:MM")
        if not server:
            self.key, self.origin, self.depart = key, origin.strip(), _seconds(depart)


def _seconds(clock):
    hours, minutes = clock.split(":")
    return int(hours) * 3600 + int(minutes) * 60


def _clock(seconds):
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}"


def _fetch(request):
    """HTTPS to the two fixed hosts only: no proxy, no redirects."""
    url = urllib.parse.urlsplit(request.full_url)
    try:
        port = url.port
    except ValueError:
        raise ValueError("route_failed") from None
    if url.scheme != "https" or url.hostname not in _HOSTS or port not in (None, 443):
        raise ValueError("route_failed")
    with no_proxy_opener(NoRedirect()).open(request, timeout=_TIMEOUT) as response:
        return json.loads(response.read(2_000_000))


def geocode(address, *, fetch):
    """(lon, lat) when the search names one place inside Japan; None when it finds none or several apart.

    A search that cannot be reached or answers in an unexpected shape is a failure, not an unlocated address.
    """
    query = urllib.parse.urlencode({"q": address})
    try:
        found = fetch(urllib.request.Request(f"{GEOCODE_URL}?{query}", headers={"Accept": "application/json"}))
        points = [tuple(feature["geometry"]["coordinates"]) for feature in found]
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("route_failed") from None
    if not all(len(point) == 2 and all(type(v) in (int, float) for v in point) for point in points):
        raise ValueError("route_failed")
    if not points or not all(122 <= lon <= 154 and 20 <= lat <= 46 for lon, lat in points):
        return None
    scale = math.cos(math.radians(points[0][1]))
    # A partial address ("中央区") matches several towns; guessing one would route to the wrong place.
    if any(math.hypot((x - u) * 111_320 * scale, (y - v) * 110_540) > SAME_PLACE_METRES
           for i, (x, y) in enumerate(points) for u, v in points[i + 1:]):
        return None
    lon, lat = points[0]
    return float(lon), float(lat)


class _PlanLocations:
    """Keep patient-specific positions separate from this plan's searches, including misses."""

    def __init__(self, db, grouped, allowed=None):
        self.allowed = allowed
        self.searches = {}
        self.addresses = {}
        self.stop_counts = Counter()
        self.individuals = []
        self.pending_copies = []
        for rows in grouped.values():
            self.stop_counts.update({row["patient_id"] for row in rows})
            for patient in rows:
                address = (patient["address"] or "").strip()
                if address:
                    self.addresses[patient["patient_id"]] = address
        self.saved = {pid: (point, when) for pid, point, when in locations.saved_points(db, self.addresses)}
        self.patients = {pid: point for pid, (point, _) in self.saved.items()}

    def collect_individuals(self, db, item, *, fetch):
        """Look up uncovered addresses, keeping any same-stop copies out of the patient records."""
        ids = tuple(dict.fromkeys(row["patient_id"] for row in item["rows"]))
        self.individuals.append((item, ids))
        shared = {}
        points = set()
        for pid in ids:
            if pid not in self.saved:
                continue
            address = self.addresses[pid]
            point, when = self.saved[pid]
            points.add(point)
            if len(points) > 1:
                return  # No more addresses need to be sent for a stop already in conflict.
            if address not in shared or shared[address][1] < when:
                shared[address] = point, when

        for pid in ids:
            if pid in self.saved:
                continue
            candidate = shared.get(self.addresses.get(pid))
            if candidate is not None:
                if self.stop_counts[pid] == 1:
                    self.pending_copies.append((item, pid, *candidate))
                continue
            point = self.resolve_patient(db, pid, fetch=fetch)
            if point is not None:
                points.add(point)
                if len(points) > 1:
                    return

    def _assign_destinations(self):
        """Use only patients' own positions. Flag anyone provisionally routed to different places."""
        destinations = defaultdict(set)
        for item, ids in self.individuals:
            points = {self.patients.get(pid) for pid in ids}
            points.discard(None)
            item["point"] = points.pop() if len(points) == 1 else None
            if item["point"] is not None:
                for pid in ids:
                    if self.patients.get(pid) is None:
                        destinations[pid].add(item["point"])
        return {pid for pid, points in destinations.items() if len(points) > 1}

    def finalize_individuals(self, db, *, fetch):
        """Reconcile every visit before persisting any position inferred from another resident."""
        conflicts = self._assign_destinations()
        if conflicts:
            for pid in sorted(conflicts):
                self.resolve_patient(db, pid, fetch=fetch)
            conflicts = self._assign_destinations()
            for item, ids in self.individuals:
                if not conflicts.isdisjoint(ids):
                    item["point"] = None

        # A position that suffices for a stop may be unsafe to reuse on a later day.
        # Include conflicting evidence elsewhere in this plan, even a failed address match.
        if self.pending_copies:
            observed = defaultdict(set)
            for pid, point in self.patients.items():
                observed[self.addresses[pid]].add(point)
            for item, pid, point, when in self.pending_copies:
                if item["point"] == point and observed[self.addresses[pid]] == {point}:
                    self._save(db, pid, point, when)

    def resolve_patient(self, db, pid, *, fetch):
        """Use the patient's own position or a current search, including a previous miss."""
        if pid in self.patients:
            return self.patients[pid]
        address = self.addresses.get(pid)
        if not address:
            return None
        # The visits were chosen before the lookups; a patient unlinked since then is not sent out (#1206).
        if not homecare_links.patient_in_scope(db, pid, self.allowed):
            self.patients[pid] = None
            return None
        if address not in self.searches:
            self.searches[address] = (geocode(address, fetch=fetch), time.time())
        point, located_at = self.searches[address]
        if point is not None:
            self._save(db, pid, point, located_at)
        self.patients[pid] = point
        return point

    def _save(self, db, pid, point, located_at):
        # A lookup or a preceding stop can outlive the link authorizing this write.
        with transaction(db):
            if not homecare_links.patient_in_scope(db, pid, self.allowed):
                return
            db.execute("INSERT INTO patient_locations VALUES(?,?,?,?,?) ON CONFLICT(patient_id) DO UPDATE SET "
                       "address_sha256=excluded.address_sha256, lon=excluded.lon, lat=excluded.lat, "
                       "located_at=excluded.located_at",
                       (pid, locations.address_digest(self.addresses[pid]), *point, located_at))


def _located_facility(db, facility_id, address, *, fetch):
    row = db.execute("SELECT address_sha256,lon,lat FROM facility_locations WHERE facility_id=?",
                     (facility_id,)).fetchone()
    point = locations.cached_point(address, row)
    if point is not None:
        return point
    point = geocode(address, fetch=fetch)
    if point is not None:
        db.execute("INSERT INTO facility_locations VALUES(?,?,?,?,?) ON CONFLICT(facility_id) DO UPDATE SET "
                   "address_sha256=excluded.address_sha256, lon=excluded.lon, lat=excluded.lat, "
                   "located_at=excluded.located_at", (facility_id, locations.address_digest(address), *point, time.time()))
    return point


def _round(db, round_id):
    return dict(db.execute("SELECT r.round_id,r.start_time,r.facility_id,f.name AS facility_name,f.address "
                           "FROM visit_rounds r JOIN facilities f USING(facility_id) WHERE r.round_id=?",
                           (round_id,)).fetchone())


def _homes(db, day, patient_ids):
    """The facility each of ``patient_ids`` lives in on ``day``, for visits made one resident at a time."""
    ids = list(dict.fromkeys(patient_ids))
    if not ids:
        return {}
    marks, args = in_values(ids)
    rows = db.execute("SELECT r.patient_id,r.facility_id,f.address,f.name AS facility_name "
                      "FROM patient_residencies r "
                      f"JOIN facilities f USING(facility_id) WHERE {RESIDENT_ON} AND r.patient_id IN ({marks})",
                      (day, day, *args))
    return {row["patient_id"]: dict(row) for row in rows}


def _locate_stops(db, grouped, homes, *, fetch, allowed=None):
    """Resolve individual stops after any other visit that may locate the same patient."""
    cache = _PlanLocations(db, grouped, allowed)
    facilities = {}
    stops = []
    for rows in grouped.values():
        first = rows[0]
        round_row = _round(db, first["round_id"]) if first.get("round_id") else None
        home = None if round_row is not None else homes.get(first["patient_id"])
        facility = round_row or home
        address = (facility["address"] or "").strip() if facility is not None else ""
        item = {"rows": rows, "round": round_row, "home": home, "service": SERVICE_SECONDS * len(rows),
                "start_time": round_row["start_time"] if round_row is not None else first["start_time"]}
        if address:
            fid = facility["facility_id"]
            if fid not in facilities:
                # Both rounds and ordinary visits can use a facility address.
                # Recheck after the origin and any previous external lookups.
                if allowed is not None:
                    inside = homecare_links.in_scope_patient_ids(db, allowed)
                    if any(row["patient_id"] not in inside for row in rows):
                        continue
                facilities[fid] = _located_facility(db, fid, address, fetch=fetch)
            item["point"] = facilities[fid]
        elif round_row:
            residents = (cache.resolve_patient(db, row["patient_id"], fetch=fetch) for row in rows)
            item["point"] = next((point for point in residents if point is not None), None)
        else:
            cache.collect_individuals(db, item, fetch=fetch)
        stops.append(item)

    cache.finalize_individuals(db, fetch=fetch)
    return stops


def plan(db, settings, visit_date, *, actor, staff_id=None, patient_scope="all", fetch=None, allowed=None,
         registry=None, options=None):
    """The application always uses the local planner. No network default or fallback."""
    if fetch is None:
        if registry is None or settings is not None and not getattr(settings, "local", False):
            raise ValueError("route_unavailable")
        import homecare_local_route
        return homecare_local_route.plan(db, registry, settings, visit_date, actor=actor, staff_id=staff_id,
                                         patient_scope=patient_scope, allowed=allowed, options=options)
    if fetch is _fetch or getattr(settings, "local", False):
        raise ValueError("route_unavailable")
    return _compatibility_plan(db, settings, visit_date, actor=actor, staff_id=staff_id,
                               patient_scope=patient_scope, fetch=fetch, allowed=allowed)


def _day_stops(db, visit_date, *, actor, staff_id, patient_scope, allowed):
    """The day's routable visits grouped into stops, with the round visits that cannot be routed."""
    patients = homecare_links.compose_scope(homecare_links.in_scope_patient_ids(db, allowed),
                                            homecare_scope.visit_filter(db, patient_scope, actor=actor))
    day = [row for row in visits.for_day(db, visit_date)
           if row["status"] == "planned" and (staff_id is None or row["staff_id"] == staff_id)
           and (patients is None or row["patient_id"] in patients)]
    members = {row["visit_id"]: row["patient_id"] for row in day if row.get("round_id")}
    eligible = homecare_rounds.routable_visits(db, list(members))
    skipped = [visit_id for visit_id in members if visit_id not in eligible]
    exclusions = {}
    if skipped:
        exclusions["invalid_round_visits"] = skipped
        day = [row for row in day if not row.get("round_id") or row["visit_id"] in eligible]
    # A round is one stop however many residents it visits, so the cap counts stops, not visits.
    # Outside rounds, individual visits to residents of one facility share a stop when the same
    # staff member is booked at the same time — or neither visit is booked at all.  Different
    # times never share, and an unassigned visit is not a shared assignment.
    homes = _homes(db, visit_date, [row["patient_id"] for row in day if not row.get("round_id")])
    grouped = {}
    for row in day:
        if row.get("round_id"):
            key = ("round", row["round_id"])
        else:
            home = homes.get(row["patient_id"])
            if home is not None and row.get("staff_id") is not None:
                key = ("fvisit", home["facility_id"], row["staff_id"], row.get("start_time") or "")
            else:
                key = ("visit", row["visit_id"])
        grouped.setdefault(key, []).append(row)
    if len(grouped) > MAX_STOPS:
        raise ValueError("too_many_stops")
    return day, members, skipped, exclusions, homes, grouped


def _route_jobs(located):
    """The optimizer's jobs, the stops behind them by job number, and the visits without a usable address."""
    jobs, unlocated, placed = [], [], []
    for item in located:
        point = item["point"]
        if point is None:
            unlocated.extend(row["visit_id"] for row in item["rows"])
            continue
        placed.append(item)
        job = {"id": len(placed), "location": list(point), "service": item["service"]}
        if item["start_time"]:
            booked = _seconds(item["start_time"])
            job["time_windows"] = [[max(0, booked - WINDOW_SECONDS), min(DAY_END, booked + WINDOW_SECONDS)]]
        jobs.append(job)
    return placed, jobs, unlocated


def _optimized_steps(settings, origin, jobs, fetch):
    """Ask for one vehicle's order from the origin and back. Any other shape of answer is a failed route."""
    vehicle = {"id": 1, "profile": "driving-car", "start": list(origin), "end": list(origin),
               "time_window": [settings.depart, DAY_END]}
    body = json.dumps({"jobs": jobs, "vehicles": [vehicle]}).encode()
    request = urllib.request.Request(OPTIMIZE_URL, data=body, method="POST", headers={
        "Authorization": settings.key, "Content-Type": "application/json", "Accept": "application/json"})
    try:
        result = fetch(request)
        routes = result["routes"]
        if not isinstance(routes, list) or len(routes) > 1:
            raise ValueError("route_failed")
        # A successful empty answer means no visit could be placed; they all count as unscheduled.
        steps = routes[0]["steps"] if routes else []
        if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
            raise ValueError("route_failed")
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        raise ValueError("route_failed") from None
    return steps


def _timed_stops(steps, placed, depart):
    """The stops in driving order, refusing any answer whose times do not hold."""
    stops = []
    positions = set()
    previous_finish = depart
    for step in steps:
        kind = step.get("type")
        if kind in ("start", "end"):
            continue
        position = step.get("id") if kind == "job" else None
        waiting = step.get("waiting_time", 0)
        arrival = step.get("arrival")
        if type(position) is not int or not 1 <= position <= len(placed) or position in positions \
                or type(arrival) is not int or type(waiting) is not int or waiting < 0 \
                or not depart <= arrival <= DAY_END or arrival + waiting > DAY_END:
            raise ValueError("route_failed")
        positions.add(position)
        item = placed[position - 1]
        start = arrival + waiting
        if start < previous_finish or start + item["service"] > DAY_END:
            raise ValueError("route_failed")
        previous_finish = start + item["service"]
        if item["start_time"]:
            booked = _seconds(item["start_time"])
            if not max(0, booked - WINDOW_SECONDS) <= start <= min(DAY_END, booked + WINDOW_SECONDS):
                raise ValueError("route_failed")
        first = item["rows"][0]
        facility = item["round"] or item.get("home")
        multi = len({row["patient_id"] for row in item["rows"]}) > 1
        shared = facility is not None and (item["round"] is not None or multi)
        name = facility["facility_name"] if shared else first["patient_name"]
        # Arriving early means waiting for the booked window, so the shown time is when the visit can start.
        stops.append({"visit_id": first["visit_id"], "visit_ids": [row["visit_id"] for row in item["rows"]],
                      "round_id": first.get("round_id"), "patient_name": name, "visits": len(item["rows"]),
                      "patient_id": None if shared else first["patient_id"],
                      "facility_id": None if facility is None else facility["facility_id"],
                      "start_time": item["start_time"], "arrival": _clock(start),
                      "travel_seconds": step.get("duration")})
    return stops


def _compatibility_plan(db, settings, visit_date, *, actor, staff_id, patient_scope, fetch, allowed):
    """The day's planned visits in driving order from the starting address and back, with arrival estimates.

    A booked time is a window the route must meet. Visits without a usable address, and visits the route cannot
    reach in their window, are listed apart, never guessed into the route. Jobs carry positions, not ledger IDs.
    A restricted launch (``allowed``) plans only the visits of its own patients, so no other address is sent.
    """
    if settings is None:
        raise ValueError("route_unavailable")
    require_actor(db, actor)
    if staff_id is not None and not positive(staff_id):
        raise ValueError("bad_request")
    day, members, skipped, exclusions, homes, grouped = _day_stops(
        db, visit_date, actor=actor, staff_id=staff_id, patient_scope=patient_scope, allowed=allowed)
    # The request is recorded before the first address leaves this Mac: who asked, for which day and how
    # many visits.  No address, name or patient ID.
    with transaction(db):
        audit(db, actor, "route.plan", actor, None, {"date": visit_date, "visits": len(day)})
    if not day:
        return {"date": visit_date, "stops": [], "unlocated": [], "unscheduled": [], **exclusions}
    origin = geocode(settings.origin, fetch=fetch)
    if origin is None:
        raise ValueError("route_failed")
    located = _locate_stops(db, grouped, homes, fetch=fetch, allowed=allowed)
    if allowed is not None:
        # Check again just before the positions leave this Mac, with a short read and no write lock: a stop with
        # a patient unlinked during the lookups is dropped from the plan, not sent and not listed (#1206).
        inside = homecare_links.in_scope_patient_ids(db, allowed)
        located = [item for item in located if all(row["patient_id"] in inside for row in item["rows"])]
    placed, jobs, unlocated = _route_jobs(located)
    stops, unscheduled = [], []
    if jobs:
        stops = _timed_stops(_optimized_steps(settings, origin, jobs, fetch), placed, settings.depart)
        routed = {visit for stop in stops for visit in stop["visit_ids"]}
        unscheduled = [row["visit_id"] for item in placed for row in item["rows"] if row["visit_id"] not in routed]
    if allowed is not None and (jobs or skipped):
        # If permissions changed during optimization, removing a stop would
        # leave invalid timings for the rest. Never return that plan or its IDs.
        inside = homecare_links.in_scope_patient_ids(db, allowed)
        if (any(row["patient_id"] not in inside for item in located for row in item["rows"])
                or any(members[visit_id] not in inside for visit_id in skipped)):
            raise ValueError("project_not_allowed")
    return {"date": visit_date, "stops": stops, "unlocated": unlocated, "unscheduled": unscheduled, **exclusions}
