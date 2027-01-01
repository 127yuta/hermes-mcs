"""処方提案・疑義照会の下書き、伝達、回答、薬剤師による結果の確定。"""
import json
import time

import homecare_states
import pharmacy_dispensing as dispensing
import pharmacy_prescriptions as prescriptions
from homecare_records import (InvalidFields, calendar_date, get, page, page_offset, record_id, require_actor,
                              require_same_version, text_field, unknown_fields)
from homecare_store import Conflict, audit
from mcs_values import payload_hash
from pharmacy_receipts import active_prescription, active_visit, local_minute, patient_reference
from pharmacy_staff import require_pharmacist

TRANSITIONS = {
    "draft": frozenset({"sent", "withdrawn"}),
    "sent": frozenset({"reflected", "partial", "rejected", "withdrawn"}),
    "reflected": frozenset(), "partial": frozenset(), "rejected": frozenset(), "withdrawn": frozenset(),
}
TIMELINE_LIMIT = 200
WRITE_FIELDS = {
    "inquiry.save": ("values",),
    "inquiry.send": ("sent_at", "prescription_version"),
    "inquiry.answer": ("answered_at", "answer", "answer_source", "reason"),
    "inquiry.withdraw": ("reason",),
    "inquiry.resolve": ("status", "reflected_prescription_id", "prescription_version", "reflected_scope"),
}
DRAFT_FIELDS = ("residual_item_key", "patient_id", "visit_id", "prescription_id", "kind", "category", "target_drug",
                "content", "rationale", "channel", "to_whom")


