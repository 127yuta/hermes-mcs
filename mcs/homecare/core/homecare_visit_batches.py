"""Atomic batches of visit writes, their idempotency keys and person-confirmed reversal."""
from __future__ import annotations

import hashlib
import json
import time

import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_visits as visits

MAX_OPERATIONS = 200
CORE_KINDS = {"core.series", "core.facility_visit", "core.absence", "core.proposal", "core.reassign", "core.revert",
              "core.route"}
VISIT_FIELDS = ("staff_id", "kind", "visit_date", "start_time", "planned_minutes", "status", "note",
                "actual_start_time", "actual_end_time", "actual_end_next_day", "time_confirmed")


def review_digest(visits, *, scope=None):
    """Bind a preview to its ordered visit ids and versions, optionally within a versioned record."""
    pairs = [[visit["visit_id"], visit["version"]] for visit in visits]
    payload = pairs if scope is None else [scope, pairs]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def batch(db, batch_id):
    row = db.execute("SELECT b.*, s.name AS actor_name FROM visit_batches b JOIN staff s ON s.staff_id=b.actor_staff_id "
                     "WHERE batch_id=?", (batch_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    answer = dict(row)
    answer["items"] = [dict(item) for item in db.execute(
        "SELECT i.*, v.patient_id, v.visit_date, v.start_time, v.status, v.kind, v.staff_id, v.round_id, v.version AS current_version, "
        "v.actual_start_time, v.actual_end_time, v.actual_end_next_day, r.status AS round_status, p.name AS patient_name "
        "FROM visit_batch_items i JOIN visits v USING(visit_id) JOIN patients p USING(patient_id) "
        "LEFT JOIN visit_rounds r ON r.round_id=v.round_id "
        "WHERE batch_id=? ORDER BY item_order", (batch_id,))]
    return answer


def absence_history(db, patient_id, *, limit=50):
    """The same recent cancellations per absence as list_batches, in a single read for the register."""
    return [dict(row) for row in db.execute(
        "WITH ranked AS (SELECT a.absence_id, b.batch_id,b.status,b.at,b.actor_staff_id,"
        "row_number() OVER (PARTITION BY a.absence_id ORDER BY b.at DESC,b.batch_id DESC) AS position "
        "FROM patient_absences a JOIN visit_batches b ON json_extract(b.source_json,'$.absence_id')=a.absence_id "
        "WHERE a.patient_id=? AND b.kind='core.absence') "
        "SELECT ranked.*, (SELECT count(*) FROM visit_batch_items i WHERE i.batch_id=ranked.batch_id) AS item_count "
        "FROM ranked WHERE position<=? ORDER BY absence_id,position", (patient_id, limit))]


def list_batches(db, *, visit_id=None, day=None, kind=None, absence_id=None, limit=50, patients=None, route_staff=None):
    """Recent batches with their item count, optionally narrowed to one visit, visit day, kind or source absence."""
    where, params, item = [], [], []
    # Both the date/visit match and the total must see the same set of visits.
    # Filter before LIMIT so recent hidden batches cannot crowd out visible ones.
    prefix = ""
    items = "visit_batch_items"
    if patients is not None:
        clause, values = links.patients_clause(patients, "v.patient_id")
        prefix = ("WITH visible_items AS (SELECT i.batch_id,i.visit_id FROM visit_batch_items i "
                  "JOIN visits v USING(visit_id) WHERE 1" + clause + ") ")
        params.extend(values)
        items = "visible_items"
    if visit_id is not None:
        item.append("i.visit_id=?")
        params.append(visit_id)
    if day:
        item.append("v.visit_date=?")
        params.append(day)
    if item:
        where.append(f"EXISTS (SELECT 1 FROM {items} i JOIN visits v USING(visit_id) WHERE i.batch_id=b.batch_id AND "
                     + " AND ".join(item) + ")")
    elif patients is not None:
        where.append("EXISTS (SELECT 1 FROM visible_items i WHERE i.batch_id=b.batch_id)")
    if kind:
        where.append("b.kind=?")
        params.append(kind)
    if route_staff is not None:
        where.append("b.kind='core.route' AND json_extract(b.source_json,'$.staff')=?")
        params.append(route_staff)
        if patients is not None:
            # A reversal affects the entire batch. Do not offer one spanning a different display scope.
            where.append("NOT EXISTS (SELECT visit_id FROM visit_batch_items WHERE batch_id=b.batch_id "
                         "EXCEPT SELECT visit_id FROM visible_items WHERE batch_id=b.batch_id)")
    if absence_id is not None:
        where.append("json_extract(b.source_json,'$.absence_id')=?")
        params.append(absence_id)
    sql = (prefix + f"SELECT b.*, s.name AS actor_name, (SELECT count(*) FROM {items} c WHERE c.batch_id=b.batch_id) "
           "AS item_count FROM visit_batches b JOIN staff s ON s.staff_id=b.actor_staff_id")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY b.at DESC,b.batch_id DESC LIMIT ?"
    rows = [dict(row) for row in db.execute(sql, (*params, limit))]
    if patients is not None:
        for row in rows:
            _hide_source(row)
    return rows


def _hide_source(record):
    # These identify the original request, which may cover other patients.
    record["source_json"] = record["request_key"] = None


def restrict_batch(record, patients, *, plan=None):
    """Apply the read scope to a batch and its matching reversal preview together."""
    if patients is None:
        return
    _hide_source(record)
    for container in (record, plan):
        if container is None:
            continue
        original = container["items"]
        visible = [item for item in original if item["patient_id"] in patients]
        if not visible:
            raise ValueError("not_found")
        if plan is not None and len(visible) != len(original):
            # Undo applies to the whole batch. Never offer confirmation of a partial preview.
            plan["digest"] = None
        for index, item in enumerate(visible, 1):
            item["item_order"] = index
        container["items"] = visible


def _check_kind(registry, kind):
    if kind in CORE_KINDS:
        return
    module = kind.split(".", 1)[0] if isinstance(kind, str) else ""
    if not isinstance(kind, str) or "." not in kind or module not in {item.name for item in registry.modules}:
        raise records.InvalidFields(["kind"])


def _existing(db, request_key):
    if request_key is None:
        return None
    row = db.execute("SELECT batch_id FROM visit_batches WHERE request_key=?", (request_key,)).fetchone()
    return None if row is None else batch(db, row["batch_id"])


def _replay(db, found, kind, operations, actor, source):
    """A proposal id describes its inputs, not the patient order and times finally confirmed."""
    original = json.loads(found["source_json"]) if found["source_json"] is not None else None
    if (found["actor_staff_id"] != actor or found["kind"] != kind or source != original
            or len(found["items"]) != len(operations)):
        raise records.InvalidFields(["request_key"])
    if found["status"] != "confirmed" or any(
            item["current_version"] != item["after_version"] for item in found["items"]):
        raise homecare_store.Conflict("batch_stale")
    rows = [visits.visit(db, item["visit_id"]) for item in found["items"]]
    for operation, item, row in zip(operations, found["items"], rows):
        if (not isinstance(operation, dict) or operation.get("op") != item["operation"]
                or not isinstance(operation.get("values"), dict)):
            raise records.InvalidFields(["request_key"])
        if item["operation"] == "create":
            if operation["values"].get("patient_id") != row["patient_id"]:
                raise records.InvalidFields(["request_key"])
        elif operation.get("visit_id") != row["visit_id"]:
            raise records.InvalidFields(["request_key"])
        if kind == "core.proposal" and any(row[key] != operation["values"].get(key)
                                           for key in ("staff_id", "kind", "visit_date", "start_time", "planned_minutes")):
            raise records.InvalidFields(["request_key"])
    return {"batch": found, "reused": True, "visits": rows}


def apply_tx(db, registry, kind, operations, *, actor, source=None, request_key=None, recheck=None,
             checked_progress=None):
    """The checked batch application inside a caller's transaction; every visit write uses the one-visit checks."""
    if not db.in_transaction:
        raise RuntimeError("visit batch write outside transaction")
    records.require_actor(db, actor)
    _check_kind(registry, kind)
    if not isinstance(operations, list) or not 1 <= len(operations) <= MAX_OPERATIONS:
        raise records.InvalidFields(["operations"])
    if request_key is not None and (not isinstance(request_key, str) or not 8 <= len(request_key) <= 120):
        raise records.InvalidFields(["request_key"])
    found = _existing(db, request_key)
    if found is not None:
        return _replay(db, found, kind, operations, actor, source)
    if recheck is not None and not recheck(db):
        raise homecare_store.Conflict("batch_stale")
    # A period can move many appointments. Resolve progress once, after the replay and source checks.
    moving = [op["visit_id"] for op in operations if isinstance(op, dict) and op.get("op") == "update"
              and type(op.get("visit_id")) is int and isinstance(op.get("values"), dict)
              and op["values"].keys() & {"start_time", "visit_date", "staff_id"}]
    # Reuse only visits already checked by the caller inside the same transaction.
    checked = checked_progress or {}
    holds = visits.under_way_ids(db, registry, [vid for vid in moving if vid not in checked])
    holds.update(vid for vid in moving if visits.under_way(checked.get(vid)))
    source_json = None if source is None else json.dumps(source, ensure_ascii=False, separators=(",", ":"))
    batch_id = db.execute("INSERT INTO visit_batches(kind,actor_staff_id,at,source_json,request_key) VALUES(?,?,?,?,?)",
                          (kind, actor, time.time(), source_json, request_key)).lastrowid
    written = []
    try:
        for index, operation in enumerate(operations, 1):
            if not isinstance(operation, dict) or records.unknown_fields(operation, ("op", "visit_id", "values", "expected_version")):
                raise records.InvalidFields(["operations"])
            action = operation.get("op")
            values = operation.get("values")
            if not isinstance(values, dict) or "round_id" in values or action == "update" and "patient_id" in values:
                raise records.InvalidFields(["operations"])
            before = None
            if action == "create":
                row = visits.create_tx(db, registry, values, actor=actor)
            elif action == "update":
                if type(operation.get("visit_id")) is not int or type(operation.get("expected_version")) is not int:
                    raise records.InvalidFields(["operations"])
                before = visits.visit(db, operation.get("visit_id"))
                row = visits.update_tx(db, registry, operation.get("visit_id"), values,
                                       expected_version=operation.get("expected_version"), actor=actor, progress_holds=holds)
            else:
                raise records.InvalidFields(["operations"])
            db.execute("INSERT INTO visit_batch_items(batch_id,visit_id,operation,before_json,after_version,item_order) "
                       "VALUES(?,?,?,?,?,?)",
                       (batch_id, row["visit_id"], action,
                        None if before is None else json.dumps(before, ensure_ascii=False, separators=(",", ":")),
                        row["version"], index))
            written.append(row)
    except (records.InvalidFields, ValueError, homecare_store.Conflict) as exc:
        setattr(exc, "batch_index", len(written) + 1)
        raise
    created = batch(db, batch_id)
    homecare_store.audit(db, actor, "visit_batch.apply", batch_id, None,
                         {"kind": kind, "count": len(written), "visit_ids": [row["visit_id"] for row in written]})
    return {"batch": created, "reused": False, "visits": written}


def apply(db, registry, kind, operations, *, actor, source=None, request_key=None, recheck=None):
    with homecare_store.transaction(db):
        return apply_tx(db, registry, kind, operations, actor=actor, source=source,
                        request_key=request_key, recheck=recheck)


def revert_plan(db, registry, batch_id):
    """Which items of a confirmed batch can still be reversed, and why the others cannot."""
    current = batch(db, batch_id)
    companions = visits.companions_of(db, [item["visit_id"] for item in current["items"]])
    held = visits.under_way_ids(db, registry, [item["visit_id"] for item in current["items"] if item["status"] == "planned"])
    rows = []
    for item in current["items"]:
        reason = None
        if item["status"] == "done":
            # Recording a completed visit also changes its version. Show the more specific reason.
            reason = "already_done"
        elif item["current_version"] != item["after_version"]:
            # This also covers an item an earlier partial revert of the same batch already restored.
            reason = "changed_after_batch"
        elif item["visit_id"] in held:
            reason = "under_way"
        elif item["round_status"] not in (None, "planned"):
            reason = "round_not_planned"
        elif item["operation"] == "update":
            before = json.loads(item["before_json"])
            going = {entry["staff_id"] for entry in companions.get(item["visit_id"], ())}
            if not visits.kind_allowed(registry, before["kind"], item["kind"]):
                reason = "restore_kind_unavailable"
            elif before["staff_id"] != item["staff_id"] and not visits.staff_allowed(
                    db, before["staff_id"], item["staff_id"]):
                reason = "restore_staff_unavailable"
            elif not all(visits.staff_allowed(db, entry["staff_id"], entry["staff_id"] if entry["staff_id"] in going else None)
                         for entry in before.get("companions", ())):
                reason = "restore_staff_unavailable"
            elif visits.leaves_round(db, item, before):
                item["leaves_round"] = True
        rows.append({**item, "revertible": reason is None, "skip_reason": reason})
    scope = ["revert", batch_id]
    detached = [item["visit_id"] for item in rows if item.get("leaves_round")]
    if detached:
        scope.append(detached)
    period = None
    if current["kind"] == "core.absence":
        period = db.execute(
            "SELECT a.absence_id,a.version FROM patient_absences a JOIN visit_batches b "
            "ON json_extract(b.source_json,'$.absence_id')=a.absence_id WHERE b.batch_id=?", (batch_id,)).fetchone()
        if period is not None:
            scope.extend(period)
    digest = review_digest(({"visit_id": item["visit_id"], "version": item["current_version"]}
                            for item in rows if item["revertible"]), scope=scope)
    result = {"batch": current, "items": rows, "digest": digest}
    if period is not None:
        result["absence"] = dict(period)
    return result


def _values_before(row):
    return {field: row.get(field, 0 if field == "time_confirmed" else None) for field in VISIT_FIELDS} | {
        "companions": visits.companion_values(row)}


def revert(db, registry, batch_id, *, actor, expected_digest=None):
    """Reverse the still-unchanged planned items of one batch in one transaction, as a core.revert batch.

    The batch is marked reverted only when nothing was skipped, so a partly reverted batch stays confirmed."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        plan = revert_plan(db, registry, batch_id)
        original = plan["batch"]
        if original["kind"] == "core.revert":
            raise homecare_store.Conflict("batch_revert_not_allowed")
        if original["status"] != "confirmed":
            raise homecare_store.Conflict("batch_already_reverted")
        if expected_digest is not None and plan["digest"] != expected_digest:
            raise homecare_store.Conflict("batch_stale")
        reversible = [item for item in plan["items"] if item["revertible"]]
        skipped = [item for item in plan["items"] if not item["revertible"]]
        if not reversible:
            raise homecare_store.Conflict("batch_nothing_to_revert")
        reverse_id = db.execute("INSERT INTO visit_batches(kind,actor_staff_id,at,source_json) VALUES('core.revert',?,?,?)",
                                (actor, time.time(), json.dumps({"reverts": batch_id}, separators=(",", ":")))).lastrowid
        written = []
        for index, item in enumerate(reversible, 1):
            if item["operation"] == "create":
                values = {"status": "cancelled"}
            else:
                values = _values_before(json.loads(item["before_json"]))
            before = visits.visit(db, item["visit_id"])
            # revert_plan excluded every visit under way in this same transaction.
            row = visits.update_tx(db, registry, item["visit_id"], values,
                                   expected_version=item["after_version"], actor=actor, progress_holds=frozenset())
            db.execute("INSERT INTO visit_batch_items(batch_id,visit_id,operation,before_json,after_version,item_order) "
                       "VALUES(?,?,?,?,?,?)",
                       (reverse_id, row["visit_id"], "update",
                        json.dumps(before, ensure_ascii=False, separators=(",", ":")), row["version"], index))
            written.append(row)
        if not skipped:
            db.execute("UPDATE visit_batches SET status='reverted',reverted_by=?,reverted_at=? WHERE batch_id=?",
                       (actor, time.time(), batch_id))
        homecare_store.audit(db, actor, "visit_batch.revert", batch_id, original,
                             {"reverted_items": [row["visit_id"] for row in written],
                              "skipped": [{key: item[key] for key in ("visit_id", "skip_reason")} for item in skipped]})
    return {"batch": batch(db, batch_id), "reverted": written, "skipped": skipped}
