"""処方箋の到着を経路ごとに記録し、登録済みの処方に結ぶ。"""
import time

import homecare_links
import homecare_profiles
from homecare_records import (InvalidFields, calendar_date, clock_time, get, page, record_id,
                              require_actor, require_same_version, text_field, unknown_fields)
from homecare_store import Conflict, audit
from mcs_values import payload_hash
import pharmacy_episodes as episodes
import pharmacy_prescriptions as prescriptions

CHANNELS = ("fax", "original", "visit_physician", "visit_family", "office", "other")
INSTRUCTIONS = ("", "none", "inquiry", "inform", "reduce_inform")
FIELDS = ("residual_instruction", "patient_id", "channel", "received_at", "visit_id", "received_by", "institution",
          "prescriber", "issued_on", "file_id", "note")


def local_minute(value):
    return (isinstance(value, str) and len(value) == 16 and value[10] == "T"
            and calendar_date(value[:10]) and clock_time(value[11:]))


def patient_reference(db, patient, table, key, value):
    """Table and key are constants at the call site."""
    if value is None:
        return None
    ident = record_id(value)
    if not db.execute(f"SELECT 1 FROM {table} WHERE {key}=? AND patient_id=?", (ident, patient)).fetchone():
        raise InvalidFields([key])
    return ident


def active_visit(db, patient, value):
    ident = patient_reference(db, patient, "visits", "visit_id", value)
    if ident is not None and db.execute("SELECT 1 FROM visits WHERE visit_id=? AND status='cancelled'", (ident,)).fetchone():
        raise ValueError("visit_cancelled")
    return ident


def active_prescription(db, patient, ident, *, include_empty_instructions=False):
    rx = prescriptions.prescription(db, record_id(ident), include_empty_instructions=include_empty_instructions)
    if rx["patient_id"] != patient:
        raise InvalidFields(["prescription_id"])
    if rx["voided_at"] is not None:
        raise Conflict("prescription_voided")
    return rx


