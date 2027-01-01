"""訪問時の残薬確認と薬ごとの数量・持ち帰りを記録する。"""
from decimal import Decimal
import json
import math
import time

from homecare_records import (InvalidFields, get, page, record_id, require_actor, require_same_version,
                              text_field, unknown_fields)
from homecare_store import Conflict, audit
from mcs_values import payload_hash
import pharmacy_dispensing as dispensing
import pharmacy_prescriptions as prescriptions
from pharmacy_receipts import active_prescription, active_visit, local_minute, patient_reference
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_counts as counts
import pharmacy_residual_regimen as regimen
import pharmacy_residual_reservations as reservations
from pharmacy_staff import require_pharmacist

TEXT = {"drug_name": 180, "drug_code": 80, "code_system": 40, "unit": 18,
        "stock_ref": 80, "storage": 200, "appearance": 200, "note": 300}
FIELDS = (*TEXT, "quantity", "quantity_confirmed", "counted_at", "action", "reason", "reuse")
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


def _declarations(db, patient, visit):
    return db.execute(
        "SELECT c.state,coalesce(c.version,0) AS version,r.leftover_none, "
        "v.version AS visit_version,v.status='cancelled' AS visit_cancelled FROM visits v "
        "LEFT JOIN pharmacy_residual_checks c ON c.visit_id=v.visit_id AND c.patient_id=v.patient_id "
        "LEFT JOIN pharmacy_visit_records r ON r.visit_id=v.visit_id AND r.patient_id=v.patient_id "
        "WHERE v.visit_id=? AND v.patient_id=?", (visit, patient)).fetchone()


def _present(db, patient, visit):
    return db.execute("SELECT 1 FROM pharmacy_residual_items WHERE visit_id=? AND patient_id=? AND removed=0 "
                      "AND (quantity IS NULL OR quantity>0) LIMIT 1", (visit, patient)).fetchone() is not None


def require_empty(db, patient, visit):
    """Do not sign or save 'none' alongside a positive or uncounted physical item."""
    if _present(db, patient, visit):
        raise Conflict("residual_conflict")


