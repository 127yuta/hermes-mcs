"""訪問の予定の提案（#658）: 1日・1人の職員の順と時刻の案。人が直して確定し、確定は束で書く。

道路に沿うルート試算と区別し、予定案では直線距離による目安だと明記する。
案は台帳を書かず、確定だけが #693 の束で1つの取引に書く。
"""
import datetime
import hashlib
import json

import homecare_availability as availability
import homecare_locations as locations
import homecare_preferences as preferences
import homecare_records as records
import homecare_schedule as schedule
import homecare_visit_batches as batches
from homecare_store import transaction

VISIT_MINUTES = schedule.DEFAULT_VISIT_MINUTES
SPEED_KMH = 30.0            # 直線の距離からの移動の目安。道の時間ではない
MIN_TRAVEL_MINUTES = 5


def estimated_minutes(distance_km):
    """The straight-line fallback always stays visibly distinct from road travel."""
    return max(MIN_TRAVEL_MINUTES, round(distance_km / SPEED_KMH * 60))

REASONS = {
    "patient_absent": "入院などで不在です",
    "patient_inactive": "患者が利用中ではありません",
    "preference_day": "患者の希望の曜日ではありません",
    "no_location": "位置がまだありません",
    "manual_destination": "訪問先を個別に確認して予定を登録してください",
    "time_insufficient": "時間が足りません",
    "already_planned": "その日に予定がもうあります",
    "staff_unavailable": "職員の稼働の日ではありません",
    "staff_unqualified": "職員に必要な資格がありません",
}


def _minutes(clock):
    return int(clock[:2]) * 60 + int(clock[3:5])


