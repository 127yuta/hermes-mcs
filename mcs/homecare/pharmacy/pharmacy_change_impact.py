"""処方訂正の影響を、同じ患者の明示された参照と各業務の判定から逆引きする。"""
from __future__ import annotations

import json

from homecare_records import page, page_offset, record_id
from homecare_store import Conflict
from mcs_util import loads_dict, payload_hash
import pharmacy_change_causes as causes
import pharmacy_dispensing as dispensing
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
import pharmacy_residuals as residuals
from pharmacy_staff import require_pharmacist

_EVENTS = ("create", "update", "void", "restore", "confirm-periods")
_BUCKET = {"review": 0, "unknown": 1, "history": 2}


def stale_orders(db, allowed):
    """G1 receives patient IDs already restricted to this launch, never project IDs."""
    return dispensing.stale_orders(db, allowed)


def prescription_for(db, params, ctx, *, positions=False):
    """Called in the scoped patient read transaction. A foreign ID is indistinguishable from a missing one."""
    if (ctx.actor_context or {}).get("auth_method") != "session":
        raise ValueError("auth_required")
    require_pharmacist(db, ctx.actor_context.get("staff_id"), ctx.registry)
    patient, key = record_id(params.get("patient")), record_id(params.get("prescription"))
    if not db.execute("SELECT 1 FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id=?",
                      (patient, key)).fetchone():
        raise ValueError("not_found")
    return prescriptions.courses_by_id(db, {key}, positions=positions)[key]


def _event(db, rx):
    # A saved version can be missing on older ledgers. Never fill a gap with a nearby prescription.
    kinds = ["pharmacy.prescription." + name for name in _EVENTS]
    rows = db.execute(
        "SELECT kind,at,before_json,after_json FROM audit_events WHERE entity_id=? AND kind IN "
        "(SELECT value FROM json_each(?)) AND CASE WHEN json_valid(after_json) THEN "
        "json_extract(after_json,'$.patient_id')=? AND json_extract(after_json,'$.version')=? END LIMIT 2",
        (rx["prescription_id"], json.dumps(kinds), rx["patient_id"], rx["version"])).fetchall()
    if len(rows) != 1:
        return {"kind": "unknown", "at": rx["updated_at"]}
    row = rows[0]
    before = loads_dict(row["before_json"]) or {}
    prior = before.get("version") if before.get("patient_id") == rx["patient_id"] and (
        before.get("prescription_id") == rx["prescription_id"]) else None
    kind = row["kind"].split(".")[-1]
    if kind == "update" and prior:
        try:
            if dispensing.content_digest(before) == dispensing.content_digest(rx):
                kind = "metadata"
        except KeyError:
            kind = "unknown"
    return {"kind": kind, "at": row["at"], "previous_version": prior}


def _header(rx):
    return {key: rx[key] for key in ("patient_id", "prescription_id", "version", "issued_on", "institution",
                                     "department", "voided_at")}


def _row(kind, key, version, at, saved, reasons, group, **values):
    return {"kind": kind, "id": key, "version": version, "at": at, "saved_version": saved,
            "reasons": reasons, "group": group, **values}


def _compare(rx, saved, changed, *, cancelled=False):
    if cancelled:
        return ["cancelled"], "history"
    if rx["voided_at"] is not None:
        return ["voided"], "review"
    if not saved:
        return ["unrecorded"], "unknown"
    if changed:
        return ["changed"], "review"
    return ["same"], "history"


def _orders(db, rx):
    latest = dict(db.execute(
        "SELECT e.order_id,e.action FROM pharmacy_dispensing_events e JOIN pharmacy_dispensing_orders o USING(order_id) "
        "WHERE o.patient_id=? AND o.prescription_id=? ORDER BY e.order_id,e.order_version",
        (rx["patient_id"], rx["prescription_id"])))
    for row in dispensing.for_prescription(db, rx):
        reasons, group = _compare(rx, row["content_digest"], row["changed"], cancelled=row["status"] == "cancelled")
        if latest.get(row["order_id"]) == "remand":
            reasons.append("remand")
            group = "review"
        yield _row("order", row["order_id"], row["version"], row["updated_at"], row["content_version"],
                   reasons, group, status=row["status"], step=row["step"], ready=row["ready"], stale=row["stale"])


def _uses(db, rx, digest):
    for row in db.execute(
            "SELECT u.*,i.removed FROM pharmacy_residual_uses u LEFT JOIN pharmacy_residual_items i "
            "ON i.item_key=u.item_key AND i.patient_id=u.patient_id WHERE u.patient_id=? AND u.prescription_id=?",
            (rx["patient_id"], rx["prescription_id"])):
        saved = row["prescription_digest"]
        reasons, group = _compare(rx, saved, saved != digest, cancelled=row["cancelled_at"] is not None)
        if row["removed"] is None:
            reasons, group = ["missing"], "unknown"
        yield _row("residual", row["use_id"], row["version"], row["updated_at"], row["prescription_version"],
                   reasons, group, item_key=row["item_key"], position=row["line_no"])


