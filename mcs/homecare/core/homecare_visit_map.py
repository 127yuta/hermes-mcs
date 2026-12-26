"""訪問日の入居先と閲覧範囲から、地図・ルート共通の訪問先と確認済み地点を作る。"""
from collections import defaultdict
from contextlib import nullcontext
import hashlib
import json
import time

import homecare_absences as absences
import homecare_facilities as facilities
import homecare_links as links
import homecare_locations as locations
import homecare_records as records
import homecare_roads as roads
import homecare_scope
import homecare_settings
import homecare_store as store
import homecare_visits as visits
from mcs_util import positive

MAX_TARGETS = 2500


def require_access(db, registry, actor):
    """Active administrators and staff qualified for visits in an enabled module."""
    if records.actor_is_admin(db, actor):
        return True
    qualified = {code for codes in registry.done_requires.values() for code in codes}
    if not qualified.intersection(records.qualifications(db, actor)):
        raise ValueError("not_qualified")
    return False


def version(values):
    """A deterministic input revision. Viewing the map must not itself change the revision."""
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def origin(db, registry, settings):
    if getattr(settings, "office", None):
        return settings.office
    position = homecare_settings.office_coordinates(db, registry)
    if position is not None:
        try:
            return roads.point(position[::-1])
        except ValueError:
            return None
    return None


def _point_rows(db, keys, column):
    if not keys:
        return {}
    marks, values = store.in_values(keys)
    # The column comes only from the two literal calls in targets().
    return {row[column]: dict(row) for row in db.execute(
        f"SELECT * FROM visit_points WHERE point_id IN (SELECT MAX(point_id) FROM visit_points"
        f" WHERE {column} IN ({marks}) GROUP BY {column})", values)}


def _position(target, saved):
    status = "missing_address" if not target["address"] else "missing"
    target.update(position=None, purpose=None, walk_minutes=0, confirmed_at=None)
    if saved and saved["purpose"] != "withdrawn" and target["address"]:
        point = locations.confirmed_point(target["address"], saved)
        if point is None:
            status = "stale"
        else:
            status = "confirmed"
            target.update(position=point, purpose=saved["purpose"],
                          walk_minutes=saved["walk_minutes"], confirmed_at=saved["confirmed_at"])
    target["status"] = status
    target["version"] = version((target["key"], target["address"], target["owner_version"], status,
                                 saved["point_id"] if saved else None,
                                 [(p["patient_id"], p["version"], p["stay"]) for p in target["members"]]))


def patient_ids(db, actor, day, patient_scope, allowed):
    """The same launch boundary and visit-day residency filter for the map, candidates and final plan."""
    selected = None if patient_scope == "all" else homecare_scope.scope_patients(
        db, patient_scope, actor=actor, today=day)
    return links.compose_scope(links.in_scope_patient_ids(db, allowed), selected)


def planned(db, registry, day, staff_id, patients, *, manual=False, joined=False):
    """The day's planned appointments in scope. ``manual`` selects those whose place is agreed each time instead.
    ``joined`` adds, with that mark, the visits ``staff_id`` only goes along on: a route keeps their time but not their place."""
    found = []
    for row in visits.for_day(db, day):
        if (row["status"] != "planned" or (row["kind"] in registry.manual_destinations) != manual
                or patients is not None and row["patient_id"] not in patients):
            continue
        if staff_id is None or row["staff_id"] == (None if staff_id == "none" else staff_id):
            found.append(row)
        elif joined and any(entry["staff_id"] == staff_id for entry in row.get("companions", ())):
            found.append({**row, "joined": True})
    return found


