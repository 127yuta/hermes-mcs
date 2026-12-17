"""Order a day's planned visits with two external services, sending addresses only and only when asked.

Addresses go to the GSI address search (国土地理院) to become coordinates; coordinates go to
openrouteservice to order the visits by road. Names, IDs, notes and phone numbers are never sent. The feature
is off unless a private settings file names the openrouteservice key and the starting address.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.parse
import urllib.request
from collections import defaultdict

from mcs_util import NoRedirect, no_proxy_opener
from safe_io import read_regular_nofollow
from homecare_records import clock_time, require_actor
from homecare_store import audit, transaction
from homecare_facilities import RESIDENT_ON
import homecare_locations as locations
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
    """``{"openrouteservice_key", "origin_address", "depart_time"?}`` from a file only its owner can read."""

    def __init__(self, path):
        # A symlink fails to open (OSError); the checks run on the opened descriptor, not on the path.
        raw, info = read_regular_nofollow(path, _SETTINGS_LIMIT, lambda: SystemExit(_PRIVATE),
                                         check_size=False, with_stat=True)
        if info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise SystemExit(_PRIVATE)
        if len(raw) > _SETTINGS_LIMIT:
            raise SystemExit("route settings file is too large")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise SystemExit("route settings must be a JSON object") from None
        if not isinstance(data, dict):
            raise SystemExit("route settings must be a JSON object")
        key, origin = data.get("openrouteservice_key"), data.get("origin_address")
        if not isinstance(key, str) or not 10 <= len(key) <= 200 or not isinstance(origin, str) \
                or not 1 <= len(origin.strip()) <= 200:
            raise SystemExit("route settings need openrouteservice_key and origin_address")
        depart = data.get("depart_time", "09:00")
        if not clock_time(depart):
            raise SystemExit("route settings depart_time must be HH:MM")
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


def geocode(address, *, fetch=_fetch):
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

    def __init__(self, db, grouped):
        self.facilities = {}
        self.patients = {}
        self.searches = {}
        self.addresses = {}
        stops = defaultdict(set)
        for stop, rows in grouped.items():
            for patient in rows:
                address = (patient["address"] or "").strip()
                if address:
                    self.addresses[patient["patient_id"]] = address
                    stops[address].add(stop)

        # Decide before visiting any stop. A later resident may have a conflicting point.
        candidates = defaultdict(dict)
        for pid, point, located_at in locations.saved_points(db, self.addresses):
            self.patients[pid] = point
            address = self.addresses[pid]
            if len(stops[address]) == 1:
                points = candidates[address]
                points[point] = max(located_at, points.get(point, located_at))
        self.shared = {address: next(iter(points.items())) for address, points in candidates.items()
                       if len(points) == 1}

    def patient(self, db, patient, *, fetch):
        """Only an agreed point at one stop or a fresh search can fill a missing position."""
        pid = patient["patient_id"]
        if pid in self.patients:
            return self.patients[pid]
        address = self.addresses.get(pid)
        if not address:
            return None
        if not patient.get("round_id") and address in self.shared:
            point, located_at = self.shared[address]
        else:
            if address not in self.searches:
                self.searches[address] = (geocode(address, fetch=fetch), time.time())
            point, located_at = self.searches[address]
        if point is not None:
            db.execute("INSERT INTO patient_locations VALUES(?,?,?,?,?) ON CONFLICT(patient_id) DO UPDATE SET "
                       "address_sha256=excluded.address_sha256, lon=excluded.lon, lat=excluded.lat, "
                       "located_at=excluded.located_at", (pid, locations.address_digest(address), *point, located_at))
        self.patients[pid] = point
        return point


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
    rows = db.execute("SELECT r.patient_id,r.facility_id,f.address,f.name AS facility_name "
                      "FROM patient_residencies r "
                      f"JOIN facilities f USING(facility_id) WHERE {RESIDENT_ON} AND r.patient_id IN "
                      f"({','.join('?' * len(ids))})", (day, day, *ids))
    return {row["patient_id"]: dict(row) for row in rows}


def _stop_place(db, rows, facility, cache, *, fetch):
    """Prefer the registered facility address. A round otherwise uses the first located resident.

    For individual visits grouped by facility, staff and time, a shared destination is only
    inferred. All resident addresses that locate must agree on a single point.
    """
    address = (facility["address"] or "").strip() if facility is not None else ""
    if address:
        fid = facility["facility_id"]
        if fid not in cache.facilities:
            cache.facilities[fid] = _located_facility(db, fid, address, fetch=fetch)
        return cache.facilities[fid]
    destination = None
    for patient in rows:
        point = cache.patient(db, patient, fetch=fetch)
        if point is None:
            continue
        if patient.get("round_id"):
            return point
        if destination is not None and destination != point:
            return None
        destination = point
    return destination


def plan(db, settings, visit_date, *, actor, staff_id=None, patient_scope="all", fetch=_fetch):
    """The day's planned visits in driving order from the starting address and back, with arrival estimates.

    A booked time is a window the route must meet. Visits without a usable address, and visits the route cannot
    reach in their window, are listed apart, never guessed into the route. Jobs carry positions, not ledger IDs.
    """
    if settings is None:
        raise ValueError("route_unavailable")
    require_actor(db, actor)
    if staff_id is not None and type(staff_id) is not int:
        raise ValueError("bad_request")
    patients = homecare_scope.visit_filter(db, patient_scope, actor=actor)
    day = [row for row in visits.for_day(db, visit_date)
           if row["status"] == "planned" and (staff_id is None or row["staff_id"] == staff_id)
           and (patients is None or row["patient_id"] in patients)]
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
    # The request is recorded before the first address leaves this Mac: who asked, for which day and how
    # many visits.  No address, name or patient ID.
    with transaction(db):
        audit(db, actor, "route.plan", actor, None, {"date": visit_date, "visits": len(day)})
    if not day:
        return {"date": visit_date, "stops": [], "unlocated": [], "unscheduled": []}
    origin = geocode(settings.origin, fetch=fetch)
    if origin is None:
        raise ValueError("route_failed")
    jobs, unlocated, placed = [], [], []
    cache = _PlanLocations(db, grouped)
    for rows in grouped.values():
        first = rows[0]
        round_row = _round(db, first["round_id"]) if first.get("round_id") else None
        point = _stop_place(db, rows, round_row or homes.get(first["patient_id"]), cache, fetch=fetch)
        if point is None:
            unlocated.extend(row["visit_id"] for row in rows)
            continue
        item = {"rows": rows, "round": round_row, "service": SERVICE_SECONDS * len(rows),
                "home": None if round_row is not None else homes.get(first["patient_id"]),
                "start_time": round_row["start_time"] if round_row is not None else first["start_time"]}
        placed.append(item)
        job = {"id": len(placed), "location": list(point), "service": item["service"]}
        if item["start_time"]:
            booked = _seconds(item["start_time"])
            job["time_windows"] = [[max(0, booked - WINDOW_SECONDS), min(DAY_END, booked + WINDOW_SECONDS)]]
        jobs.append(job)
    stops, unscheduled = [], []
    if jobs:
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
        positions = set()
        previous_finish = settings.depart
        for step in steps:
            kind = step.get("type")
            if kind in ("start", "end"):
                continue
            position = step.get("id") if kind == "job" else None
            waiting = step.get("waiting_time", 0)
            arrival = step.get("arrival")
            if type(position) is not int or not 1 <= position <= len(placed) or position in positions \
                    or type(arrival) is not int or type(waiting) is not int or waiting < 0 \
                    or not settings.depart <= arrival <= DAY_END or arrival + waiting > DAY_END:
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
        routed = {visit for stop in stops for visit in stop["visit_ids"]}
        unscheduled = [row["visit_id"] for item in placed for row in item["rows"] if row["visit_id"] not in routed]
    return {"date": visit_date, "stops": stops, "unlocated": unlocated, "unscheduled": unscheduled}
