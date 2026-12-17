"""訪問の予定の提案（#658）: 1日・1人の職員の順と時刻の案。人が直して確定し、確定は束で書く。

複数の職員への振り分けは #699、期間の提案は #700。外の最適化が使えないときは直線の距離の並びに
落ち、そのことを案に明記する。案は台帳を書かず、確定だけが #693 の束で1つの取引に書く。
"""
import datetime
import hashlib
import json
import math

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

REASONS = {
    "patient_absent": "入院などで不在です",
    "patient_inactive": "患者が利用中ではありません",
    "preference_day": "患者の希望の曜日ではありません",
    "no_location": "位置がまだありません",
    "time_insufficient": "時間が足りません",
    "already_planned": "その日に予定がもうあります",
    "staff_unavailable": "職員の稼働の日ではありません",
    "staff_unqualified": "職員に必要な資格がありません",
}


def _minutes(clock):
    return int(clock[:2]) * 60 + int(clock[3:5])


def _clock(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _distance_km(a, b):
    lon1, lat1 = math.radians(a[1]), math.radians(a[0])
    lon2, lat2 = math.radians(b[1]), math.radians(b[0])
    central = math.acos(min(1.0, math.sin(lat1) * math.sin(lat2) + math.cos(lat1) * math.cos(lat2) * math.cos(lon1 - lon2)))
    return 6371.0 * central


def check_conditions(db, registry, patient_id, day, staff_id, kind):
    """The reasons one patient cannot be placed on ``day`` with ``staff_id`` — empty when placeable.

    One function for both the proposal and the screen's re-check (#658 設計2): the same facts decide both."""
    reasons, _ = _assess(db, registry, patient_id, day, staff_id, kind)
    return reasons


def _assess(db, registry, patient_id, day, staff_id, kind):
    """Keep the point checked for eligibility so the proposal never re-reads unchecked coordinates."""
    out = []
    patient = db.execute("SELECT status FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
    if patient is None:
        return ["patient_inactive"], None
    if patient["status"] != "active":
        out.append("patient_inactive")
    if db.execute("SELECT 1 FROM patient_absences WHERE patient_id=? AND started_on<=? "
                  "AND (ended_on IS NULL OR ended_on>=?)", (patient_id, day, day)).fetchone():
        out.append("patient_absent")
    if db.execute("SELECT 1 FROM visits WHERE patient_id=? AND visit_date=? AND status IN ('planned','done')",
                  (patient_id, day)).fetchone():
        out.append("already_planned")
    point = locations.patient_point(db, patient_id)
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
    return out, point


def _windows(db, registry, day, staff_id, kind):
    """Use the same work hours, visits, meetings and staff events as the open-slot search."""
    slots = schedule.free_slots(db, registry, day, VISIT_MINUTES, kind=kind, staff_ids=[staff_id])
    return [(_minutes(window["start"]), _minutes(window["end"])) for window in slots["staff"].get(staff_id, ())]


def _start_in_windows(windows, earliest, pref):
    if pref["preferred_start"]:
        earliest = max(earliest, _minutes(pref["preferred_start"]))
    latest = _minutes(pref["preferred_end"]) if pref["preferred_end"] else 24 * 60
    for start, end in windows:
        candidate = max(earliest, start)
        if candidate + VISIT_MINUTES <= min(end, latest):
            return candidate
    return None


def _review_versions(db, patient_ids, staff_id):
    staff = db.execute("SELECT version FROM staff WHERE staff_id=? AND active=1", (staff_id,)).fetchone()
    if not staff:
        raise ValueError("not_found")
    return {"staff": staff["version"], "patients": {
        str(patient_id): version for patient_id, version in db.execute(
            f"SELECT patient_id,version FROM patients WHERE patient_id IN ({','.join('?' for _ in patient_ids)})",
            tuple(patient_ids))}}


def propose(db, registry, day, patient_ids, staff_id, kind, *, depart_time="09:00", origin=None):
    """One staff member's order and times for one day. Writes nothing; the confirm does the writing."""
    if not records.calendar_date(day) or not records.clock_time(depart_time) or kind not in registry.visit_kinds:
        raise ValueError("bad_request")
    patient_ids = list(patient_ids)
    if (not patient_ids or any(type(pid) is not int or pid < 1 for pid in patient_ids)
            or len(patient_ids) != len(set(patient_ids))):
        raise ValueError("bad_request")
    versions = _review_versions(db, patient_ids, staff_id)
    unplaceable = []
    positions = {}
    for patient_id in patient_ids:
        reasons, point = _assess(db, registry, patient_id, day, staff_id, kind)
        if reasons:
            unplaceable.append({"patient_id": patient_id, "reasons": [
                {"code": code, "label": REASONS[code]} for code in reasons]})
        else:
            lon, lat = point
            positions[patient_id] = (lat, lon)
    # 直線の距離での最近傍の並び。外の最適化（道の時間）は homecare_route.plan が既に入った予定に使う。
    ordered = []
    remaining = list(positions)
    anchor = origin
    while remaining:
        if anchor is None:
            ordered.extend(remaining)
            break
        nearest = min(remaining, key=lambda pid: _distance_km(anchor, positions[pid]))
        ordered.append(nearest)
        remaining.remove(nearest)
        anchor = positions[nearest]
    windows = _windows(db, registry, day, staff_id, kind)
    cursor = _minutes(depart_time)
    items = []
    previous = origin
    for patient_id in ordered:
        # 移動の時間は置けたときだけ進める。見送った患者への移動で次の患者が遅れないように。
        tentative = cursor
        if previous is not None:
            tentative += max(MIN_TRAVEL_MINUTES, round(_distance_km(previous, positions[patient_id]) / SPEED_KMH * 60))
        pref = preferences.of_patient(db, patient_id)
        start_min = _start_in_windows(windows, tentative, pref)
        if start_min is None:
            unplaceable.append({"patient_id": patient_id, "reasons": [
                {"code": "time_insufficient", "label": REASONS["time_insufficient"]}]})
            continue
        end_min = start_min + VISIT_MINUTES
        items.append({"patient_id": patient_id, "start_time": _clock(start_min), "end_time": _clock(end_min)})
        cursor = end_min
        previous = positions[patient_id]
    proposal_id = hashlib.sha256(json.dumps(
        {"day": day, "patients": patient_ids, "staff": staff_id, "kind": kind, "depart": depart_time},
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    return {"proposal_id": proposal_id, "day": day, "staff_id": staff_id, "kind": kind,
            "items": items, "unplaceable": unplaceable,
            "ordering_note": ("直線距離が近い順です。移動時間は道路状況を含まない目安です。" if origin is not None else
                              "患者を追加した順です。訪問間の移動時間は直線距離から見積もり、道路状況は含みません。"),
            "visit_minutes": VISIT_MINUTES, "versions": versions}


def _still_available(db, registry, proposal):
    """Re-read the roster and every 60-minute window within the batch write, including older clients' proposals."""
    day, staff_id, kind = proposal["day"], proposal["staff_id"], proposal["kind"]
    if not records.calendar_date(day) or kind not in registry.visit_kinds:
        return False
    versions = proposal.get("versions")
    patient_ids = [item["patient_id"] for item in proposal["items"]]
    if len(patient_ids) != len(set(patient_ids)):
        return False
    if versions is not None:
        current = _review_versions(db, patient_ids, staff_id)
        if (not isinstance(versions, dict) or versions.get("staff") != current["staff"]
                or not isinstance(versions.get("patients"), dict)
                or any(versions["patients"].get(str(pid)) != current["patients"].get(str(pid)) for pid in patient_ids)):
            return False
    windows = _windows(db, registry, day, staff_id, kind)
    earliest = 0
    for item in proposal["items"]:
        pid, clock = item["patient_id"], item["start_time"]
        if not records.clock_time(clock) or check_conditions(db, registry, pid, day, staff_id, kind):
            return False
        start = _minutes(clock)
        if start < earliest or _start_in_windows(windows, start, preferences.of_patient(db, pid)) != start:
            return False
        earliest = start + VISIT_MINUTES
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
    operations = [{"op": "create", "values": {"patient_id": item["patient_id"], "staff_id": proposal["staff_id"],
                                              "kind": proposal["kind"], "visit_date": proposal["day"],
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
