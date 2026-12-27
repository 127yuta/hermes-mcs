"""次の訪問で確かめることと、確認・持ち越し・取り下げの履歴。"""
import time

import homecare_records as records
from homecare_store import Conflict, audit, transaction
import homecare_visits as visits


def for_patient(db, patient_id, *, visit_id=None):
    """Open items first, oldest first within each group. A visit filter names the source."""
    records.get(db, "patient", patient_id)
    where = " AND c.from_visit_id=?" if visit_id is not None else ""
    args = (patient_id, visit_id) if where else (patient_id,)
    items = {row["carryover_id"]: dict(row, carried=0, state="open", marks=[]) for row in db.execute(
        "SELECT c.*, v.visit_date AS from_visit_date,v.status AS from_visit_status,v.version AS from_visit_version, "
        "v.start_time AS from_start_time,v.actual_start_time AS from_actual_start_time, "
        "v.actual_end_time AS from_actual_end_time,v.actual_end_next_day AS from_actual_end_next_day, "
        "s.name AS actor_name FROM visit_carryovers c "
        "JOIN visits v ON v.visit_id=c.from_visit_id JOIN staff s ON s.staff_id=c.actor "
        "WHERE c.patient_id=?" + where + " ORDER BY c.carryover_id", args)}
    for mark in db.execute(
            "SELECT m.*, s.name AS actor_name FROM visit_carryover_marks m JOIN visit_carryovers c USING(carryover_id) "
            "JOIN staff s ON s.staff_id=m.actor WHERE c.patient_id=?" + where + " ORDER BY m.mark_id", args):
        item = items[mark["carryover_id"]]
        item["marks"].append(dict(mark))
        if mark["action"] == "carried":
            item["carried"] += 1
        else:
            item["state"] = mark["action"]
    return sorted(items.values(), key=lambda item: item["state"] != "open")


def attach(db, patient_id, rows):
    """Read summaries only for this page, without loading the patient's entire mark history."""
    by_visit = {row["visit_id"]: row for row in rows}
    for row in rows:
        row["carryovers"] = []
    if not by_visit:
        return
    for item in db.execute(
            "SELECT c.carryover_id,c.from_visit_id,c.body,COUNT(CASE WHEN m.action='carried' THEN 1 END) AS carried,"
            "COALESCE(MAX(CASE WHEN m.action!='carried' THEN m.action END),'open') AS state "
            "FROM visit_carryovers c LEFT JOIN visit_carryover_marks m USING(carryover_id) "
            f"WHERE c.patient_id=? AND c.from_visit_id IN ({','.join('?' * len(by_visit))}) "
            "GROUP BY c.carryover_id ORDER BY c.carryover_id", (patient_id, *by_visit)):
        by_visit[item["from_visit_id"]]["carryovers"].append(dict(item))


def _text(body, field):
    bad = []
    text = records.text_field(body, bad, field, 200, required=field == "body")
    if bad:
        raise records.InvalidFields(bad)
    return text


def _visit(db, visit_id, expected):
    row = visits.visit(db, visit_id)
    if expected is not None and (type(expected) is not int or row["version"] != expected):
        raise Conflict("version_conflict")
    if row["status"] == "cancelled":
        raise ValueError("visit_cancelled")
    return row


def add(db, visit_id, body, *, actor):
    with transaction(db):
        records.require_actor(db, actor)
        row = _visit(db, visit_id, body.get("expected_visit_version"))
        item = dict(patient_id=row["patient_id"], from_visit_id=visit_id, body=_text(body, "body"),
                    actor=actor, created_at=time.time())
        key = db.execute("INSERT INTO visit_carryovers(patient_id,from_visit_id,body,actor,created_at) "
                         "VALUES(?,?,?,?,?)", tuple(item.values())).lastrowid
        item["carryover_id"] = key
        audit(db, actor, "visit_carryover.add", key, None, item)
        return item


def _before(source, target):
    """On the same day, a completed visit must be demonstrably earlier. Never infer order from ids."""
    if source["visit_date"] != target["visit_date"]:
        return source["visit_date"] < target["visit_date"]
    start = source["actual_start_time"] or source["start_time"]
    cutoff = target["actual_start_time"] or target["start_time"]
    return bool(source["status"] == "done" and start and cutoff and start < cutoff
                and not source["actual_end_next_day"]
                and (not source["actual_end_time"] or source["actual_end_time"] <= cutoff))


def mark(db, key, visit_id, body, *, actor):
    with transaction(db):
        records.require_actor(db, actor)
        action = body.get("action")
        if action not in ("checked", "carried", "withdrawn"):
            raise records.InvalidFields(["action"])
        source = db.execute("SELECT c.patient_id,v.visit_date,v.status,v.version,v.start_time,v.actual_start_time,"
                            "v.actual_end_time,v.actual_end_next_day FROM visit_carryovers c "
                            "JOIN visits v ON v.visit_id=c.from_visit_id WHERE c.carryover_id=?", (key,)).fetchone()
        if source is None:
            raise ValueError("not_found")
        source_version = body.get("expected_source_version")
        if source_version is not None and (type(source_version) is not int or source_version != source["version"]):
            raise Conflict("version_conflict")
        count, closed, carried = db.execute(
            "SELECT COUNT(*),MAX(action!='carried'),MAX(action='carried' AND visit_id=?) "
            "FROM visit_carryover_marks WHERE carryover_id=?", (visit_id, key)).fetchone()
        expected = body.get("expected_version", count + 1)
        if closed or (action == "carried" and carried) or type(expected) is not int or expected != count + 1:
            raise Conflict("version_conflict")
        if visit_id is not None or action != "withdrawn":
            row = _visit(db, visit_id, body.get("expected_visit_version"))
            if row["patient_id"] != source["patient_id"] or not _before(source, row):
                raise records.InvalidFields(["visit"])
        item = dict(carryover_id=key, visit_id=visit_id, action=action, note=_text(body, "note"),
                    actor=actor, at=time.time())
        item["mark_id"] = db.execute("INSERT INTO visit_carryover_marks(carryover_id,visit_id,action,note,actor,at) "
                                     "VALUES(?,?,?,?,?,?)", tuple(item.values())).lastrowid
        audit(db, actor, "visit_carryover.mark", key, None, item)
        return item