def targets(db, registry, actor, day, *, allowed, patient_scope="all", staff_id=None, population="visits", additions=(),
            joined=False):
    """Read within the caller's snapshot. Only a visible resident can introduce a facility."""
    require_access(db, registry, actor)
    if (not records.calendar_date(day) or population not in ("visits", "patients")
            or staff_id is not None and staff_id != "none" and not positive(staff_id)):
        raise ValueError("bad_request")
    patients = patient_ids(db, actor, day, patient_scope, allowed)
    by_patient = defaultdict(list)
    for row in planned(db, registry, day, staff_id, patients, joined=joined):
        by_patient[row["patient_id"]].append(row)
    for row in additions:
        if row["kind"] in registry.manual_destinations:
            raise ValueError("bad_request")
        if patients is not None and row["patient_id"] not in patients:
            raise ValueError("project_not_allowed")
        by_patient[row["patient_id"]].append(row)
    planned_only = population == "visits" or staff_id is not None
    clause, values = links.patients_clause(set(by_patient) if planned_only else patients, "p.patient_id")
    active = "" if planned_only else " AND p.status!='ended'"
    rows = db.execute(
        "SELECT p.patient_id,p.version,p.name,p.address,p.status,r.facility_id,r.residency_id AS stay,"
        " f.name AS facility_name,f.address AS facility_address,f.version AS facility_version,f.active AS facility_active"
        " FROM patients p LEFT JOIN patient_residencies r ON r.patient_id=p.patient_id AND "
        + facilities.RESIDENT_ON + " LEFT JOIN facilities f USING(facility_id) WHERE 1" + active + clause
        + " ORDER BY p.patient_id LIMIT ?", (day, day, *values, MAX_TARGETS + 1)).fetchall()
    if len(rows) > MAX_TARGETS:
        raise ValueError("payload_too_large")
    away = absences.active_on(db, day, [r["patient_id"] for r in rows])
    result = {}
    for row in rows:
        pid, fid = row["patient_id"], row["facility_id"]
        key = f"f-{fid}" if fid else f"p-{pid}"
        if key not in result:
            result[key] = {"key": key, "facility_id": fid, "patient_id": None if fid else pid,
                           "name": row["facility_name"] if fid else row["name"],
                           "address": ((row["facility_address"] if fid else row["address"]) or "").strip(),
                           "owner_version": row["facility_version"] if fid else row["version"],
                           "active": bool(row["facility_active"]) if fid else row["status"] == "active",
                           "members": [], "visits": []}
        item = result[key]
        item["members"].append({"patient_id": pid, "name": row["name"], "status": row["status"],
                                "version": row["version"], "stay": row["stay"], "absent": pid in away})
        item["visits"].extend(by_patient[pid])
    homes = _point_rows(db, [item["patient_id"] for item in result.values() if item["patient_id"]], "patient_id")
    sites = _point_rows(db, [item["facility_id"] for item in result.values() if item["facility_id"]], "facility_id")
    for item in result.values():
        _position(item, sites.get(item["facility_id"]) if item["facility_id"] else homes.get(item["patient_id"]))
    return result


def _summary(item):
    joined = sum(row.get("joined", False) for row in item["visits"])
    return {**({"joined": joined} if joined else {}),
            "key": item["key"], "facility": item["facility_id"] is not None, "position": item["position"],
            "purpose": item["purpose"], "status": item["status"], "people": len(item["members"]),
            "absent": sum(p["absent"] for p in item["members"]), "visits": len(item["visits"]),
            "next_time": min((r["start_time"] for r in item["visits"] if r["start_time"]), default=None)}


def map_version(items, base, region):
    """Bind the drawing to the exact locations and visits, without sending the private address digest."""
    visible = [(item["key"], item["version"], item["position"], item["walk_minutes"],
                [(r["visit_id"], r["version"]) for r in item["visits"]]) for item in items.values()]
    return version((visible, base, region.digest if region else None))


def overview(db, registry, settings, items, routed=None):
    """Everything the map shows except its road lines, which ``draw`` adds once the ledger is released.
    ``routed`` are the places a route reads, when the map shows more: the version is checked against the route."""
    base = origin(db, registry, settings)
    region = getattr(settings, "region", None)
    return {"items": [_summary(item) for item in items.values()], "origin": base,
            "lunch_fallback": homecare_settings.lunch_fallback(db, registry),
            "map_version": map_version(items if routed is None else routed, base, region), "state": getattr(settings, "state", "unconfigured"),
            "departure": getattr(settings, "depart", 32400),
            "attribution": region.attribution if region else None, "edition": region.edition if region else None}


def draw(shown, settings):
    """Add the road lines around the points of an overview. No ledger read."""
    region = getattr(settings, "region", None)
    points = [p for p in (*(item["position"] for item in shown["items"]), shown["origin"]) if p]
    lines, partial = region.drawing(points) if region else ([], False)
    return {**shown, "roads": lines, "roads_partial": partial}


def _candidates(db, item, settings):
    # Existing positions from an earlier lookup have unknown accuracy, even if the address still matches.
    if not item["address"]:
        return []
    if item["facility_id"]:
        saved = db.execute("SELECT * FROM facility_locations WHERE facility_id=?", (item["facility_id"],)).fetchone()
    else:
        saved = db.execute("SELECT * FROM patient_locations WHERE patient_id=?", (item["patient_id"],)).fetchone()
    region = getattr(settings, "region", None)
    candidates = region.candidates(item["address"]) if region else []
    result = [{"source": "region", "position": p} for p in candidates]
    prior = locations.cached_point(item["address"], saved)
    if prior and prior not in candidates:
        try:
            result.append({"source": "legacy", "position": roads.point(prior)})
        except ValueError:
            pass
    return result


