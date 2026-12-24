"""訪問時の残薬確認と薬ごとの数量・持ち帰りを記録する。"""
import json
import math
import time

from homecare_records import (InvalidFields, get, page, record_id, require_actor, require_same_version,
                              text_field, unknown_fields)
from homecare_store import Conflict, audit
from pharmacy_receipts import local_minute, patient_reference

TEXT = {"drug_name": 180, "drug_code": 80, "code_system": 40, "unit": 18,
        "storage": 200, "appearance": 200, "note": 300}
FIELDS = (*TEXT, "quantity", "action", "reason", "reuse")
ACTIONS = ("unknown", "continue", "adjust", "return", "disposal_consult", "take_back")
REASONS = ("", "forgot", "stopped", "prn", "surplus", "other")
TAKE = ("taken_at", "taken_by", "taken_quantity", "disposition", "disposition_to")


def item(db, key):
    row = db.execute("SELECT * FROM pharmacy_residual_items WHERE item_key=?", (record_id(key),)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _visit(db, patient, visit):
    return patient_reference(db, patient, "visits", "visit_id", visit)


def check(db, patient, visit):
    row = db.execute("SELECT * FROM pharmacy_residual_checks WHERE visit_id=? AND patient_id=?", (visit, patient)).fetchone()
    legacy = db.execute("SELECT leftover_none FROM pharmacy_visit_records WHERE visit_id=? AND patient_id=?",
                        (visit, patient)).fetchone()
    none = bool(legacy and legacy[0])
    present = db.execute("SELECT 1 FROM pharmacy_residual_items WHERE visit_id=? AND patient_id=? AND removed=0 "
                         "AND (quantity IS NULL OR quantity>0) LIMIT 1", (visit, patient)).fetchone()
    state = row["state"] if row else "none" if none else "unchecked"
    return {"visit_id": visit, "patient_id": patient, "version": row["version"] if row else 0,
            "state": "present" if present else state, "declared": state,
            "conflict": bool(present and (none or state == "none") or none and state != "none")}


def _check_tx(db, patient, visit, state, expected, actor):
    if visit is None or state not in ("none", "unchecked"):
        raise InvalidFields(["visit_id", "state"])
    before = check(db, patient, visit)
    require_same_version(before, expected)
    if state == "none" and before["state"] == "present":
        raise Conflict("bad_transition")
    now = time.time()
    db.execute("INSERT INTO pharmacy_residual_checks(visit_id,patient_id,state,actor_staff_id,created_at,updated_at) "
               "VALUES(?,?,?,?,?,?) ON CONFLICT(visit_id) DO UPDATE SET state=excluded.state,version=version+1,"
               "actor_staff_id=excluded.actor_staff_id,updated_at=excluded.updated_at", (visit, patient, state, actor, now, now))
    after = check(db, patient, visit)
    audit(db, actor, "pharmacy.residual.check", visit, before, after)
    return after


def quantity(value):
    return type(value) in (int, float) and 0 <= value <= 9999 and math.isfinite(value)


def _clean(db, values, before, patient, visit):
    bad = unknown_fields(values, (*FIELDS, "patient_id", "visit_id"))
    merged = {**(before or {}), **values}
    data = {k: text_field(merged, bad, k, limit, required=k == "drug_name") for k, limit in TEXT.items()}
    if bool(data["code_system"]) != bool(data["drug_code"]):
        bad.append("drug_code")
    amount = merged.get("quantity")
    if amount is not None and (not quantity(amount) or not data["unit"]):
        bad.extend(["quantity", "unit"])
    for key, choices in (("reason", REASONS), ("action", ACTIONS)):
        data[key] = merged.get(key, choices[0])
        if data[key] not in choices:
            bad.append(key)
    reuse = merged.get("reuse", False)
    if type(reuse) not in (int, bool) or reuse not in (0, 1):
        bad.append("reuse")
    if bad:
        raise InvalidFields(bad)
    data.update(patient_id=patient, visit_id=visit, quantity=amount, reuse=int(reuse))
    if visit and db.execute(
            "SELECT 1 FROM pharmacy_residual_items WHERE visit_id=? AND removed=0 AND code_system=? AND "
            "CASE WHEN drug_code='' THEN drug_name ELSE drug_code END=? AND item_key<>?",
            (visit, data["code_system"], data["drug_code"] or data["drug_name"], before["item_key"] if before else 0)).fetchone():
        raise Conflict("version_conflict")
    return data


def _take(db, values, before):
    bad = unknown_fields(values, TAKE)
    fields = {key: values.get(key) for key in TAKE}
    if not local_minute(fields["taken_at"]):
        bad.append("taken_at")
    amount = fields["taken_quantity"]
    if not quantity(amount) or not amount or not before["quantity"] or amount > before["quantity"]:
        bad.append("taken_quantity")
    if fields["disposition"] not in ("returned_to", "disposed", "kept_at_office"):
        bad.append("disposition")
    fields["disposition_to"] = text_field(values, bad, "disposition_to", 100, required=True)
    if not fields["taken_by"]:
        bad.append("taken_by")
    if bad:
        raise InvalidFields(bad)
    fields["taken_by"] = record_id(fields["taken_by"])
    get(db, "staff", fields["taken_by"])
    fields["action"] = "return" if fields["disposition"] == "returned_to" else "take_back"
    return fields


def write_tx(db, op, body, *, actor):
    if not db.in_transaction:
        raise RuntimeError("residual outside transaction")
    require_actor(db, actor)
    values = body.get("values", {})
    if not isinstance(values, dict) or unknown_fields(body, ("actor", "values", "item_key", "expected_version", "reason")):
        raise InvalidFields(["values"])
    if op == "residual.check":
        if unknown_fields(values, ("patient_id", "visit_id", "state")) or "item_key" in body:
            raise InvalidFields(["values"])
        patient = record_id(values.get("patient_id"))
        return _check_tx(db, patient, _visit(db, patient, values.get("visit_id")), values.get("state"),
                         body.get("expected_version"), actor)
    before = None if op == "residual.save" and "item_key" not in body else item(db, body.get("item_key"))
    if before:
        require_same_version(before, body.get("expected_version"))
        if before["removed"] or before["taken_at"] and op != "residual.remove":
            raise Conflict("bad_transition")
    extra = {}
    if op == "residual.save":
        patient = record_id(values.get("patient_id", before and before["patient_id"]))
        get(db, "patient", patient)
        visit = _visit(db, patient, values.get("visit_id", before and before["visit_id"]))
        if before and (patient != before["patient_id"] or visit != before["visit_id"]):
            raise InvalidFields(["patient_id", "visit_id"])
        fields = _clean(db, values, before, patient, visit)
    elif op == "residual.take-back":
        fields = _take(db, values, before)
    else:
        bad = []
        extra["removal_reason"] = text_field(body, bad, "reason", 200, required=True)
        if bad or values:
            raise InvalidFields(["reason"])
        fields = {"removed": 1}
    fields.update(actor_staff_id=actor, updated_at=time.time())
    if before:
        key = before["item_key"]
        assignments = ",".join(f"{k}=?" for k in fields)
        db.execute(f"UPDATE pharmacy_residual_items SET {assignments},version=version+1 WHERE item_key=?",
                   (*fields.values(), key))
    else:
        fields["created_at"] = fields["updated_at"]
        key = db.execute(f"INSERT INTO pharmacy_residual_items({','.join(fields)}) VALUES({','.join('?' for _ in fields)})",
                         tuple(fields.values())).lastrowid
    after = item(db, key)
    audit(db, actor, "pharmacy." + op, key, before, {**after, **extra})
    return after


def listing(db, patient, visit, params):
    where, args = "patient_id=? AND removed=0", (patient,)
    if visit is not None:
        _visit(db, patient, visit)
        where += " AND visit_id=?"
        args += (visit,)

    def fetch(limit, offset):
        return [dict(r) for r in db.execute(
            "SELECT *, (SELECT visit_date FROM visits v WHERE v.visit_id=pharmacy_residual_items.visit_id) AS visit_date "
            f"FROM pharmacy_residual_items WHERE {where} ORDER BY item_key DESC LIMIT ? OFFSET ?",
            (*args, limit, offset))]

    result = page(fetch, params, size=50)
    if visit is not None:
        result["check"] = check(db, patient, visit)
    return result


def history(db, key, params):
    item(db, key)

    def fetch(limit, offset):
        return [json.loads(r[0]) for r in db.execute(
            "SELECT after_json FROM audit_events WHERE entity_id=? AND kind IN "
            "('pharmacy.residual.save','pharmacy.residual.take-back','pharmacy.residual.remove') "
            "ORDER BY event_id DESC LIMIT ? OFFSET ?", (key, limit, offset))]

    return page(fetch, params, size=50)