def _get(db, ident):
    row = db.execute("SELECT * FROM pharmacy_rx_receipts WHERE receipt_id=?", (ident,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def record_tx(db, values, *, actor):
    if not db.in_transaction:
        raise RuntimeError("receipt outside transaction")
    require_actor(db, actor)
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = unknown_fields(values, FIELDS)
    patient = record_id(values.get("patient_id"))
    get(db, "patient", patient)
    visit = active_visit(db, patient, values.get("visit_id"))
    file_id = patient_reference(db, patient, "patient_files", "file_id", values.get("file_id"))
    if file_id and not db.execute("SELECT 1 FROM patient_files WHERE file_id=? AND withdrawn_at IS NULL", (file_id,)).fetchone():
        raise InvalidFields(["file_id"])
    receiver = record_id(values.get("received_by", actor))
    get(db, "staff", receiver)
    instruction = values.get("residual_instruction", "")
    if instruction not in INSTRUCTIONS:
        bad.append("residual_instruction")
    channel = values.get("channel")
    if channel not in CHANNELS:
        bad.append("channel")
    if (channel in ("visit_physician", "visit_family")) != (visit is not None):
        bad.append("visit_id")
    if not local_minute(values.get("received_at")):
        bad.append("received_at")
    issued = values.get("issued_on")
    if issued is not None and not calendar_date(issued):
        bad.append("issued_on")
    institution = text_field(values, bad, "institution", 100)
    prescriber = text_field(values, bad, "prescriber", 60)
    note = text_field(values, bad, "note", 200)
    if bad:
        raise InvalidFields(bad)
    now = time.time()
    ident = db.execute(
        "INSERT INTO pharmacy_rx_receipts(patient_id,channel,received_at,visit_id,received_by,institution,"
        "prescriber,issued_on,file_id,note,residual_instruction,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (patient, channel, values["received_at"], visit, receiver, institution, prescriber, issued,
         file_id, note, instruction, actor, now, now)).lastrowid
    episodes.settle_entry_work(db, visit, actor=actor)
    after = _get(db, ident)
    audit(db, actor, "pharmacy.receipt.record", ident, None, after)
    return after


def link_tx(db, receipt_id, prescription_id, *, expected_version, actor):
    return change_tx(db, "receipt.link", {"id": receipt_id, "prescription": prescription_id,
                                         "expected_version": expected_version}, actor=actor)


def _set_reception(db, rx, received, actor, now):
    if rx["received_at"] == received:
        return
    ident = rx["prescription_id"]
    db.execute("UPDATE pharmacy_prescriptions SET received_at=?,version=version+1,updated_at=? "
               "WHERE prescription_id=?", (received, now, ident))
    prescriptions.audit_retained_course(db, actor, "pharmacy.prescription.update", rx, for_review=True)


def change_tx(db, op, body, *, actor):
    if not db.in_transaction:
        raise RuntimeError("receipt outside transaction")
    require_actor(db, actor)
    ident = record_id(body.get("id"))
    before = _get(db, ident)
    require_same_version(before, body.get("expected_version"))
    if before["cancelled_at"] is not None:
        raise Conflict("already_cancelled")
    now = time.time()
    rx_id = before["prescription_id"]
    cancelled = cancelled_by = None
    source = before["reception_source"]
    instruction = before["residual_instruction"]
    extra = {}
    if op == "receipt.link":
        if rx_id is not None:
            raise Conflict("bad_transition")
        rx_id = record_id(body.get("prescription"))
        rx = active_prescription(db, before["patient_id"], rx_id)
        if rx["received_at"] is None and not db.execute(
                "SELECT 1 FROM pharmacy_rx_receipts WHERE prescription_id=? AND cancelled_at IS NULL", (rx_id,)).fetchone():
            _set_reception(db, rx, before["received_at"], actor, now)
            source = 1
    else:
        bad = []
        extra["reason"] = text_field(body, bad, "reason", 200, required=True)
        if bad:
            raise InvalidFields(bad)
        if op == "receipt.instruction":
            instruction = body.get("residual_instruction")
            if instruction not in INSTRUCTIONS or instruction == before["residual_instruction"]:
                raise InvalidFields(["residual_instruction"])
        elif op == "receipt.cancel":
            cancelled, cancelled_by = now, actor
        elif op == "receipt.unlink" and rx_id is not None:
            rx_id = None
        else:
            raise Conflict("bad_transition")
    replace_source = source and op in ("receipt.unlink", "receipt.cancel")
    db.execute("UPDATE pharmacy_rx_receipts SET prescription_id=?,cancelled_at=?,cancelled_by=?,"
               "residual_instruction=?,reception_source=?,version=version+1,updated_at=? WHERE receipt_id=?",
               (rx_id, cancelled, cancelled_by, instruction, 0 if replace_source else source, now, ident))
    if replace_source:
        old = prescriptions.prescription(db, before["prescription_id"], for_review=True)
        if old["voided_at"] is None and old["received_at"] == before["received_at"]:
            earliest = db.execute("SELECT receipt_id,received_at FROM pharmacy_rx_receipts WHERE prescription_id=? "
                                  "AND cancelled_at IS NULL ORDER BY received_at,receipt_id LIMIT 1",
                                  (old["prescription_id"],)).fetchone()
            if earliest:
                # Transfer provenance even when two receipts have the same timestamp.
                db.execute("UPDATE pharmacy_rx_receipts SET reception_source=1 WHERE receipt_id=?", (earliest[0],))
                extra["next_source_id"] = earliest[0]
            _set_reception(db, old, earliest[1] if earliest else None, actor, now)
    if op != "receipt.instruction":
        episodes.settle_entry_work(db, before["visit_id"], actor=actor)
    after = _get(db, ident)
    audit(db, actor, "pharmacy." + op, ident, before, {**after, **extra})
    return after


def entry_candidate(db, patient, receipt, version):
    """Only the selected unlinked receipt at its reviewed version, without files, notes or instructions."""
    rows = db.execute(
        "SELECT receipt_id,patient_id,version,institution,prescriber,received_at,issued_on,channel "
        "FROM pharmacy_rx_receipts WHERE receipt_id=? AND patient_id=? AND version=? "
        "AND prescription_id IS NULL AND cancelled_at IS NULL", (receipt, patient, version))
    return {"items": [dict(row) for row in rows]}


def listing(db, params, *, allowed, pending, prescription=None):
    clause, args = homecare_links.scope_clause(db, allowed, "r.patient_id")
    if pending:
        where = "(x.prescription_id IS NULL OR x.voided_at IS NOT NULL) AND r.cancelled_at IS NULL"
        order = "r.received_at,r.receipt_id"
    else:
        where = "r.patient_id=?"
        args = (record_id(params.get("patient")), *args)
        filters = [("prescription_id", prescription), ("visit_id", record_id(params["visit"]) if "visit" in params else None)]
        for column, value in filters:
            if value is not None:
                where = f"r.{column}=? AND " + where
                args = (value, *args)
        order = "r.received_at DESC,r.receipt_id DESC"

    selection = (
        "FROM pharmacy_rx_receipts r JOIN patients p USING(patient_id) JOIN staff s ON s.staff_id=r.received_by "
        "LEFT JOIN pharmacy_prescriptions x ON x.prescription_id=r.prescription_id AND x.patient_id=r.patient_id "
        "LEFT JOIN visits v ON v.visit_id=r.visit_id "
        f"WHERE {where} {clause} ORDER BY {order}")

    def fetch(limit, offset):
        rows = db.execute(
            "SELECT r.receipt_id,r.patient_id,r.channel,r.received_at,r.visit_id,r.received_by,r.institution,"
            "r.residual_instruction,r.prescriber,r.issued_on,r.file_id,r.note,r.prescription_id,r.cancelled_at,r.cancelled_by,r.version,"
            "p.name,s.name AS receiver,x.voided_at,x.issued_on AS prescription_date,v.visit_date "
            f"{selection} LIMIT ? OFFSET ?", (*args, limit, offset))
        return [dict(row) for row in rows]

    result = page(fetch, params, size=50)
    # A void can return an old receipt to the queue without changing its own version.
    # Use the same ordered, visible set and read snapshot as the page, not the whole office ledger.
    versions = db.execute(f"SELECT r.receipt_id,r.version,x.voided_at,x.issued_on {selection}", args)
    result["history_revision"] = payload_hash([tuple(row) for row in versions])
    if not pending:
        status = homecare_profiles.for_patient(db, record_id(params.get("patient"))).get("rx_status")
        result["profile_status"] = homecare_profiles.FIELDS["rx_status"]["options"].get(status)
    return result
