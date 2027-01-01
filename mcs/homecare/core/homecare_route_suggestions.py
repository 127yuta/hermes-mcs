"""訪問の仮案を組み、確認された案だけを同じ入力で再計算して一括登録する。"""
from datetime import date
import json
import time

import homecare_local_route as planner
import homecare_records as records
import homecare_route_candidates as candidates
import homecare_schedule as schedule
import homecare_store as store
import homecare_visit_batches as batches
import homecare_visit_map as visit_map
import homecare_visits as visits
from homecare_route import MAX_STOPS
from mcs_util import positive

_FIELDS = candidates.FIELDS | {"patient_ids", "unassigned_ids", "urgent_patient_id", "urgent_minutes",
                                "substitute_for", "suggested_from", "from_visit", "flexible", "options", "activities"}
# The place is known and reachable; only the day's times leave no room for the visit.
_NO_ROOM = {"window", "return_limit", "previous_stop"}


def _ids(body, field):
    ids = body.get(field, [])
    if (not isinstance(ids, list) or len(ids) > MAX_STOPS or not all(positive(n) for n in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("bad_request")
    return ids


def _provisional(db, pid, kind, minutes, day):
    # Draft-only negative visit ids cannot alias a saved row. They are bound to this patient's scope.
    patient = records.get(db, "patient", pid)
    return {"patient_id": pid, "patient_name": patient["name"], "visit_id": -pid, "start_time": None,
            "visit_date": day, "round_id": None, "series_id": None, "staff_id": None, "kind": kind,
            "time_confirmed": 0, "planned_minutes": minutes, "version": 0, "status": "planned"}


def _urgent(db, body, rules, visible, additions):
    """Prioritize a booked visit without duplicating it. Never take another staff member's appointment."""
    pid = body.get("urgent_patient_id")
    if pid is None:
        return None
    if not positive(pid):
        raise ValueError("bad_request")
    if visible is not None and pid not in visible:
        raise ValueError("project_not_allowed")
    minutes = schedule.requested_minutes(db, body.get("urgent_minutes")).value
    scheduled = db.execute(
        "SELECT visit_id,staff_id,round_id FROM visits WHERE patient_id=? AND visit_date=? AND status='planned' "
        "AND kind IN (?,?)", (pid, body["date"], rules["regular"], rules["urgent"])).fetchall()
    if scheduled:
        if (len(scheduled) != 1 or scheduled[0]["round_id"] or
                scheduled[0]["staff_id"] != body["staff"] and scheduled[0]["visit_id"] not in body.get("unassigned_ids", [])):
            raise store.Conflict("urgent_already_booked")
        return scheduled[0]["visit_id"]
    additions.append(_provisional(db, pid, rules["urgent"], minutes, body["date"]))
    return -pid


def _activities(db, body, rules, visible, additions):
    """Appointments explicitly added to the draft may share a patient, but not a kind on the same day."""
    rows = body.get("activities", [])
    if not isinstance(rows, list) or len(rows) + len(additions) > MAX_STOPS:
        raise ValueError("bad_request")
    day = body["date"]
    booked = {(row["patient_id"], row["kind"]) for row in additions}
    used = {row["visit_id"] for row in additions}
    key = -1
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"kind", "patient_id", "minutes", "start_time", "time_confirmed"}:
            raise ValueError("bad_request")
        pid, kind = row.get("patient_id"), row.get("kind")
        start, confirmed = row.get("start_time"), row.get("time_confirmed", False)
        if (not positive(pid) or kind not in rules["activities"] or type(confirmed) is not bool
                or start is not None and not records.clock_time(start) or confirmed and not start):
            raise ValueError("bad_request")
        if visible is not None and pid not in visible:
            raise ValueError("project_not_allowed")
        minutes = schedule.check_minutes(row.get("minutes"))
        if (pid, kind) in booked or db.execute(
                "SELECT 1 FROM visits WHERE patient_id=? AND visit_date=? AND kind=? AND status!='cancelled'",
                (pid, day, kind)).fetchone():
            raise store.Conflict("version_conflict")
        booked.add((pid, kind))
        while key in used:
            key -= 1
        used.add(key)
        visit = _provisional(db, pid, kind, minutes, day)
        visit.update(visit_id=key, start_time=start, time_confirmed=int(confirmed))
        additions.append(visit)


def _minute(day, now):
    """The first whole minute of ``day`` not yet past, in seconds. 0 on any other day."""
    if day != now.date().isoformat():
        return 0
    return candidates.minute_from(now) * 60


def _as_of(body, now):
    """When a same-day proposal was made. Confirming it plans from that minute, so a visit whose old time
    passes meanwhile is still moved as shown; _run checks the departure itself against the clock."""
    current = _minute(body["date"], now)
    text = body.get("as_of")
    if text is None or not current:
        return current
    if not records.clock_time(text) or planner._seconds(text) > current:
        raise ValueError("bad_request")
    return planner._seconds(text)


def _prepare(db, body, ctx, now):
    """Reconstruct every proposed visit from current patient, team, prescription and appointment records."""
    rules, visible, minutes = candidates.context(db, body, ctx, now)
    staff, day = body["staff"], body["date"]
    gap, buffer = candidates.margin(body)
    ids, assign = _ids(body, "patient_ids"), _ids(body, "unassigned_ids")
    other = body.get("substitute_for")
    if other is not None and (not positive(other) or other == staff or not ids):
        raise ValueError("bad_request")
    if "suggested_from" in body and (not other or not records.calendar_date(body["suggested_from"])):
        raise ValueError("bad_request")
    if visible is not None and not set(ids) <= visible:
        raise ValueError("project_not_allowed")
    if body.get("urgent_patient_id") in ids:
        raise ValueError("bad_request")
    roster = candidates.team(db, rules["role"], staff, visible) if assign else {}
    unassigned = {r["visit_id"]: r for r in candidates.unassigned(db, roster, day, ctx.registry)} if assign else {}
    if not set(assign) <= unassigned.keys():
        raise store.Conflict("version_conflict")
    additions = [unassigned[key] for key in assign]
    selected = candidates.team(db, rules["role"], other or staff, ids) if ids else {}
    if not set(ids) <= selected.keys():
        raise store.Conflict("version_conflict")
    if other:
        # Re-evaluate the original week, including the primary's other days. An old substitute
        # choice must not survive a change of roster, leave or availability during confirmation.
        primary = {key: val for key, val in body.items() if key in candidates.FIELDS}
        primary.update(staff=other, date=body.get("suggested_from", day))
        if day not in candidates.week(primary["date"]):
            raise ValueError("bad_request")
        if primary["date"] < now.date().isoformat():
            raise store.Conflict("version_conflict")
        offered = {row["patient_id"] for row in candidates.find(db, primary, ctx, now)["items"]
                   if row.get("alternative") == {"staff_id": staff, "day": day}}
        if not set(ids) <= offered:
            raise store.Conflict("version_conflict")
    needs = rules["needs"](db, ids)
    foreign = candidates.foreign_kinds(ctx.registry, body["module"])
    existing = candidates.upcoming(db, ids, now.date().isoformat(), "9999-12-31", foreign) if ids else {}
    done = candidates.visited(db, ids, day, day, foreign) if ids else set()
    for pid in ids:
        need = needs.get(pid)
        if (not need or need["partial"] or need["runout"] <= day or
                (date.fromisoformat(need["runout"]) - date.fromisoformat(day)).days > candidates.HORIZON - 1 + gap
                or (pid, day) in done or pid in existing and existing[pid] <= need["runout"]):
            raise store.Conflict("version_conflict")
        additions.append(_provisional(db, pid, rules["regular"], minutes.value, day))
    urgent = _urgent(db, body, rules, visible, additions)
    _activities(db, body, rules, visible, additions)
    flexible = body.get("flexible", urgent is not None)
    if type(flexible) is not bool:
        raise ValueError("bad_request")
    previous = None
    if "from_visit" in body:
        if not positive(body["from_visit"]):
            raise ValueError("bad_request")
        previous = candidates.last_stop(db, visible, staff, day, now, ctx.registry)
        if not previous or body["from_visit"] != previous["visit_id"]:
            raise store.Conflict("version_conflict")
    return {"additions": additions, "cutoff": _as_of(body, now), "previous": previous, "urgent": urgent, "buffer": buffer,
            "flexible": flexible, "minutes": minutes, "needs": needs, "joint": rules["joint"],
            "team": [p["assignment_id"] for p in selected.values()] +
            [roster[entry["patient_id"]]["assignment_id"] for entry in additions if entry["visit_id"] > 0]}


def _inputs(db, body, ctx, settings, now):
    draft = _prepare(db, body, ctx, now)
    data = planner.snapshot(db, ctx.registry, settings, body["date"], body["actor"], body["staff"],
                            body.get("patient_scope", "all"), ctx.allowed, draft=draft)
    previous = draft["previous"]
    if previous:
        data["start_point"] = previous["position"]
    # Scope and staff, historic visit versions, care-team assignments and computed needs all matter.
    data["version"] = visit_map.version((data["version"], data["planned_count"], draft["team"], draft["needs"], previous,
                                         draft["urgent"], draft["flexible"], draft["buffer"], body.get("substitute_for")))
    return data


def _changes(data, result):
    """Derive the write list from the computed order. Never accept edited times or ids from a client."""
    changes, operations = [], []
    for stop in result["stops"]:
        for vid in stop["visit_ids"]:
            row = data["sources"][vid]
            start = stop["arrival"]
            if row["round_id"] or row["time_confirmed"] or vid in data["protected"]:
                if start != row["start_time"]:
                    raise ValueError("route_failed")
            if vid > 0 and row["staff_id"] == data["staff"] and row["start_time"] == start:
                continue
            if row["round_id"] or vid in data["protected"] or row["staff_id"] not in (None, data["staff"]):
                raise ValueError("route_failed")
            values = {"staff_id": data["staff"], "start_time": start}
            if vid < 0:
                values.update(patient_id=row["patient_id"], kind=row["kind"], visit_date=data["day"],
                              planned_minutes=row["planned_minutes"], time_confirmed=row["time_confirmed"])
                operations.append({"op": "create", "values": values})
            else:
                operations.append({"op": "update", "visit_id": vid, "expected_version": row["version"], "values": values})
            changes.append({"visit_id": vid if vid > 0 else None, "name": row["patient_name"],
                            "patient_id": row["patient_id"], "kind": row["kind"], "before": row["start_time"],
                            "assigned": row["staff_id"] is not None, "after": start, "urgent": stop["urgent"],
                            "minutes": row["planned_minutes"], "time_confirmed": bool(row["time_confirmed"]),
                            "series": bool(row["series_id"])})
    return changes, operations


def _review(data, controls, result, body):
    changes, operations = _changes(data, result)
    requested = set(body.get("unassigned_ids", ())) | {data["draft"]["urgent"]}
    for row in result["excluded"]:
        # Its booked time stays reserved in the plan, and someone may be on the way there: nothing to fix first.
        # Any other reason (no place, no road, absent, held) keeps its own name and still stops the plan.
        if row["visit_id"] in data["protected"] and row["reason"] in _NO_ROOM:
            row.update(reason="in_progress", conflict=None)
    blocked = result["break_unavailable"] or any(
        row["visit_id"] in requested
        or row["visit_id"] > 0 and row["reason"] not in ("started", "in_progress", "manual_destination")
        or row["visit_id"] < 0 and row["start_time"] for row in result["excluded"])
    added = sum(not row["assigned"] for row in changes)
    result.update(changes=changes, can_apply=bool(operations) and not blocked, blocked=blocked,
                  urgent_visit_id=data["draft"]["urgent"],
                  over_target=data["planned_count"] + added > data["work"]["daily_target"])
    # The digest binds the exact operation, including unchanged appointments and ordered travel.
    # Distinguish an impossible break from a short trip that never needed one.
    rest = {"break_unavailable": True} if result["break_unavailable"] else result["break_info"]
    result["review"] = visit_map.version((data["version"], controls["mode"], controls["start"], controls["end"],
                                         controls["rest"], controls["lunch"], body.get("substitute_for"), changes,
                                         [(s["id"], s["arrival"], s["leave"], s["travel_seconds"]) for s in result["stops"]],
                                         result["excluded"], result["totals"], rest))
    return operations


def handle(db, body, op, ctx):
    """Preview or confirm. Solve without a write lock, then re-authorize inside the same transaction as the batch."""
    saving = op == "route.apply"
    if set(body) - (_FIELDS | ({"review", "confirmed", "as_of"} if saving else set())):
        raise ValueError("bad_request")
    if saving and (body.get("confirmed") is not True or not isinstance(body.get("review"), str)):
        raise ValueError("bad_request")
    with planner.calculation(), visit_map.routing(db, ctx, body.get("actor")) as (settings, background):
        if settings is not None and not getattr(settings, "local", False):
            raise ValueError("route_unavailable")
        return _run(db, body, op, ctx, settings, background, saving)


def _run(db, body, op, ctx, settings, background, saving):
    now = visits.site_now()
    deadline = time.monotonic() + 5
    with store.read_snapshot(db):
        if saving:
            # The review digest binds the exact operations, so its batch is the answer to this very request.
            # A resend after a lost response finds it here instead of failing on the inputs it itself changed.
            candidates.context(db, body, ctx, now)
            prior = batches._existing(db, "core.route:" + body["review"])
            if prior is not None:
                original = json.loads(prior["source_json"]) if prior["source_json"] else {}
                if (prior["actor_staff_id"] != body["actor"] or original.get("date") != body["date"]
                        or original.get("staff") != body["staff"] or original.get("review") != body["review"]):
                    raise records.InvalidFields(["review"])
                if prior["status"] != "confirmed" or any(
                        item["current_version"] != item["after_version"] for item in prior["items"]):
                    raise store.Conflict("batch_stale")
                return {"ok": True, "batch_id": prior["batch_id"], "count": len(prior["items"]), "reused": True}
        data = _inputs(db, body, ctx, settings, now)
        if not saving:
            overview = visit_map.overview(db, ctx.registry, settings, data["items"])
            if data.get("start_point"):
                overview["start_point"] = data["start_point"]
            if background:
                overview["background"] = background
    controls = planner.controls(data, settings, body.get("options", {}), confirming=saving)
    result = planner.calculate(data, settings, controls, deadline)
    operations = _review(data, controls, result, body)
    if saving and (body["review"] != result["review"] or not result["can_apply"]):
        raise store.Conflict("version_conflict")
    with store.transaction(db):
        now = visits.site_now()
        current = _inputs(db, body, ctx, settings, now)
        if _minute(body["date"], now) > controls["start"]:
            raise ValueError("route_plan_expired")
        if current["version"] != data["version"]:
            raise store.Conflict("version_conflict")
        actor = body["actor"]
        store.audit(db, actor, op, body["staff"], None, {"date": body["date"], "count": len(operations),
                                                       "placed": result["placed"], "mode": controls["mode"]})
        if saving:
            saved = batches.apply_tx(db, ctx.registry, "core.route", operations, actor=actor,
                                     source={"date": body["date"], "staff": body["staff"], "review": result["review"]},
                                     request_key="core.route:" + result["review"])
            return {"ok": True, "batch_id": saved["batch"]["batch_id"], "count": len(operations), "reused": False}
    cutoff = data["draft"]["cutoff"]
    return {**result, "visit_default": data["draft"]["minutes"].public(), "map": visit_map.draw(overview, settings), "from_previous": bool(data.get("start_point")),
            "as_of": planner._clock(cutoff) if cutoff else None}
