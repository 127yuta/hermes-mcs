"""職員の稼働曜日・時間帯・1日の目安件数: 予定の確かめの目安で、勤怠管理ではない。"""
import datetime

import homecare_records as records
from homecare_store import Conflict, audit, in_values
from homecare_visits import STAFF_VISITS

DEFAULTS = {"weekdays": "0,1,2,3,4", "start_time": "09:00", "end_time": "18:00", "daily_target": 8}


def of_staff(db, staff_id):
    row = db.execute("SELECT * FROM staff_availability WHERE staff_id=?", (staff_id,)).fetchone()
    if row is None:
        return {"staff_id": staff_id, **DEFAULTS, "version": 0}
    return dict(row)


def all_staff(db):
    return {row["staff_id"]: dict(row) for row in db.execute("SELECT * FROM staff_availability")}


def working_hours(db, staff_ids, qualifications):
    """Active members' working hours, optionally limited to staff holding any requested qualification."""
    sql = ("SELECT s.staff_id,a.weekdays,a.start_time,a.end_time FROM staff s "
           "LEFT JOIN staff_availability a USING(staff_id) WHERE s.active=1")
    params = ()
    if staff_ids:
        marks, params = in_values(staff_ids)
        sql += f" AND s.staff_id IN ({marks})"
    if qualifications:
        marks, codes = in_values(qualifications)
        sql += f" AND s.staff_id IN (SELECT staff_id FROM staff_qualifications WHERE code IN ({marks}))"
        params += codes
    return {row["staff_id"]: DEFAULTS if row["weekdays"] is None else row
            for row in db.execute(sql + " ORDER BY s.staff_id", params)}


def set_tx(db, staff_id, values, *, expected_version, actor):
    """Write one member's availability; the unsaved row is version 0 like the settings."""
    if not db.in_transaction:
        raise RuntimeError("availability write outside transaction")
    records.require_actor(db, actor, admin=(staff_id != actor))
    if not db.execute("SELECT 1 FROM staff WHERE staff_id=?", (staff_id,)).fetchone():
        raise ValueError("not_found")
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = []
    weekdays = values.get("weekdays", "")
    if not records.weekday_list(weekdays):
        bad.append("weekdays")
    start, end = values.get("start_time", ""), values.get("end_time", "")
    if not records.clock_time(start) or not records.clock_time(end) or end <= start:
        bad.append("start_time")
    target = values.get("daily_target")
    if type(target) is not int or not 1 <= target <= 40:
        bad.append("daily_target")
    if bad:
        raise records.InvalidFields(bad)
    row = db.execute("SELECT version FROM staff_availability WHERE staff_id=?", (staff_id,)).fetchone()
    stored = row["version"] if row else 0
    if expected_version != stored:
        raise Conflict("version_conflict")
    if row:
        db.execute("UPDATE staff_availability SET weekdays=?,start_time=?,end_time=?,daily_target=?,version=version+1 "
                   "WHERE staff_id=?", (weekdays, start, end, target, staff_id))
    else:
        db.execute("INSERT INTO staff_availability(staff_id,weekdays,start_time,end_time,daily_target) VALUES(?,?,?,?,?)",
                   (staff_id, weekdays, start, end, target))
    audit(db, actor, "availability.update", staff_id, None,
          {"weekdays": weekdays, "start_time": start, "end_time": end, "daily_target": target})


def planned_count(db, staff_id, day, *, excluding=None):
    """One planned visit outside a round, or one round with at least one planned visit, going along included."""
    return db.execute(
        f"SELECT COUNT(*) - COUNT(round_id) + COUNT(DISTINCT round_id) AS n FROM {STAFF_VISITS} "
        "WHERE staff_id=? AND visit_date=? AND status='planned' AND visit_id IS NOT ?",
        (staff_id, day, excluding)).fetchone()["n"]


def warnings_for_visit(db, visit, *, preview_separate=False, staff_availability=None, day_planned_count=None):
    """Availability warnings for one planned visit: outside the member's working days or hours, or the day
    already carries more than the member's target. Never refuses a write; unassigned visits have none."""
    staff_id = visit.get("staff_id")
    if staff_id is None or visit.get("status") != "planned":
        return []
    availability = of_staff(db, staff_id) if staff_availability is None else staff_availability
    day = datetime.date.fromisoformat(visit["visit_date"])
    out = []
    days = {int(d) for d in availability["weekdays"].split(",") if d != ""}
    if day.weekday() not in days:
        out.append({"code": "outside_working_day", "label": "稼働の曜日ではありません"})
    start_time = visit.get("start_time")
    if start_time and (start_time < availability["start_time"] or records.visit_ends_after(visit, availability["end_time"])):
        out.append({"code": "outside_working_hours", "label": "稼働の時間帯の外です"})
    # A detached visit may have been its last member. Exclude it before counting the
    # remaining rounds and add it back exactly once at its proposed destination.
    if day_planned_count is None or preview_separate:
        count = planned_count(db, staff_id, visit["visit_date"], excluding=visit["visit_id"] if preview_separate else None)
        if preview_separate:
            count += 1
    else:
        count = day_planned_count
    if count > availability["daily_target"]:
        out.append({"code": "over_daily_target", "label": "1日の目安の件数を超えています", "count": count,
                    "target": availability["daily_target"]})
    return out
