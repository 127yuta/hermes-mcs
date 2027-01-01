"""次の訪問で確かめることと、確認・持ち越し・取り下げの履歴。"""
import json
import time
from datetime import date

import homecare_records as records
from homecare_store import Conflict, audit, transaction
import homecare_visits as visits


_SOURCE = (
    "c.patient_id,c.from_visit_id,v.visit_date AS from_visit_date,v.status AS from_visit_status,"
    "v.version AS from_visit_version,v.start_time AS from_start_time,v.actual_start_time AS from_actual_start_time,"
    "v.actual_end_time AS from_actual_end_time,v.actual_end_next_day AS from_actual_end_next_day")


def _order(source, target):
    """Use the same clock evidence for reads and writes. A plan is never proof of order."""
    if (source["from_visit_id"] == target["visit_id"] or source["patient_id"] != target["patient_id"]
            or "cancelled" in (source["from_visit_status"], target["status"])):
        return "exclude", "同じ訪問や取り消した訪問では確認できません。"
    days = (date.fromisoformat(target["visit_date"]) - date.fromisoformat(source["from_visit_date"])).days
    next_day = bool(source["from_actual_end_next_day"])
    if days < 0:
        return "exclude", "確認先より後の訪問です。"
    if days > int(next_day):
        return "earlier", ""
    if source["from_visit_status"] != "done" or target["status"] != "done":
        return "unknown", "両方の訪問を完了してから、実績時刻を確かめてください。"
    end, start = source["from_actual_end_time"], target["actual_start_time"]
    if not records.clock_time(end) or not records.clock_time(start):
        return "unknown", "元の訪問の実績終了と今回の実績開始を確かめてください。"
    if days == int(next_day) and end < start:
        return "earlier", ""
    target_end, source_start = target["actual_end_time"], source["from_actual_start_time"]
    if (not days and not target["actual_end_next_day"] and records.clock_time(target_end)
            and records.clock_time(source_start) and target_end < source_start):
        return "exclude", "確認先より後の訪問です。"
    return "unknown", "元の訪問の終了と今回の開始が同時か、実績が重なっています。"


def earlier_visit(source, target):
    """Compare two complete visit rows using the same actual-time rules as a checked mark."""
    origin = {"patient_id": source["patient_id"], "from_visit_status": source["status"]}
    for name in ("visit_id", "visit_date", "actual_start_time", "actual_end_time", "actual_end_next_day"):
        origin["from_" + name] = source[name]
    return _order(origin, target)[0] == "earlier"


def pending_for_visits(db, visits_by_patient):
    """Pair each open note with the first possible visit in the caller's scoped, ordered lists.

    An uncertain order still calls for review. Only a confirmed earlier visit can be marked checked.
    """
    if not visits_by_patient:
        return
    for row in db.execute(
            f"SELECT {_SOURCE},c.carryover_id,COALESCE(m.mark_version,0) AS latest "
            "FROM visit_carryovers c JOIN visits v ON v.visit_id=c.from_visit_id AND v.patient_id=c.patient_id "
            "LEFT JOIN visit_carryover_results m ON m.mark_id=(SELECT MAX(mark_id) FROM visit_carryover_marks "
            "WHERE carryover_id=c.carryover_id) WHERE c.patient_id IN (SELECT value FROM json_each(?)) "
            "AND v.status!='cancelled' AND NOT EXISTS (SELECT 1 FROM visit_carryover_results a "
            "WHERE a.carryover_id=c.carryover_id AND a.action!='carried')",
            (json.dumps(list(visits_by_patient)),)):
        for visit in visits_by_patient[row["patient_id"]]:
            if _order(row, visit)[0] != "exclude":
                yield row, visit
                break


