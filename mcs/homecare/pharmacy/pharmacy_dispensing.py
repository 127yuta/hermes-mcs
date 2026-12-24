"""処方ごとの調剤指図。現在の工程は一覧用に保持し、実施者と確認内容は追記した履歴から読む。"""
import json
import time

import homecare_links
import homecare_outputs
import homecare_settings
from homecare_records import (InvalidFields, calendar_date, clock_time, page, record_id, require_actor,
                              require_same_version, text_field)
from homecare_store import Conflict, audit, transaction
import pharmacy_prescriptions
from pharmacy_settings import SETTINGS
from pharmacy_staff import require_pharmacist

STEPS = ("input", "packaging", "audit", "stapling", "set")
CHECKS = ("prescription", "drug", "packaging", "label", "patient")
_SELECT = """SELECT o.*, p.name AS patient_name, e.visit_id, r.issued_on,
  (SELECT actor_staff_id FROM pharmacy_dispensing_events x
   WHERE x.order_id=o.order_id AND x.order_version=o.version AND x.action='start') AS assignee,
  (r.voided_at IS NOT NULL OR r.version<>o.prescription_version) AS stale
  FROM pharmacy_dispensing_orders o JOIN patients p USING(patient_id)
  JOIN pharmacy_prescriptions r ON r.prescription_id=o.prescription_id AND r.patient_id=o.patient_id
  LEFT JOIN pharmacy_visit_episodes e ON e.episode_id=o.episode_id"""


def board(db, params, ctx):
    clause, values = homecare_links.scope_clause(db, ctx.allowed, "o.patient_id")
    for key, column in (("status", "o.status"), ("step", "o.step"), ("patient", "o.patient_id"), ("due_on", "o.due_on")):
        value = params.get(key)
        if value:
            if key == "patient":
                value = record_id(value)
            elif not isinstance(value, str) or (key == "due_on" and not calendar_date(value)):
                raise ValueError("bad_request")
            clause += f" AND {column}=?"
            values = (*values, value)

    def fetch(limit, offset):
        return [dict(row) for row in db.execute(
            _SELECT + " WHERE 1" + clause +
            " ORDER BY o.priority='urgent' DESC,o.priority='high' DESC,o.due_on IS NULL,o.due_on,o.order_id LIMIT ? OFFSET ?",
            (*values, limit, offset))]
    return page(fetch, params, size=50)


def by_visits(db, params, ctx):
    ids = params.get("visit_ids")
    if isinstance(ids, str):
        ids = ids.split(",")
    if not isinstance(ids, list) or len(ids) > 500:
        raise ValueError("bad_request")
    visits = [record_id(value) for value in ids]
    clause, values = homecare_links.scope_clause(db, ctx.allowed, "o.patient_id")
    result = {str(key): [] for key in visits}
    for row in db.execute(_SELECT + " WHERE e.visit_id IN (SELECT value FROM json_each(?))"
                          " AND o.status!='cancelled' AND r.voided_at IS NULL AND r.version=o.prescription_version" +
                          clause + " ORDER BY o.order_id", (json.dumps(visits), *values)):
        result[str(row["visit_id"])].append(dict(row))
    return {"visits": result}


def _order(db, key):
    row = db.execute(_SELECT + " WHERE o.order_id=?", (key,)).fetchone()
    if not row:
        raise ValueError("not_found")
    order = dict(row)
    events = []
    for event in db.execute("SELECT * FROM pharmacy_dispensing_events WHERE order_id=? ORDER BY order_version", (key,)):
        item = dict(event)
        item["checks"] = json.loads(item.pop("checks_json"))
        item["removal"] = json.loads(item.pop("removal_json") or "null")
        events.append(item)
    order["events"] = events
    order["workers"] = sorted({e["actor_staff_id"] for e in events if e["step"] in STEPS[:2]
                               and e["action"] in ("start", "done")})
    order["started"] = bool(events and events[-1]["action"] == "start")
    return order