def check(db, patient, visit):
    row = _declarations(db, patient, visit)
    none = bool(row and row["leftover_none"])
    present = _present(db, patient, visit)
    state = row["state"] if row and row["state"] else "none" if none else "unchecked"
    return {"visit_id": visit, "patient_id": patient, "version": row["version"] if row else 0,
            "visit_version": row["visit_version"] if row else None,
            "visit_cancelled": bool(row and row["visit_cancelled"]),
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
    confirmed = values.get("quantity_confirmed", False)
    if type(confirmed) is not bool or confirmed and ("quantity" not in values or amount is None):
        bad.append("quantity_confirmed")
    if before and amount is not None and amount == before["quantity"] and any(
            data[k] != before[k] for k in ("unit", "drug_name", "code_system", "drug_code", "stock_ref")):
        if not confirmed:
            bad.extend(["quantity", "quantity_confirmed"])
    data["counted_at"] = merged.get("counted_at")
    if not before or before["counted_at"] != data["counted_at"]:
        counts.validate_time(db, visit, data["counted_at"])
    for key, choices in (("reason", REASONS), ("action", ACTIONS)):
        data[key] = merged.get(key, choices[0])
        if data[key] not in choices:
            bad.append(key)
    reuse = merged.get("reuse", False)
    if type(reuse) not in (int, bool) or reuse not in (0, 1):
        bad.append("reuse")
    if bad:
        raise InvalidFields(bad)
    if visit and amount != 0:
        declaration = _declarations(db, patient, visit)
        if declaration and (declaration["state"] == "none" or declaration["leftover_none"]):
            raise Conflict("residual_conflict")
    data.update(patient_id=patient, visit_id=visit, quantity=amount, reuse=int(reuse))
    counts.check_duplicate(db, data, before["item_key"] if before else 0)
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
    allowed = ("actor", "values", "item_key", "expected_version", "reason")
    if op in ("residual.save", "residual.take-back") and "item_key" in body:
        allowed += ("count_revision",)
    if op == "residual.save":
        allowed += ("expected_visit_version",)
    if not isinstance(values, dict) or unknown_fields(body, allowed):
        raise InvalidFields(["values"])
    if op == "residual.check":
        if unknown_fields(values, ("patient_id", "visit_id", "state")) or "item_key" in body:
            raise InvalidFields(["values"])
        patient = record_id(values.get("patient_id"))
        visit = _visit(db, patient, values.get("visit_id"))
        if visit is not None and not db.execute(
                "SELECT 1 FROM pharmacy_residual_checks WHERE visit_id=? AND patient_id=?", (visit, patient)).fetchone():
            active_visit(db, patient, visit)
        return _check_tx(db, patient, visit, values.get("state"),
                         body.get("expected_version"), actor)
    before = None if op == "residual.save" and "item_key" not in body else item(db, body.get("item_key"))
    if before:
        require_same_version(before, body.get("expected_version"))
        if before["removed"] or before["taken_at"] and op != "residual.remove":
            raise Conflict("bad_transition")
        if db.execute("SELECT 1 FROM pharmacy_residual_uses WHERE item_key=? AND cancelled_at IS NULL",
                      (before["item_key"],)).fetchone():
            raise Conflict("bad_transition")
    if before and ("count_revision" in body or "expected_visit_version" in body or op == "residual.take-back"):
        snapshot = counts.Counts(db, before["patient_id"])
        review = snapshot.review(before["item_key"])
        if "count_revision" in body and body["count_revision"] != review["count_revision"]:
            raise Conflict("version_conflict")
    extra = {}
    if op == "residual.save":
        patient = record_id(values.get("patient_id", before and before["patient_id"]))
        get(db, "patient", patient)
        visit = _visit(db, patient, values.get("visit_id", before and before["visit_id"]))
        if before and (patient != before["patient_id"] or visit != before["visit_id"]):
            raise InvalidFields(["patient_id", "visit_id"])
        if "expected_visit_version" in body:
            if visit is None:
                raise InvalidFields(["visit_id"])
            target = db.execute("SELECT version,status FROM visits WHERE visit_id=? AND patient_id=?",
                                (visit, patient)).fetchone()
            require_same_version(target, body["expected_visit_version"])
            if target["status"] == "cancelled":
                raise Conflict("visit_cancelled")
            # 訪問中の自動保存は、後続の実測がある古い行を上書きしない。履歴からの訂正は別操作。
            if before and (review["recounted_on"] or "count_missing" in review["count_reasons"]):
                raise Conflict("residual_recounted")
        if before is None:
            active_visit(db, patient, visit)
        fields = _clean(db, values, before, patient, visit)
        if values.get("quantity_confirmed"):
            extra["quantity_confirmed"] = True
    elif op == "residual.take-back":
        fields = _take(db, values, before)
        snapshot.check_take(before["item_key"], fields)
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
    counts.Counts(db, after["patient_id"]).attach([after])
    return after


def attach_reservations(db, patient, rows, *, prescription=None):
    """一覧では全予約を、処方の照合では他の処方の予約だけを除いた数量を別の値で示す。"""
    if not rows:
        return
    unconfirmed, destinations = set(), {}
    reserved = reservations.reserved_quantities(db, patient, rows, unconfirmed=unconfirmed, destinations=destinations)
    if prescription is not None:
        own_unconfirmed = set()
        others = reservations.reserved_quantities(db, patient, rows, exclude=prescription, unconfirmed=own_unconfirmed)
        # availability と同じく、コードのない現物は自処方の予約も解放しない。
        for key in (row["item_key"] for row in rows if row["drug_code"]):
            reserved[key] = others.get(key, Decimal(0))
            unconfirmed.discard(key)
            if key in own_unconfirmed:
                unconfirmed.add(key)
    for row in rows:
        amount = reserved.get(row["item_key"], Decimal(0))
        available = row["available_quantity"]
        targets = destinations.get(row["item_key"], [])
        row["reserved_for"] = []
        row["reserved_quantity"] = float(amount)
        free = None
        if available is not None and row["item_key"] not in unconfirmed:
            balance = Decimal(str(available))
            if balance >= amount:
                row["reserved_for"] = [dict(t, quantity=float(t["quantity"])) for t in targets]
            free = max(Decimal(0), balance - amount)
        row["available_after_reservations"] = None if free is None else float(free)


def _previsit(db, patient, params):
    """同じ判定から、訪問前の履歴件数・活用可能件数・先頭5件と続きを返す。"""
    total_only = params["part"] == "previsit-count"
    if total_only and "before" in params or not total_only and params["part"] != "previsit":
        raise ValueError("bad_request")
    before = record_id(params["before"]) if "before" in params else None
    limit = 50 if before else 5
    snapshot = counts.Counts(db, patient)
    entries = {}
    represented = set()
    for key, row in reversed(snapshot.rows.items()):
        if row["removed"] or row["taken_at"] or row["visit_status"] == "cancelled":
            continue
        result = snapshot.review(key)
        if result["recounted_on"] or "count_missing" in result["count_reasons"]:
            continue
        # 同順位の明細は確認先を1件だけ置く。表示のキーは実測順の根拠にはしない。
        if "count_order" in result["count_reasons"]:
            if represented.intersection(result["related_item_keys"]):
                continue
            represented.add(key)
        entries[key] = dict(row, **result)
    attach_reservations(db, patient, list(entries.values()))
    # The UI compares a positive safe integer across page requests, including a separate count request.
    edition = [(key, r["version"], r["count_revision"], r["reserved_quantity"], r["reserved_for"],
                r["available_after_reservations"]) for key, r in entries.items()]
    revision = int(payload_hash(edition)[:13], 16) + 1
    summary = dict(patient_id=patient, revision=revision, total=len(entries),
                   available_total=sum((r["available_after_reservations"] or 0) > 0 for r in entries.values()))
    if total_only:
        return summary
    keys = [k for k in entries if before is None or k < before][:limit + 1]
    rows = []
    for found in db.execute("""
            SELECT i.patient_id,i.item_key,i.version,i.visit_id,v.visit_date,i.drug_name,i.quantity,i.unit,
                   i.reason,i.storage,i.appearance,i.action,i.reuse,i.note,i.counted_at,i.stock_ref
            FROM pharmacy_residual_items i LEFT JOIN visits v USING(patient_id,visit_id)
            WHERE i.patient_id=? AND i.item_key IN (SELECT value FROM json_each(?)) ORDER BY i.item_key DESC""",
                            (patient, json.dumps(keys[:limit]))):
        row = entries[found["item_key"]]
        details = {k: row[k] for k in (
            "remaining", "available_after_reservations", "reserved_quantity", "used_quantity", "count_revision",
            "counted_from", "counted_until", "related_used_quantity", "related_taken_quantity",
            "count_reasons", "related_item_keys", "related_visit_ids", "review_visits")}
        rows.append(dict(found, available_quantity=row["available_after_reservations"], **details))
    return dict(summary, items=rows, more=len(keys) > limit)


def listing(db, patient, visit, params):
    if "part" in params:
        if visit is not None or {"supply", "id", "offset"}.intersection(params):
            raise ValueError("bad_request")
        return _previsit(db, patient, params)
    where, args = "i.patient_id=? AND i.removed=0", (patient,)
    if "id" in params:
        where += " AND i.item_key=?"
        args += (record_id(params["id"]),)
    if visit is not None:
        _visit(db, patient, visit)
        where += " AND i.visit_id=?"
        args += (visit,)

    def fetch(limit, offset):
        rows = []
        for r in db.execute(
                "SELECT i.*, "
                "v.visit_date, v.status='cancelled' AS visit_cancelled "
                f"FROM pharmacy_residual_items i LEFT JOIN visits v ON v.visit_id=i.visit_id "
                f"WHERE {where} ORDER BY i.item_key DESC LIMIT ? OFFSET ?",
                (*args, limit, offset)):
            row = dict(r)
            row["visit_cancelled"] = bool(row["visit_cancelled"])
            rows.append(row)
        return rows

    result = page(fetch, params, size=50)
    _attach_uses(db, result["items"])
    attach_reservations(db, patient, result["items"])
    dispensing.attach_removals(db, patient, result["items"], "item_key")
    if visit is not None:
        result["check"] = check(db, patient, visit)
    return result


def history(db, key, params):
    current = item(db, key)

    def fetch(limit, offset):
        return [json.loads(r[0]) for r in db.execute(
            "SELECT after_json FROM audit_events WHERE entity_id=? AND kind IN "
            "('pharmacy.residual.save','pharmacy.residual.take-back','pharmacy.residual.remove','pharmacy.residual.balance') "
            "ORDER BY event_id DESC LIMIT ? OFFSET ?", (key, limit, offset))]

    # A use or its cancellation increments the same item version as a correction or a removal.
    return {**page(fetch, params, size=50), "history_revision": str(current["version"])}


def _attach_uses(db, rows):
    if not rows:
        return
    by_key = {r["item_key"]: [] for r in rows}
    for use in db.execute(
            "SELECT u.*,p.issued_on,p.institution,p.voided_at,p.version AS current_version "
            "FROM pharmacy_residual_uses u JOIN pharmacy_prescriptions p USING(patient_id,prescription_id) "
            "WHERE u.item_key IN (SELECT value FROM json_each(?)) ORDER BY u.use_id DESC", (json.dumps(list(by_key)),)):
        by_key[use["item_key"]].append(dict(use))
    dispensing.attach_content_changes(db, [u for uses in by_key.values() for u in uses],
                                      "prescription_id", "prescription_version")
    for row in rows:
        row["uses"] = by_key[row["item_key"]]
    counts.Counts(db, rows[0]["patient_id"]).attach(rows)


def related_items(db, patient, prescription):
    """Read potential matches, including superseded counts and uses whose target line was corrected."""
    rows = [dict(row) for row in db.execute("""
        SELECT i.*, v.visit_date, v.version AS visit_version,
               v.status AS visit_status, last.actor_staff_id AS recorded_by, last.at AS recorded_at,
               i.quantity IS NULL AND EXISTS (
                   SELECT 1 FROM audit_events a WHERE a.kind='pharmacy.residual.save' AND a.entity_id=i.item_key
                   AND json_valid(a.before_json) AND json_extract(a.before_json,'$.quantity') IS NOT NULL
               ) AS cleared
        FROM pharmacy_residual_items i LEFT JOIN visits v USING(patient_id,visit_id)
        LEFT JOIN audit_events last ON last.event_id=(
            SELECT max(a.event_id) FROM audit_events a WHERE a.kind='pharmacy.residual.save' AND a.entity_id=i.item_key)
        WHERE i.patient_id=? AND (EXISTS (
            SELECT 1 FROM pharmacy_prescription_lines l WHERE l.prescription_id=? AND
            CASE WHEN i.drug_code='' THEN l.drug_name=i.drug_name
                 ELSE i.code_system=l.code_system AND i.drug_code=l.drug_code END)
            OR EXISTS (SELECT 1 FROM pharmacy_residual_uses u WHERE u.patient_id=i.patient_id
                       AND u.item_key=i.item_key AND u.prescription_id=?))
        ORDER BY i.item_key""", (patient, prescription, prescription))]
    _attach_uses(db, rows)
    dispensing.attach_removals(db, patient, rows, "item_key")
    return rows


def matching_lines(row, rx):
    """A legacy name can identify candidates, never a product code that differs from a recorded code."""
    def matches(line):
        if row["drug_code"]:
            return (row["code_system"], row["drug_code"]) == (line["code_system"], line["drug_code"])
        return row["drug_name"] == line["drug_name"]

    return {n: line for n, line in enumerate(rx["lines"], 1) if matches(line)}


def attach_day_reasons(db, patient, records):
    """Review holds once for the page, including prescriptions with no inquiry."""
    page_courses = [adjustments.conversion_courses(db, rx) for rx in records]
    regimen.check_holds(db, patient, [course for courses in page_courses for course in courses])
    for rx, courses in zip(records, page_courses, strict=True):
        rx["residual_day_reasons"] = [course.day_reason() for course in courses]


def continuation_day_reasons(rx):
    """未保存の下書きだけ、追加指示欄の省略を「入力なし」と読める。"""
    if "version" not in rx and "instructions" not in rx:
        rx = dict(rx, instructions=[])
    return day_reasons(rx)


def day_reasons(rx, *, proposed_days=None):
    """One reason per ordered row. Only a completed read of this edition can establish an empty set."""
    return [regimen.line_day_reason(line, {}, proposed_days) for line in regimen.scheduled_lines(rx)]


def daily_day_reasons(rx):
    """``day_reasons`` と、用法の記載から連日と確かめられない行の保留をまとめて返す。"""
    return [reason or ("" if regimen.daily_usage(line, line.get("days")) else "unconfirmed")
            for line, reason in zip(regimen.scheduled_lines(rx), day_reasons(rx), strict=True)]


def _plan(db, row, rx, body, uses, *, courses, review=None):
    if not row["reuse"] or row["removed"] or row["taken_at"] or not row["quantity"]:
        raise Conflict("bad_transition")
    if row.get("visit_cancelled") or row.get("visit_status") == "cancelled":
        raise Conflict("bad_transition")
    if any(u["prescription_id"] == rx["prescription_id"] and u["cancelled_at"] is None for u in uses):
        raise Conflict("residual_duplicate")

    lines = matching_lines(row, rx)
    if not lines:
        raise InvalidFields(["prescription"])
    number = body.get("line_no", next(iter(lines)) if len(lines) == 1 else None)
    if type(number) is not int or number not in lines:
        raise InvalidFields(["line_no"])
    line = lines[number]
    name_only = not row["drug_code"]
    system, drug = line["code_system"] or "", line["drug_code"] or line["drug_name"]
    # A corrected legacy line gains a code. Its earlier use is still keyed by name until cancelled.
    if db.execute("SELECT 1 FROM pharmacy_residual_uses WHERE prescription_id=? AND cancelled_at IS NULL "
                  "AND ((drug_system=? AND drug_key=?) OR (drug_system='' AND drug_key=?))",
                  (rx["prescription_id"], system, drug, line["drug_name"])).fetchone():
        raise Conflict("residual_duplicate")
    if row["count_reasons"] == ["check_balance"]:
        raise InvalidFields(["used_quantity"])
    if row["count_reasons"]:
        raise Conflict("residual_recounted")
    unit = line.get("quantity_unit") or line.get("total_unit")
    if unit and row["unit"] != unit:
        raise InvalidFields(["unit"])
    daily = line.get("daily_quantity")
    amount = body.get("used_quantity")
    course = courses[number - 1]
    if "days" in body:
        days = body["days"]
        if not daily or not unit or "used_quantity" in body or type(days) is not int or not 1 <= days <= 9999:
            raise InvalidFields(["days"])
        if name_only or course.day_reason(days):
            raise Conflict("residual_days_unavailable")
        amount = float(Decimal(str(daily)) * days)
    if not quantity(amount) or not amount or counts.balance(row["available_quantity"], [amount]) is None:
        raise InvalidFields(["used_quantity"])
    import pharmacy_residual_allocation as allocation
    checked = allocation.validate_use(db, rx, row, number, amount, courses=courses)
    if review is not None:
        review.update(checked)
    if "days" not in body:
        # An explicit quantity remains usable even when it cannot be expressed in whole days.
        dated = line.get("started_on") or course.effective.get("started_on")
        ratio = Decimal(str(amount)) / Decimal(str(daily)) if dated and daily and not name_only and not course.reasons else None
        days = int(ratio) if ratio and ratio == int(ratio) and ratio <= 9999 else None
        if days and course.day_reason(days):
            days = None
    start = course.use_start(row, days, line["started_on"])
    return {"prescription_id": rx["prescription_id"], "prescription_version": rx["version"],
            "line_no": number, "rp_no": line.get("rp_no"), "drug_system": system, "drug_key": drug,
            "prescription_digest": dispensing.content_digest(rx),
            "used_quantity": amount, "suggested_days": days, "started_on": start,
            "suggested_end": prescriptions.period_end(start, days)}


def use_tx(db, op, body, *, actor, registry):
    if not db.in_transaction:
        raise RuntimeError("residual use outside transaction")
    require_pharmacist(db, actor, registry)
    cancel = op == "residual.cancel-use"
    keys = ("reason",) if cancel else (
        "used_quantity", "days", "prescription_version", "line_no", "count_revision", "used_at", "allocation_revision")
    if unknown_fields(body, ("actor", "item_key", "expected_version", "prescription", *keys)):
        raise InvalidFields(["values"])
    row = item(db, body.get("item_key"))
    require_same_version(row, body.get("expected_version"))
    key, patient = row["item_key"], row["patient_id"]
    ident = record_id(body.get("prescription"))
    now = time.time()
    if cancel:
        bad = []
        reason = text_field(body, bad, "reason", 200, required=True)
        if bad:
            raise InvalidFields(bad)
        current = db.execute("SELECT * FROM pharmacy_residual_uses WHERE item_key=? AND prescription_id=? "
                             "AND cancelled_at IS NULL", (key, ident)).fetchone()
        if current is None:
            raise Conflict("bad_transition")
        before = dict(current)
        use_id = before["use_id"]
        db.execute("UPDATE pharmacy_residual_uses SET cancelled_by=?,cancelled_at=?,reason=?,version=version+1,"
                   "updated_at=? WHERE use_id=?", (actor, now, reason, now, use_id))
    else:
        rx = active_prescription(db, patient, ident, include_empty_instructions=True)
        require_same_version(rx, body.get("prescription_version"))
        uses = db.execute("SELECT * FROM pharmacy_residual_uses WHERE item_key=? AND cancelled_at IS NULL", (key,)).fetchall()
        courses = adjustments.conversion_courses(db, rx)
        regimen.check_holds(db, patient, courses)
        snapshot = counts.Counts(db, patient)
        measured = snapshot.rows[key]
        reviewed = dict(row, uses=uses, visit_status=measured["visit_status"], **snapshot.review(key))
        if "count_revision" in body and body["count_revision"] != reviewed["count_revision"]:
            raise Conflict("version_conflict")
        review = {}
        plan = _plan(db, reviewed, rx, body, uses, courses=courses, review=review)
        if "allocation_revision" in body and body["allocation_revision"] != review["allocation_revision"]:
            raise Conflict("version_conflict")
        if "used_at" in body:
            stamp = body["used_at"]
            if not local_minute(stamp) or measured["first"] and stamp < measured["first"]:
                raise InvalidFields(["used_at"])
            plan["used_at"] = stamp
        if op == "residual.preview":
            return {"plan": plan, "count_revision": reviewed["count_revision"], **review}
        before = None
        use_id = db.execute(
            "INSERT INTO pharmacy_residual_uses(patient_id,item_key,created_by,created_at,updated_at,"
            f"{','.join(plan)}) VALUES(?,?,?,?,?,{','.join('?' for _ in plan)})",
            (patient, key, actor, now, now, *plan.values())).lastrowid
    after = dict(db.execute("SELECT * FROM pharmacy_residual_uses WHERE use_id=?", (use_id,)).fetchone())
    db.execute("UPDATE pharmacy_residual_items SET version=version+1,updated_at=?,actor_staff_id=? WHERE item_key=?",
               (now, actor, key))
    audit(db, actor, "pharmacy." + op, use_id, before, after)
    updated = item(db, key)
    audit(db, actor, "pharmacy.residual.balance", key, row, {**updated, "use_id": use_id})
    _attach_uses(db, [updated])
    return {"record": updated}