def _clock(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def check_conditions(db, registry, patient_id, day, staff_id, kind):
    """The reasons one patient cannot be placed on ``day`` with ``staff_id`` — empty when placeable.

    One function for both the proposal and the screen's re-check (#658 設計2): the same facts decide both."""
    if kind in registry.manual_destinations:
        return ["manual_destination"]
    point = locations.patient_point(db, patient_id, day=day)
    return _assess(db, registry, patient_id, day, staff_id, kind, point)


def _assess(db, registry, patient_id, day, staff_id, kind, point):
    """Keep the point checked for eligibility so the proposal never re-reads unchecked coordinates."""
    out = []
    patient = db.execute("SELECT status FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
    if patient is None:
        return ["patient_inactive"]
    if patient["status"] != "active":
        out.append("patient_inactive")
    if db.execute("SELECT 1 FROM patient_absences WHERE patient_id=? AND started_on<=? "
                  "AND (ended_on IS NULL OR ended_on>=?)", (patient_id, day, day)).fetchone():
        out.append("patient_absent")
    if db.execute("SELECT 1 FROM visits WHERE patient_id=? AND visit_date=? AND status IN ('planned','done') "
                  "AND (kind=? OR (kind NOT GLOB '*.task.*' AND ? NOT GLOB '*.task.*'))",
                  (patient_id, day, kind, kind)).fetchone():
        out.append("already_planned")
    if point is None:
        out.append("no_location")
    pref = preferences.of_patient(db, patient_id)
    weekday = datetime.date.fromisoformat(day).weekday()
    if pref["preferred_weekdays"]:
        days = {int(d) for d in pref["preferred_weekdays"].split(",") if d != ""}
        if days and weekday not in days:
            out.append("preference_day")
    availability_row = availability.of_staff(db, staff_id)
    workdays = {int(d) for d in availability_row["weekdays"].split(",") if d != ""}
    if workdays and weekday not in workdays:
        out.append("staff_unavailable")
    needed = set()
    for module in registry.modules:
        needed.update(module.done_requires.get(kind, ()))
    if needed:
        held = {row["code"] for row in db.execute("SELECT code FROM staff_qualifications WHERE staff_id=?", (staff_id,))}
        if not needed & held:
            out.append("staff_unqualified")
    return out


def _windows(db, registry, day, staff_id, kind, minutes):
    """Use the same work hours, visits, meetings and staff events as the open-slot search."""
    slots = schedule.free_slots(db, registry, day, minutes, kind=kind, staff_ids=[staff_id])
    return [(_minutes(window["start"]), _minutes(window["end"])) for window in slots["staff"].get(staff_id, ())]


def _start_in_windows(windows, earliest, pref, minutes):
    if pref["preferred_start"]:
        earliest = max(earliest, _minutes(pref["preferred_start"]))
    latest = _minutes(pref["preferred_end"]) if pref["preferred_end"] else 24 * 60
    for start, end in windows:
        candidate = max(earliest, start)
        if candidate + minutes <= min(end, latest):
            return candidate
    return None


def _review_inputs(db, patient_ids, staff_id, day):
    staff = db.execute("SELECT version FROM staff WHERE staff_id=? AND active=1", (staff_id,)).fetchone()
    if not staff:
        raise ValueError("not_found")
    points, revisions = {}, {}
    for patient_id in patient_ids:
        for pid, point, revision in locations.patient_points(db, patient_id=patient_id, day=day, parking=day is not None):
            points[pid], revisions[str(pid)] = point, revision
    return points, {"staff": staff["version"], "positions": revisions, "patients": {
        str(patient_id): version for patient_id, version in db.execute(
            f"SELECT patient_id,version FROM patients WHERE patient_id IN ({','.join('?' for _ in patient_ids)})",
            tuple(patient_ids))}}


def propose(db, registry, day, patient_ids, staff_id, kind, *, depart_time="09:00", origin=None, minutes=VISIT_MINUTES,
            legacy_addresses=False):
    """One staff member's order and times for one day. Writes nothing; the confirm does the writing."""
    if (not records.calendar_date(day) or not records.clock_time(depart_time) or not isinstance(kind, str)
            or kind not in registry.visit_kinds or kind in registry.manual_destinations
            or type(minutes) is not int or not 15 <= minutes <= 240):
        raise ValueError("bad_request")
    if origin is not None and not locations.valid_coordinates(*origin):
        raise ValueError("bad_request")
    patient_ids = list(patient_ids)
    if (not patient_ids or any(type(pid) is not int or pid < 1 for pid in patient_ids)
            or len(patient_ids) != len(set(patient_ids))):
        raise ValueError("bad_request")
    # Only the original in-process reader used individual address caches, including for residents.
    # A proposal sent back for registration must still pass the current visit-day residence check.
    points, versions = _review_inputs(db, patient_ids, staff_id, None if legacy_addresses else day)
    unplaceable = []
    positions = {}
    for patient_id in patient_ids:
        point = points.get(patient_id)
        reasons = _assess(db, registry, patient_id, day, staff_id, kind, point)
        if reasons:
            unplaceable.append({"patient_id": patient_id, "reasons": [
                {"code": code, "label": REASONS[code]} for code in reasons]})
        else:
            lon, lat = point
            positions[patient_id] = (lat, lon)
    windows = _windows(db, registry, day, staff_id, kind, minutes)
    cursor = _minutes(depart_time)
    items = []
    previous = origin
    while positions:
        # 見送った訪問先には移動しない。出発地を指定しないときは最後まで患者の追加順を保つ。
        patient_id = (next(iter(positions)) if origin is None else
                      min(positions, key=lambda pid: locations.distance_km(previous, positions[pid])))
        point = positions.pop(patient_id)
        tentative = cursor
        if previous is not None:
            tentative += estimated_minutes(locations.distance_km(previous, point))
        pref = preferences.of_patient(db, patient_id)
        start_min = _start_in_windows(windows, tentative, pref, minutes)
        if start_min is None:
            unplaceable.append({"patient_id": patient_id, "reasons": [
                {"code": "time_insufficient", "label": REASONS["time_insufficient"]}]})
            continue
        end_min = start_min + minutes
        items.append({"patient_id": patient_id, "start_time": _clock(start_min), "end_time": _clock(end_min)})
        cursor = end_min
        previous = point
    proposal_id = hashlib.sha256(json.dumps(
        {"day": day, "patients": patient_ids, "staff": staff_id, "kind": kind, "depart": depart_time, "minutes": minutes},
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    return {"proposal_id": proposal_id, "day": day, "staff_id": staff_id, "kind": kind,
            "items": items, "unplaceable": unplaceable,
            "ordering_note": ("直線距離が近い順です。移動時間は道路状況を含まない目安です。" if origin is not None else
                              "患者を追加した順です。訪問間の移動時間は直線距離から見積もり、道路状況は含みません。"),
            "visit_minutes": minutes, "versions": versions}


def _still_available(db, registry, proposal):
    """Re-read the roster, selected positions and complete time windows within the batch write."""
    day, staff_id, kind = proposal["day"], proposal["staff_id"], proposal["kind"]
    if (not records.calendar_date(day) or not isinstance(kind, str) or kind not in registry.visit_kinds
            or kind in registry.manual_destinations):
        return False
    versions = proposal.get("versions")
    patient_ids = [item["patient_id"] for item in proposal["items"]]
    if len(patient_ids) != len(set(patient_ids)):
        return False
    minutes = proposal.get("visit_minutes", VISIT_MINUTES)
    if versions is not None:
        current_points, current = _review_inputs(db, patient_ids, staff_id, day)
        if (not isinstance(versions, dict) or versions.get("staff") != current["staff"]
                or not isinstance(versions.get("patients"), dict)
                or any(versions["patients"].get(str(pid)) != current["patients"].get(str(pid)) for pid in patient_ids)):
            return False
        if "positions" in versions and (not isinstance(versions["positions"], dict) or any(
                versions["positions"].get(str(pid)) != current["positions"].get(str(pid)) for pid in patient_ids)):
            return False
    windows = _windows(db, registry, day, staff_id, kind, minutes)
    earliest = 0
    for item in proposal["items"]:
        pid, clock = item["patient_id"], item["start_time"]
        point = current_points.get(pid) if versions is not None else locations.patient_point(db, pid, day=day)
        if not records.clock_time(clock) or _assess(db, registry, pid, day, staff_id, kind, point):
            return False
        start = _minutes(clock)
        if (start < earliest or _start_in_windows(windows, start, preferences.of_patient(db, pid), minutes) != start
                or item.get("end_time", _clock(start + minutes)) != _clock(start + minutes)):
            return False
        earliest = start + minutes
    return True


def confirm_tx(db, registry, proposal, *, actor, request_key=None):
    """Write the proposal as planned visits in one batch (#693); one failure rolls back every visit."""
    if not db.in_transaction:
        raise RuntimeError("proposal write outside transaction")
    if (not isinstance(proposal, dict) or not isinstance(proposal.get("items"), list)
            or not isinstance(proposal.get("proposal_id"), str) or not isinstance(proposal.get("kind"), str)
            or type(proposal.get("staff_id")) is not int or not records.calendar_date(proposal.get("day"))
            or any(not isinstance(row, dict) or type(row.get("patient_id")) is not int
                   or not records.clock_time(row.get("start_time")) for row in proposal["items"])):
        raise records.InvalidFields(["items"])
    minutes = proposal.get("visit_minutes", VISIT_MINUTES)
    if type(minutes) is not int or not 15 <= minutes <= 240:
        raise records.InvalidFields(["visit_minutes"])
    operations = [{"op": "create", "values": {"patient_id": item["patient_id"], "staff_id": proposal["staff_id"],
                                              "kind": proposal["kind"], "visit_date": proposal["day"],
                                              "planned_minutes": minutes if "visit_minutes" in proposal else None,
                                              "start_time": item["start_time"]}}
                  for item in proposal["items"]]
    if not operations:
        raise records.InvalidFields(["items"])
    return batches.apply_tx(db, registry, "core.proposal", operations, actor=actor,
                            source={"proposal_id": proposal["proposal_id"]}, request_key=request_key,
                            recheck=lambda current: _still_available(current, registry, proposal))


def confirm(db, registry, proposal, *, actor, request_key=None):
    with transaction(db):
        return confirm_tx(db, registry, proposal, actor=actor, request_key=request_key)