def _detail(db, settings, item, day, allowed):
    members = item["members"]
    marks, args = store.in_values([p["patient_id"] for p in members])
    rows = db.execute(
        f"SELECT patient_id,MIN(visit_date) FROM {visits.CARE_VISITS} WHERE patient_id IN ({marks})"
        " AND status='planned' AND visit_date>=? GROUP BY patient_id", (*args, day))
    upcoming = dict(rows)
    teams = defaultdict(list)
    for pid, name in db.execute(
            "SELECT c.patient_id,s.name FROM care_team c JOIN staff s USING(staff_id)"
            f" WHERE c.patient_id IN ({marks}) AND c.ended_at IS NULL AND s.active=1 ORDER BY s.staff_id", args):
        if name not in teams[pid]:
            teams[pid].append(name)
    return {**_summary(item), "address": item["address"], "name": item["name"], "version": item["version"],
            "walk_minutes": item["walk_minutes"], "confirmed_at": item["confirmed_at"],
            "can_edit": bool(item["address"] and (not item["facility_id"] or allowed is None)),
            "members": [{"name": p["name"], "patient_id": p["patient_id"], "absent": p["absent"],
                         "next": upcoming.get(p["patient_id"]), "staff": teams[p["patient_id"]]} for p in members],
            "candidates": _candidates(db, item, settings)}


def _save(db, settings, item, body, allowed):
    if item["facility_id"] and allowed is not None:
        raise ValueError("project_not_allowed")
    if item["version"] != body.get("expected_version"):
        raise store.Conflict("version_conflict")
    if not item["address"] or body.get("confirmed") is not True:
        raise ValueError("bad_request")
    source, purpose = body.get("source", "manual"), body.get("purpose")
    walk = body.get("walk_minutes", 0)
    if (type(walk) is not int or not 0 <= walk <= 60 or purpose not in ("entrance", "parking", "withdrawn")
            or source not in ("manual", "region", "legacy") or purpose != "parking" and walk != 0):
        raise ValueError("bad_request")
    edition = None
    if purpose == "withdrawn":
        if item["position"] is None or source != "manual":
            raise ValueError("bad_request")
        lon = lat = None
    else:
        try:
            lon, lat = roads.point(body.get("position"))
        except ValueError:
            raise ValueError("bad_request") from None
        if source != "manual":
            if {"source": source, "position": (lon, lat)} not in _candidates(db, item, settings):
                raise store.Conflict("version_conflict")
            if source == "region":
                edition = settings.region.edition
    db.execute("INSERT INTO visit_points(patient_id,facility_id,address_sha256,purpose,lon,lat,walk_minutes,"
               "source,edition,confirmed_by,confirmed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (item["patient_id"], item["facility_id"], locations.address_digest(item["address"]), purpose,
                lon, lat, walk, source, edition, body["actor"], time.time()))
    return {"ok": True}


def routing(db, ctx, actor):
    """An explicitly configured private graph remains authoritative for the route."""
    if ctx.map_downloads is None:
        return nullcontext((ctx.route_settings, None))
    require_access(db, ctx.registry, actor)
    return ctx.map_downloads.files.routing(db, ctx.route_settings)


def background(db, body, op, ctx):
    """Return only public map lines, never names or appointment data, for one private viewport."""
    if ctx.map_downloads is None or set(body) != {"actor", "generation", "bounds"}:
        raise ValueError("bad_request")
    with store.read_snapshot(db):
        can_download = require_access(db, ctx.registry, body.get("actor")) and ctx.allowed is None
        result = ctx.map_downloads.files.drawing(db, body.get("generation"), body.get("bounds"))
        result["can_download"] = can_download
        return result


def _requested(db, body, ctx, joined=True):
    return targets(db, ctx.registry, body.get("actor"), body.get("date"), allowed=ctx.allowed,
                   patient_scope=body.get("patient_scope", "all"), staff_id=body.get("staff"),
                   population=body.get("population", "visits"), joined=joined)


def _map(db, body, op, ctx):
    """Verify the map file before, and pick its lines after, the short transaction that authorizes and audits."""
    actor = body.get("actor")
    with routing(db, ctx, actor) as (settings, display):
        with store.transaction(db):
            if getattr(settings, "recheck", None):
                settings.recheck()
            items = _requested(db, body, ctx)
            along = any(row.get("joined") for item in items.values() for row in item["visits"])
            result = overview(db, ctx.registry, settings, items, _requested(db, body, ctx, joined=False) if along else None)
            store.audit(db, actor, op, actor, None, {"places": len(items)})
        if display:
            result["background"] = display
        return draw(result, settings)


def handle(db, body, op, ctx):
    """Every view, detail and change reauthorizes in the same transaction as its minimal audit."""
    if op == "route.map":
        return _map(db, body, op, ctx)
    actor, key = body.get("actor"), body.get("target")
    with store.transaction(db):
        items = _requested(db, body, ctx)
        if not isinstance(key, str) or key not in items:
            raise ValueError("project_not_allowed")
        item = items[key]
        if op == "route.location":
            result = _detail(db, ctx.route_settings, item, body["date"], ctx.allowed)
        elif op == "route.location.save":
            result = _save(db, ctx.route_settings, item, body, ctx.allowed)
        else:
            raise ValueError("bad_request")
        record = {"facility_id": item["facility_id"]} if item["facility_id"] else {"patient_id": item["patient_id"]}
        store.audit(db, actor, op, actor, None, record)
    return result