def detail(db, params, ctx):
    key = record_id(params.get("id"))
    homecare_links.require_row_patient_scope(db, "pharmacy_dispensing_orders", "order_id", key, ctx.allowed)
    order = _order(db, key)
    return {"record": order, "prescription": pharmacy_prescriptions.prescription(db, order["prescription_id"]),
            "allow_exception": homecare_settings.stored_value(db, SETTINGS, "pharmacy.audit.allow_same_person_exception"),
            "reason_required": homecare_settings.stored_value(db, SETTINGS, "pharmacy.audit.exception_reason_required")}


def _text(body, key, limit=500, required=True):
    bad = []
    value = text_field(body, bad, key, limit, required=required)
    if bad:
        raise InvalidFields(bad)
    return value


def _checks(db, values):
    if not isinstance(values, dict) or set(values) != set(CHECKS):
        raise InvalidFields(["checks"])
    result = {}
    for key, item in values.items():
        if not isinstance(item, dict) or item.get("result") not in ("done", "not_applicable"):
            raise InvalidFields(["checks"])
        staff = record_id(item.get("staff_id"))
        if not db.execute("SELECT 1 FROM staff WHERE staff_id=? AND active=1", (staff,)).fetchone():
            raise InvalidFields(["staff_id"])
        result[key] = {"result": item["result"], "staff_id": staff,
                       "reason": _text(item, "reason", 200, item["result"] == "not_applicable")}
    return result


def _removal(body):
    item = body.get("removal")
    if not isinstance(item, dict) or item.get("disposition") not in ("store", "return", "consult"):
        raise InvalidFields(["removal"])
    quantity = item.get("quantity")
    if type(quantity) not in (int, float) or not 0 < quantity <= 1000000:
        raise InvalidFields(["quantity"])
    return {"drug": _text(item, "drug", 100), "quantity": quantity, "unit": _text(item, "unit", 20),
            "disposition": item["disposition"], "related": _text(item, "related", 200, False)}


def _unique_open(db, rx, kind):
    if db.execute("SELECT 1 FROM pharmacy_dispensing_orders WHERE prescription_id=? AND kind=? AND status='open'",
                  (rx, kind)).fetchone():
        raise Conflict("version_conflict")


def _create(db, body, actor):
    rx = pharmacy_prescriptions.prescription(db, record_id(body.get("prescription")))
    require_same_version(rx, body.get("expected_version"))
    if rx["voided_at"] is not None:
        raise ValueError("prescription_voided")
    patient = rx["patient_id"]
    episode = body.get("episode_id")
    if episode is not None:
        episode = record_id(episode)
        if not db.execute("SELECT 1 FROM pharmacy_visit_episodes WHERE episode_id=? AND patient_id=?",
                          (episode, patient)).fetchone():
            raise InvalidFields(["episode_id"])
    if "patient" in body and record_id(body["patient"]) != patient:
        raise InvalidFields(["patient"])
    kind = body.get("kind", rx["prescription_kind"] or "regular")
    priority = body.get("priority", "normal")
    due = body.get("due_on") or None
    if kind not in ("regular", "temporary", "partial") or priority not in ("normal", "high", "urgent"):
        raise InvalidFields(["kind", "priority"])
    if due is not None and not calendar_date(due):
        raise InvalidFields(["due_on"])
    _unique_open(db, rx["prescription_id"], kind)
    now = time.time()
    key = db.execute("INSERT INTO pharmacy_dispensing_orders(patient_id,prescription_id,prescription_version,"
                     "episode_id,kind,priority,due_on,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (patient, rx["prescription_id"], rx["version"], episode, kind, priority, due, actor, now, now)).lastrowid
    order = _order(db, key)
    audit(db, actor, "pharmacy.dispensing.create", key, None, {"prescription_id": rx["prescription_id"],
          "patient_id": patient, "kind": kind, "episode_id": episode, "priority": priority, "due_on": due})
    if body.get("input_done") is True:
        if rx["entry_method"] not in ("import", "read"):
            raise InvalidFields(["input_done"])
        return _append(db, order, actor, "input", "done", "packaging", "open")
    return order


def _append(db, order, actor, step, action, next_step, status, *, reason="", checks=None, same=False,
            recheck=None, removal=None):
    key, version, now = order["order_id"], order["version"] + 1, time.time()
    db.execute("INSERT INTO pharmacy_dispensing_events(order_id,order_version,step,action,checks_json,reason,"
               "same_person,recheck_at,removal_json,actor_staff_id,at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (key, version, step, action, json.dumps(checks or {}, ensure_ascii=False), reason, int(same), recheck,
                json.dumps(removal, ensure_ascii=False) if removal else None, actor, now))
    db.execute("UPDATE pharmacy_dispensing_orders SET step=?,status=?,version=?,updated_at=? WHERE order_id=?",
               (next_step, status, version, now, key))
    updated = _order(db, key)
    # The drug and disposition stay on the immutable event, identified here by event_id.
    logged = {k: v for k, v in updated["events"][-1].items() if k != "removal"}
    audit(db, actor, "pharmacy.dispensing." + action, key, {"step": order["step"], "status": order["status"]},
          {"event": logged, "step": next_step, "status": status})
    return updated