def _inquiries(db, rx, digest):
    key = rx["prescription_id"]
    for row in db.execute(
            "SELECT * FROM pharmacy_inquiries WHERE patient_id=? AND (prescription_id=? OR reflected_prescription_id=?)",
            (rx["patient_id"], key, key)):
        roles = ["original"] if row["prescription_id"] == key else []
        scope, saved = "", None
        if row["reflected_prescription_id"] == key:
            roles.append("reflected")
            scope, saved = row["reflected_scope"], row["reflected_version"]
            reasons, group = _compare(rx, row["prescription_digest"], row["prescription_digest"] != digest)
        else:
            reasons, group = _compare(rx, None, False, cancelled=row["status"] == "withdrawn")
        yield _row("inquiry", row["inquiry_id"], row["version"], row["updated_at"], saved, reasons, group,
                   roles=roles, status=row["status"], reflected_scope=scope)


def _links(db, rx):
    patient, key = rx["patient_id"], rx["prescription_id"]
    for row in db.execute(
            "SELECT prescription_id,version,updated_at,voided_at FROM pharmacy_prescriptions "
            "WHERE patient_id=? AND (prescription_id=? OR superseded_by=?)", (patient, rx["superseded_by"], key)):
        relation = "successor" if row["prescription_id"] == rx["superseded_by"] else "predecessor"
        yield _row("prescription", row["prescription_id"], row["version"], row["updated_at"], None,
                   [relation], "history", voided=row["voided_at"] is not None)
    for cause in causes.live(db, patient):
        if cause["prescription_id"] != key:
            continue
        saved = cause.get("prescription_version")
        reasons, group = _compare(rx, saved, saved != rx["version"])
        yield _row("cause", cause["cause_id"], cause["version"], cause["created_at"], saved, reasons, group,
                   inquiry_id=cause["inquiry_id"], visit_id=cause["visit_id"])


def _saved_prescription(db, rx, version):
    if version == rx["version"]:
        return rx
    if not version or rx["void_kind"] == "wrong_patient":
        return None
    kinds = ["pharmacy.prescription." + name for name in _EVENTS]
    rows = db.execute(
        "SELECT after_json FROM audit_events WHERE entity_id=? AND kind IN (SELECT value FROM json_each(?)) "
        "AND CASE WHEN json_valid(after_json) THEN json_extract(after_json,'$.patient_id')=? AND "
        "json_extract(after_json,'$.version')=? AND json_extract(after_json,'$.prescription_id')=? END LIMIT 2",
        (rx["prescription_id"], json.dumps(kinds), rx["patient_id"], version, rx["prescription_id"])).fetchall()
    if len(rows) == 1:
        record = loads_dict(rows[0][0])
        if isinstance(record.get("lines"), list) and record["lines"]:
            return record
    return None


def _detail(db, rx, row, ctx):
    """Only a current row may open its own source and the specific prescription version it used."""
    patient, key, kind = rx["patient_id"], row["id"], row["kind"]
    detail = {"saved": _saved_prescription(db, rx, row["saved_version"]), "current": rx}
    if kind == "order":
        order = dispensing.detail(db, {"id": key}, ctx)["record"]
        detail["order"] = order
        # An audit gap or digest mismatch must not silently substitute another edition.
        if detail["saved"] and dispensing.content_digest(detail["saved"]) != order["content_digest"]:
            detail["saved"] = None
    elif kind == "residual":
        entries = residuals.listing(db, patient, None, {"id": row["item_key"]})["items"]
        detail["residual"] = entries[0] if entries else None
    elif kind == "inquiry" or row.get("inquiry_id"):
        entries = inquiries.listing(db, patient, {"id": row.get("inquiry_id", key)})["items"]
        detail["inquiry"] = entries[0] if entries else None
    elif kind == "prescription":
        detail["linked"] = prescriptions.prescription(db, key, for_review=True)
    elif row.get("visit_id"):
        visit = db.execute("SELECT visit_date,status,kind,purpose_note FROM visits WHERE patient_id=? AND visit_id=?",
                           (patient, row["visit_id"])).fetchone()
        detail["visit"] = dict(visit) if visit else None
    return detail


def read(db, params, ctx):
    """Read one snapshot. Recheck the requested prescription and the entire ordering on page changes."""
    rx = prescription_for(db, params, ctx)
    if record_id(params.get("version")) != rx["version"]:
        raise Conflict("version_conflict")
    digest = dispensing.content_digest(rx)
    rows = [*_orders(db, rx), *_uses(db, rx, digest), *_inquiries(db, rx, digest), *_links(db, rx)]
    rows.sort(key=lambda row: (_BUCKET[row["group"]], -row["at"], row["kind"], row["id"]))
    revision = payload_hash([rx["patient_id"], rx["prescription_id"], rx["version"], rows])
    if ("revision" in params or "detail" in params or page_offset(params)) and params.get("revision") != revision:
        raise Conflict("version_conflict")
    if "detail" in params:
        ident = record_id(params.get("id"))
        row = next((r for r in rows if r["kind"] == params["detail"] and r["id"] == ident), None)
        if not row:
            raise ValueError("not_found")
        return {**_header(rx), "item": row, "detail": _detail(db, rx, row, ctx)}
    return {**_header(rx), "origin": _event(db, rx), "revision": revision,
            **page(lambda limit, offset: rows[offset:offset + limit], params, size=50)}