def without_next_visit(db, patient_ids, *, exclude=()):
    """Open notes whose patient has no planned visit that could ever confirm them (#1951).

    A planned, non-cancelled visit the ordering rules do not exclude is a target, whenever it is.
    A missing target is a fact of the current schedule: the same note returns to the normal path
    the moment a visit is planned again. Nothing is fabricated and no date is invented.
    `patient_ids` None means the unrestricted scope; `exclude` skips patients the caller already shows."""
    if patient_ids is not None and not patient_ids:
        return []
    clause, args = "", ()
    if patient_ids is not None:
        clause = " AND c.patient_id IN (SELECT value FROM json_each(?))"
        args = (json.dumps(list(patient_ids)),)
    rows = list(db.execute(
        f"SELECT {_SOURCE},c.carryover_id,c.body,COALESCE(m.mark_version,0) AS latest "
        "FROM visit_carryovers c JOIN visits v ON v.visit_id=c.from_visit_id AND v.patient_id=c.patient_id "
        "LEFT JOIN visit_carryover_results m ON m.mark_id=(SELECT MAX(mark_id) FROM visit_carryover_marks "
        "WHERE carryover_id=c.carryover_id) WHERE v.status!='cancelled'" + clause +
        " AND NOT EXISTS (SELECT 1 FROM visit_carryover_results a "
        "WHERE a.carryover_id=c.carryover_id AND a.action!='carried')", args))
    if not rows:
        return []
    # The unrestricted scope reads the planned visits of the candidate patients only: one bounded query.
    ids = json.dumps(list({row["patient_id"] for row in rows}))
    planned = {}
    for visit in db.execute(
            "SELECT visit_id,patient_id,visit_date,status,version,start_time,actual_start_time,actual_end_time,"
            "actual_end_next_day FROM visits WHERE status='planned' AND patient_id IN "
            "(SELECT value FROM json_each(?)) ORDER BY visit_date,visit_id", (ids,)):
        planned.setdefault(visit["patient_id"], []).append(dict(visit))
    out = []
    for row in rows:
        row = dict(row)
        if row["patient_id"] in exclude:
            continue
        if not any(_order(row, visit)[0] != "exclude" for visit in planned.get(row["patient_id"], [])):
            out.append(row)
    return out


def _separate_checks(db, patient, keys, modules):
    """Consult installed extensions even when inactive. Only return whether a single mark is safe."""
    blocked = set()
    if keys:
        for module in modules:
            check = getattr(module.api, "carryover_scopes", None)
            if check:
                blocked.update(check(db, patient, keys))
    return blocked


def for_patient(db, patient_id, *, visit_id=None, target_id=None, modules=()):
    """Open items first, oldest first within each group. A visit filter names the source."""
    records.get(db, "patient", patient_id)
    if target_id is not None:
        target = db.execute("SELECT * FROM visits WHERE patient_id=? AND visit_id=?",
                            (patient_id, target_id)).fetchone()
        if target is None:
            raise ValueError("not_found")
    where = " AND c.from_visit_id=?" if visit_id is not None else ""
    args = (patient_id, visit_id) if where else (patient_id,)
    items = {row["carryover_id"]: dict(row, carried=0, state="open", version=1, recheck=False, marks=[])
             for row in db.execute(
        f"SELECT {_SOURCE},c.carryover_id,c.body,c.actor,c.created_at,s.name AS actor_name FROM visit_carryovers c "
        "JOIN visits v ON v.visit_id=c.from_visit_id JOIN staff s ON s.staff_id=c.actor "
        "WHERE c.patient_id=?" + where + " ORDER BY c.carryover_id", args)}
    for mark in db.execute(
            "SELECT m.*, r.reason AS recheck,s.name AS actor_name FROM visit_carryover_marks m "
            "LEFT JOIN visit_carryover_rechecks r USING(mark_id) JOIN visit_carryovers c USING(carryover_id) "
            "JOIN staff s ON s.staff_id=m.actor WHERE c.patient_id=?" + where + " ORDER BY m.mark_id", args):
        item = items[mark["carryover_id"]]
        item["marks"].append(dict(mark))
        item["version"] += 1
        item["recheck"] = bool(mark["recheck"])
        if mark["recheck"]:
            continue
        if mark["action"] == "carried":
            item["carried"] += 1
        else:
            item["state"] = mark["action"]
    pending = {key for key, item in items.items() if item["state"] == "open"}
    for key in _separate_checks(db, patient_id, pending, modules):
        items[key]["separate_checks"] = True
    if target_id is not None:
        for item in items.values():
            item["order"], item["order_reason"] = _order(item, target)
            item.update(target_id=target_id, target_version=target["version"])
    return sorted(items.values(), key=lambda item: item["state"] != "open")