def _advance(db, order, body, ctx):
    step, action, actor = body.get("step"), body.get("action"), ctx.actor
    current = order["step"]
    if step not in STEPS:
        raise InvalidFields(["step"])
    if step == "audit" or action == "removal":
        require_pharmacist(db, actor, ctx.registry)
    if action in ("remand", "removal"):
        if order["status"] == "ready":
            _unique_open(db, order["prescription_id"], order["kind"])
        reason = _text(body, "reason")
        if action == "removal":
            if current != "set" or step != current:
                raise ValueError("bad_transition")
            return _append(db, order, actor, step, action, "audit", "open", reason=reason, removal=_removal(body))
        if STEPS.index(step) > STEPS.index(current):
            raise ValueError("bad_transition")
        # A return even to stapling or assembly requires a fresh audit.
        target = STEPS[min(STEPS.index(step), STEPS.index("audit"))]
        return _append(db, order, actor, step, action, target, "open", reason=reason)
    if order["status"] != "open" or step != current:
        raise ValueError("bad_transition")
    if action == "start" and not order["started"]:
        return _append(db, order, actor, step, action, current, "open")
    if action == "not_applicable" and step == "packaging":
        return _append(db, order, actor, step, action, "audit", "open", reason=_text(body, "reason"))
    if action != "done":
        raise ValueError("bad_transition")
    if step == "audit":
        same = actor in order["workers"]
        reason, when = "", None
        if same:
            if not homecare_settings.stored_value(db, SETTINGS, "pharmacy.audit.allow_same_person_exception"):
                raise ValueError("bad_transition")
            when = body.get("recheck_at")
            if body.get("same_person") is not True or not (
                    isinstance(when, str) and len(when) == 16 and when[10] == "T"
                    and calendar_date(when[:10]) and clock_time(when[11:])):
                raise InvalidFields(["same_person", "recheck_at"])
            required = homecare_settings.stored_value(db, SETTINGS, "pharmacy.audit.exception_reason_required")
            reason = _text(body, "reason", required=required)
        return _append(db, order, actor, step, action, "stapling", "open", checks=_checks(db, body.get("checks")),
                       same=same, reason=reason, recheck=when)
    if step == "set":
        return _append(db, order, actor, step, action, step, "ready")
    return _append(db, order, actor, step, action, STEPS[STEPS.index(step) + 1], "open")


def write(db, body, op, ctx):
    with transaction(db):
        require_actor(db, ctx.actor)
        if op == "dispensing.create":
            return {"record": _create(db, body, ctx.actor)}
        order = _order(db, record_id(body.get("id")))
        require_same_version(order, body.get("expected_version"))
        if order["status"] == "cancelled":
            raise ValueError("bad_transition")
        if op == "dispensing.cancel":
            return {"record": _append(db, order, ctx.actor, order["step"], "cancel", order["step"], "cancelled",
                                      reason=_text(body, "reason"))}
        if order["stale"]:
            raise Conflict("version_conflict")
        if op == "dispensing.issue":
            sheet = body.get("sheet")
            if sheet not in ("work", "set"):
                raise InvalidFields(["sheet"])
            scope = {"order_id": order["order_id"], "version": order["version"], "patient_id": order["patient_id"]}
            homecare_outputs.record_output(db, ctx.actor, "dispensing-" + sheet, scope, "print", "document", 1)
            return detail(db, body, ctx)
        return {"record": _advance(db, order, body, ctx)}