def _get(db, ident):
    row = db.execute("SELECT * FROM pharmacy_inquiries WHERE inquiry_id=?", (ident,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _draft(db, values, before):
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = unknown_fields(values, DRAFT_FIELDS)
    patient = record_id(values.get("patient_id"))
    if before and patient != before["patient_id"]:
        raise InvalidFields(["patient_id"])
    get(db, "patient", patient)
    visit = patient_reference(db, patient, "visits", "visit_id", values.get("visit_id"))
    if visit is not None and (before is None or visit != before["visit_id"]):
        active_visit(db, patient, visit)
    rx = values.get("prescription_id")
    if rx is not None:
        rx = active_prescription(db, patient, rx)["prescription_id"]
    key = values.get("residual_item_key", before and before["residual_item_key"])
    if key is not None:
        key = patient_reference(db, patient, "pharmacy_residual_items", "item_key", key)
        if not db.execute("SELECT 1 FROM pharmacy_residual_items WHERE item_key=? AND (removed=0 OR item_key=?) "
                          "AND (? IS NULL OR visit_id IS NULL OR visit_id=?)", (key, before and before["residual_item_key"], visit, visit)).fetchone():
            raise InvalidFields(["residual_item_key"])
    fields = {"residual_item_key": key, "patient_id": patient, "visit_id": visit, "prescription_id": rx}
    for key, choices in (("kind", ("proposal", "inquiry")),
                         ("category", ("residual", "duplicate", "interaction", "form", "support", "other")),
                         ("channel", ("", "phone", "fax", "visit", "ict"))):
        fields[key] = values.get(key, "")
        if fields[key] not in choices:
            bad.append(key)
    for key, limit in (("target_drug", 100), ("content", 1000), ("rationale", 1000), ("to_whom", 100)):
        fields[key] = text_field(values, bad, key, limit, required=key == "content")
    if bad:
        raise InvalidFields(bad)
    return fields


def _answer(body, before):
    if before["status"] != "sent":
        raise Conflict("bad_transition")
    bad = []
    answered = body.get("answered_at")
    if not local_minute(answered) or answered < before["sent_at"]:
        bad.append("answered_at")
    result = {"answered_at": answered, "answer": text_field(body, bad, "answer", 1000, required=True),
              "answer_source": text_field(body, bad, "answer_source", 200, required=True)}
    if before["answered_at"]:
        result["reason"] = text_field(body, bad, "reason", 200, required=True)
    if bad:
        raise InvalidFields(bad)
    return result


def _transition(db, op, body, before, actor, registry):
    status = body.get("status") if op == "inquiry.resolve" else {
        "inquiry.send": "sent", "inquiry.withdraw": "withdrawn"}[op]
    if op == "inquiry.resolve" and status not in ("reflected", "partial", "rejected"):
        raise Conflict("bad_transition")
    if not homecare_states.allows(TRANSITIONS, before["status"], status):
        raise Conflict("bad_transition")
    bad = []
    result = {"status": status}
    if status != "withdrawn" or before["status"] == "sent":
        require_pharmacist(db, actor, registry)
    if status == "withdrawn":
        result["reason"] = text_field(body, bad, "reason", 200, required=True)
    elif status == "sent":
        bad.extend(k for k in ("rationale", "to_whom", "channel") if not before[k])
        if before["prescription_id"]:
            target = active_prescription(db, before["patient_id"], before["prescription_id"])
            if "prescription_version" in body:
                require_same_version(target, body["prescription_version"])
            result["sent_prescription_version"] = target["version"]
        elif "prescription_version" in body:
            bad.append("prescription_version")
        if not local_minute(body.get("sent_at")):
            bad.append("sent_at")
        result.update(sent_at=body.get("sent_at"), sent_by=actor)
    else:
        if not before["answered_at"]:
            bad.append("answered_at")
        rx = body.get("reflected_prescription_id")
        if status in ("reflected", "partial"):
            if rx is None:
                bad.append("reflected_prescription_id")
            else:
                target = active_prescription(db, before["patient_id"], rx)
                # Older clients supplied only the prescription ID. Compare the displayed version when present.
                if "prescription_version" in body:
                    require_same_version(target, body["prescription_version"])
                result.update(reflected_prescription_id=target["prescription_id"], reflected_version=target["version"],
                              prescription_digest=dispensing.content_digest(target))
            result["reflected_scope"] = text_field(body, bad, "reflected_scope", 500, required=status == "partial")
        elif rx is not None or body.get("reflected_scope") or "prescription_version" in body:
            bad.append("reflected_prescription_id")
    if bad:
        raise InvalidFields(bad)
    return result


def write_tx(db, op, body, *, actor, registry):
    if not db.in_transaction:
        raise RuntimeError("inquiry outside transaction")
    require_actor(db, actor)
    creating = op == "inquiry.save" and "id" not in body
    keys = () if creating else ("id", "expected_version")
    if unknown_fields(body, ("actor", *keys, *WRITE_FIELDS[op])):
        raise InvalidFields(["values"])
    before = None if creating else _get(db, record_id(body.get("id")))
    if before:
        require_same_version(before, body.get("expected_version"))
    if op == "inquiry.save":
        if before and before["status"] != "draft":
            raise Conflict("bad_transition")
        fields = _draft(db, body.get("values"), before)
    elif op == "inquiry.answer":
        fields = _answer(body, before)
    else:
        fields = _transition(db, op, body, before, actor, registry)
    fields["updated_at"] = time.time()
    if creating:
        fields.update(created_by=actor, created_at=fields["updated_at"])
        ident = db.execute(f"INSERT INTO pharmacy_inquiries({','.join(fields)}) VALUES({','.join('?' for _ in fields)})",
                           tuple(fields.values())).lastrowid
    else:
        ident = before["inquiry_id"]
        assignments = ",".join(f"{key}=?" for key in fields)
        db.execute(f"UPDATE pharmacy_inquiries SET {assignments},version=version+1 WHERE inquiry_id=?",
                   (*fields.values(), ident))
    after = _get(db, ident)
    audit(db, actor, f"pharmacy.inquiry.{op.removeprefix('inquiry.')}", ident, before, after)
    return after


def attach_counts(db, patient, rows):
    if not rows:
        return
    ids = tuple(row["prescription_id"] for row in rows)
    marks = ",".join("?" for _ in ids)
    counts = dict(db.execute(
        "SELECT rx,count(*) FROM ("
        f"SELECT prescription_id AS rx,inquiry_id FROM pharmacy_inquiries WHERE patient_id=? AND prescription_id IN ({marks}) "
        f"UNION SELECT reflected_prescription_id,inquiry_id FROM pharmacy_inquiries WHERE patient_id=? "
        f"AND reflected_prescription_id IN ({marks})) GROUP BY rx", (patient, *ids, patient, *ids)))
    for row in rows:
        row["inquiry_count"] = counts.get(row["prescription_id"], 0)


# Only the proposal list needs a decision lookup. Both views can open the original prescription.
_DECISION_COLUMNS = (
    "CASE WHEN i.sent_at IS NULL THEN t.version ELSE i.sent_prescription_version END AS target_version, "
    "CASE WHEN i.status='rejected' OR i.reflected_version IS NOT NULL THEN ("
    "SELECT CASE WHEN count(*)=1 THEN max(a.at) END FROM audit_events a "
    "WHERE a.kind='pharmacy.inquiry.resolve' AND a.entity_id=i.inquiry_id AND CASE WHEN json_valid(a.after_json) THEN "
    "json_extract(a.after_json,'$.patient_id')=i.patient_id AND json_extract(a.after_json,'$.version')=i.version "
    "AND json_extract(a.after_json,'$.status')=i.status "
    "AND json_extract(a.after_json,'$.reflected_prescription_id') IS i.reflected_prescription_id "
    "AND json_extract(a.after_json,'$.reflected_version') IS i.reflected_version END) END AS resolved_at, ")


_INQUIRY_SOURCE = (
    "FROM pharmacy_inquiries i "
    "LEFT JOIN pharmacy_prescriptions t ON t.prescription_id=i.prescription_id AND t.patient_id=i.patient_id "
    "LEFT JOIN pharmacy_prescriptions r ON r.prescription_id=i.reflected_prescription_id AND r.patient_id=i.patient_id ")


# 撤回しても同じ照会は再利用しない。処方別の候補と保存時の検査で全履歴を照合する。
_REVIEWED = (", EXISTS (SELECT 1 FROM pharmacy_zero_dispense_reviews z "
             "WHERE z.inquiry_id=i.inquiry_id) AS zero_dispense_reviewed ")


def _entries(db, where, args, order, limit, offset=0, *, decision=False, count_unanswered=False, reviewed=False):
    """Inquiries as the list shows them: with the sender, the visit day, both prescriptions' state and whether the
    dispensing content changed since the answer was reflected."""
    # Count across all pages of this list. An answered proposal still awaits a separate decision.
    count = ("count(*) FILTER (WHERE i.status='sent' AND i.answered_at IS NULL AND t.voided_at IS NULL) "
             "OVER () AS unanswered_count, " if count_unanswered else "")
    rows = [dict(row) for row in db.execute(
        f"SELECT {count}{_DECISION_COLUMNS if decision else ''}i.*, s.name AS sender, v.visit_date, "
        "t.version AS target_current_version,t.voided_at AS target_voided_at,"
        "t.void_kind IS 'wrong_patient' AS target_wrong_patient,r.void_kind IS 'wrong_patient' AS reflected_wrong_patient,"
        "r.voided_at AS reflected_voided_at,r.version AS current_version "
        f"{_REVIEWED if reviewed else ''}{_INQUIRY_SOURCE}"
        "LEFT JOIN staff s ON s.staff_id=i.sent_by LEFT JOIN visits v ON v.visit_id=i.visit_id "
        f"WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset))]
    dispensing.attach_content_changes(db, rows, "reflected_prescription_id", "reflected_version")
    return rows


def for_review(db, patient, ids):
    """選択した照会とその処方版だけを、一覧のページや伝達日に依存せず一括で照合する。"""
    if not ids:
        return {}
    rows = _entries(db, "i.patient_id=? AND i.inquiry_id IN (SELECT value FROM json_each(?))",
                    (patient, json.dumps(sorted(ids))), "i.inquiry_id", len(ids), reviewed=True)
    return {row["inquiry_id"]: row for row in rows}


def _sent_prescription(db, item):
    """Only the unique audited prescription edition bound to this patient's communication."""
    # A valid historical edition can still belong to the wrong person. Do not read its audit payload.
    if item["target_wrong_patient"]:
        return None
    version = item["sent_prescription_version"]
    if not item["sent_at"] or not version or not item["target_current_version"] or version > item["target_current_version"]:
        return None
    rows = db.execute("""
        SELECT after_json FROM audit_events WHERE entity_id=? AND kind IN (
            'pharmacy.prescription.create','pharmacy.prescription.update','pharmacy.prescription.restore',
            'pharmacy.prescription.confirm-periods')
        AND CASE WHEN json_valid(after_json) THEN
            json_extract(after_json,'$.patient_id')=? AND json_extract(after_json,'$.prescription_id')=entity_id
            AND json_extract(after_json,'$.version')=? AND json_type(after_json,'$.lines')='array'
        END LIMIT 2""", (item["prescription_id"], item["patient_id"], version)).fetchall()
    if len(rows) != 1:
        return None
    rx = json.loads(rows[0][0])
    if rx.get("voided_at") or not rx.get("issued_on") or not all(isinstance(line, dict) for line in rx["lines"]):
        return None
    record = prescriptions.public_record(rx)
    return record if rx.get("unreadable_targets") else prescriptions.with_verified_clear(db, record)


def listing(db, patient, params, prescription=None):
    where, args = "i.patient_id=?", (patient,)
    for param, column in (("visit", "visit_id"), ("id", "inquiry_id")):
        if param in params:
            where += f" AND i.{column}=?"
            args += (record_id(params[param]),)
    if prescription is not None:
        where += " AND (i.prescription_id=? OR i.reflected_prescription_id=?)"
        args += (prescription, prescription)

    def fetch(limit, offset):
        return _entries(db, where, args, "i.inquiry_id DESC", limit, offset, decision=True, reviewed=prescription is not None,
                        count_unanswered=not offset and "id" not in params)

    result = page(fetch, params, size=50)
    # Read only this list's versions in the page snapshot. Voiding or correcting either
    # prescription changes what the inquiry shows without editing the inquiry itself.
    if result["more"] or page_offset(params):
        versions = db.execute(
            f"SELECT i.inquiry_id,i.version,t.version,r.version {_REVIEWED if prescription is not None else ''}{_INQUIRY_SOURCE}"
            f"WHERE {where} ORDER BY i.inquiry_id DESC", args)
        result["history_revision"] = payload_hash([tuple(row) for row in versions])
    else:
        result["history_revision"] = payload_hash([
            (item["inquiry_id"], item["version"], item["target_current_version"], item["current_version"])
            + ((item["zero_dispense_reviewed"],) if prescription is not None else ())
            for item in result["items"]])
    if params.get("part") == "sent-prescription":
        if "id" not in params:
            raise InvalidFields(["id"])
        for item in result["items"]:
            item["sent_prescription"] = _sent_prescription(db, item)
    for item in result["items"]:
        if prescription is not None:
            item["zero_dispense_reviewed"] = bool(item["zero_dispense_reviewed"])
        if "unanswered_count" in item:
            result["unanswered_count"] = item.pop("unanswered_count")
    dispensing.attach_removals(db, patient, result["items"], "inquiry_id")
    return result


def communicated(db, patient, start, end, ids=()):
    """The list entries of one patient's inquiries communicated between two local days (both inclusive), oldest
    first, plus the ``ids`` asked for whenever they were sent; ``(entries, through)`` with at most TIMELINE_LIMIT
    dated ones. ``through`` is None when every one was read, else the sent day of the last one read: later days
    are not read and that day may be partly read. A draft was never communicated and makes no mark; a withdrawn
    one keeps its sent day."""
    ids = sorted(set(ids))
    dated = _entries(db, "i.patient_id=? AND i.sent_at BETWEEN ? AND ?", (patient, start + "T00:00", end + "T23:59"),
                     "i.sent_at,i.inquiry_id", TIMELINE_LIMIT + 1)
    through = dated[TIMELINE_LIMIT - 1]["sent_at"][:10] if len(dated) > TIMELINE_LIMIT else None
    found = {row["inquiry_id"]: row for row in dated[:TIMELINE_LIMIT]}
    # Always one more query, so how many reads a timeline takes never depends on what was joined.
    for row in _entries(db, "i.patient_id=? AND i.inquiry_id IN (SELECT value FROM json_each(?))",
                        (patient, json.dumps(ids)), "i.inquiry_id", len(ids)):
        found[row["inquiry_id"]] = row
    return sorted(found.values(), key=lambda row: (row["sent_at"] or "", row["inquiry_id"])), through


def timeline(db, patient, start, end):
    """Only dated, communicated records make marks. Both local calendar boundaries are inclusive."""
    if not calendar_date(start) or not calendar_date(end) or end < start:
        raise InvalidFields(["from", "to"])
    rows = db.execute(
        "SELECT substr(sent_at,1,10) AS date,kind,status FROM pharmacy_inquiries "
        "WHERE patient_id=? AND sent_at BETWEEN ? AND ? ORDER BY sent_at DESC,inquiry_id DESC LIMIT ?",
        (record_id(patient), start + "T00:00", end + "T23:59", TIMELINE_LIMIT + 1)).fetchall()
    return {"items": [dict(row) for row in rows[:TIMELINE_LIMIT]], "more": len(rows) > TIMELINE_LIMIT}