def attach(db, patient_id, rows):
    """Read summaries only for this page, without loading the patient's entire mark history."""
    by_visit = {row["visit_id"]: row for row in rows}
    for row in rows:
        row["carryovers"] = []
    if not by_visit:
        return
    # Joining the results view here materializes every patient's marks before the page filter.
    for item in db.execute(
            "SELECT c.carryover_id,c.from_visit_id,c.body,"
            "COUNT(CASE WHEN r.mark_id IS NULL AND m.action='carried' THEN 1 END) AS carried,"
            "COUNT(m.mark_id)+1 AS version,"
            "COALESCE(MAX(r.mark_id)=MAX(m.mark_id),0) AS recheck,"
            "COALESCE(MAX(CASE WHEN r.mark_id IS NULL AND m.action!='carried' THEN m.action END),'open') AS state "
            "FROM visit_carryovers c LEFT JOIN visit_carryover_marks m USING(carryover_id) "
            "LEFT JOIN visit_carryover_rechecks r USING(mark_id) "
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


def mark(db, key, visit_id, body, *, actor, modules=()):
    with transaction(db):
        records.require_actor(db, actor)
        action = body.get("action")
        if action not in ("checked", "carried", "withdrawn"):
            raise records.InvalidFields(["action"])
        source = db.execute(f"SELECT {_SOURCE} FROM visit_carryovers c "
                            "JOIN visits v ON v.visit_id=c.from_visit_id WHERE c.carryover_id=?", (key,)).fetchone()
        if source is None:
            raise ValueError("not_found")
        if action == "checked" and key in _separate_checks(db, source["patient_id"], {key}, modules):
            raise Conflict("version_conflict")
        source_version = body.get("expected_source_version")
        if source_version is not None and (type(source_version) is not int
                                           or source_version != source["from_visit_version"]):
            raise Conflict("version_conflict")
        count, closed, carried = db.execute(
            "SELECT COUNT(*),MAX(action!='carried'),MAX(action='carried' AND visit_id=?) "
            "FROM visit_carryover_results WHERE carryover_id=?", (visit_id, key)).fetchone()
        expected = body.get("expected_version", count + 1)
        if closed or (action == "carried" and carried) or type(expected) is not int or expected != count + 1:
            raise Conflict("version_conflict")
        target_version = None
        if visit_id is not None or action != "withdrawn":
            row = _visit(db, visit_id, body.get("expected_visit_version"))
            if _order(source, row)[0] != "earlier":
                raise records.InvalidFields(["visit"])
            target_version = row["version"]
            if source["from_visit_date"] == row["visit_date"] or source["from_actual_end_next_day"]:
                if source_version is None or body.get("expected_visit_version") is None or "expected_version" not in body:
                    raise Conflict("version_conflict")
        item = dict(carryover_id=key, visit_id=visit_id, action=action, note=_text(body, "note"),
                    actor=actor, at=time.time(), source_version=source["from_visit_version"], visit_version=target_version)
        item["mark_id"] = db.execute(
            "INSERT INTO visit_carryover_marks(carryover_id,visit_id,action,note,actor,at,source_version,visit_version) "
            "VALUES(?,?,?,?,?,?,?,?)", tuple(item.values())).lastrowid
        audit(db, actor, "visit_carryover.mark", key, None, item)
        return item
