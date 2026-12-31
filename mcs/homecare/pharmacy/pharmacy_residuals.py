"""訪問時の残薬確認と薬ごとの数量・持ち帰りを記録する。"""
from decimal import Decimal
import json
import math
import time

from homecare_records import (InvalidFields, get, page, record_id, require_actor, require_same_version,
                              text_field, unknown_fields)
from homecare_store import Conflict, audit
import pharmacy_dispensing as dispensing
import pharmacy_prescriptions as prescriptions
from pharmacy_receipts import active_prescription, active_visit, local_minute, patient_reference
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_regimen as regimen
from pharmacy_read_draft import drug_name_key
from pharmacy_staff import require_pharmacist

TEXT = {"drug_name": 180, "drug_code": 80, "code_system": 40, "unit": 18,
        "storage": 200, "appearance": 200, "note": 300}
FIELDS = (*TEXT, "quantity", "action", "reason", "reuse")
ACTIONS = ("unknown", "continue", "adjust", "return", "disposal_consult", "take_back")
REASONS = ("", "forgot", "stopped", "prn", "surplus", "other")
TAKE = ("taken_at", "taken_by", "taken_quantity", "disposition", "disposition_to")
# Only a decided residual inquiry is evidence that two prescriptions share one reduction decision.
_RESIDUAL_INQUIRY = "category='residual' AND status IN ('reflected','partial')"


def item(db, key):
    row = db.execute("SELECT * FROM pharmacy_residual_items WHERE item_key=?", (record_id(key),)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _visit(db, patient, visit):
    return patient_reference(db, patient, "visits", "visit_id", visit)


def _declarations(db, patient, visit):
    return db.execute(
        "SELECT c.state,coalesce(c.version,0) AS version,r.leftover_none FROM visits v "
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
    if visit and amount != 0:
        declaration = _declarations(db, patient, visit)
        if declaration and (declaration["state"] == "none" or declaration["leftover_none"]):
            raise Conflict("residual_conflict")
    data.update(patient_id=patient, visit_id=visit, quantity=amount, reuse=int(reuse))
    if visit and db.execute(
            "SELECT 1 FROM pharmacy_residual_items WHERE visit_id=? AND removed=0 AND code_system=? AND "
            "CASE WHEN drug_code='' THEN drug_name ELSE drug_code END=? AND item_key<>?",
            (visit, data["code_system"], data["drug_code"] or data["drug_name"], before["item_key"] if before else 0)).fetchone():
        raise Conflict("residual_duplicate")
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
            target = db.execute("SELECT version FROM visits WHERE visit_id=? AND patient_id=?", (visit, patient)).fetchone()
            require_same_version(target, body["expected_visit_version"])
        if before is None:
            active_visit(db, patient, visit)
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


# A late entry for an older visit must not supersede a later count. Without a visit use the JST entry date.
# Cancelling a visit does not undo a use. Keep the earlier balance unavailable until the last use is cancelled.
_RECOUNT = """
SELECT max(coalesce(v.visit_date,date(n.created_at,'unixepoch','+9 hours')))
FROM pharmacy_residual_items n LEFT JOIN visits v ON v.visit_id=n.visit_id
WHERE n.patient_id=i.patient_id AND n.removed=0
  AND (v.visit_id IS NULL OR v.status<>'cancelled' OR EXISTS (
       SELECT 1 FROM pharmacy_residual_uses u WHERE u.item_key=n.item_key AND u.cancelled_at IS NULL))
  AND CASE WHEN n.drug_code='' OR i.drug_code='' THEN n.drug_name=i.drug_name
           ELSE n.code_system=i.code_system AND n.drug_code=i.drug_code END
  AND (coalesce(v.visit_date,date(n.created_at,'unixepoch','+9 hours')),n.item_key)
      > (coalesce((SELECT visit_date FROM visits WHERE visit_id=i.visit_id),
                  date(i.created_at,'unixepoch','+9 hours')),i.item_key)
"""


# Same replacement rule as _RECOUNT, ranked once for the whole patient. A coded item is superseded
# by the same code or by an uncoded item of the same name. An uncoded item matches either by name.
# Keep taken items and cancelled visits with active uses in the ranking, never in the displayed list.
_ON_HAND = """
WITH counted AS (
    SELECT i.item_key,i.drug_name,i.drug_code,i.code_system,v.visit_date,
           i.taken_at IS NULL AND v.status IS NOT 'cancelled' AS available,
           row_number() OVER (ORDER BY coalesce(v.visit_date,date(i.created_at,'unixepoch','+9 hours')),i.item_key) AS seq
    FROM pharmacy_residual_items i LEFT JOIN visits v ON v.visit_id=i.visit_id
    WHERE i.patient_id=:patient AND i.removed=0 AND (v.status IS NOT 'cancelled' OR EXISTS (
        SELECT 1 FROM pharmacy_residual_uses u WHERE u.item_key=i.item_key AND u.cancelled_at IS NULL))
), ranked AS (
    SELECT item_key,visit_date,drug_code,available,seq,
           max(seq) OVER (PARTITION BY code_system,drug_code) AS last_code,
           max(seq) OVER (PARTITION BY drug_name) AS last_name,
           max(seq) FILTER (WHERE drug_code='') OVER (PARTITION BY drug_name) AS last_uncoded
    FROM counted
), on_hand AS (
    SELECT item_key,visit_date FROM ranked WHERE available AND
        CASE WHEN drug_code='' THEN seq=last_name
             ELSE seq=last_code AND seq>coalesce(last_uncoded,0) END
), edition AS (
    -- Both versions only increase. Include removed rows so cancellation also invalidates earlier pages.
    SELECT coalesce(sum(i.version+coalesce(v.version,0)),0) AS revision
    FROM pharmacy_residual_items i LEFT JOIN visits v ON v.visit_id=i.visit_id WHERE i.patient_id=:patient
)
"""


def _previsit(db, patient, params):
    """First five, an independent exact count, or one continuation. Never expand the full history in Python."""
    args = {"patient": patient}
    if params["part"] == "previsit-count":
        if "before" in params:
            raise ValueError("bad_request")
        row = db.execute(_ON_HAND + "SELECT revision,(SELECT count(*) FROM on_hand) AS total FROM edition", args).fetchone()
        return {"patient_id": patient, **dict(row)}
    if params["part"] != "previsit":
        raise ValueError("bad_request")
    limit = 50 if "before" in params else 5
    args.update(before=record_id(params["before"]) if "before" in params else None, limit=limit + 1)
    rows = [dict(row) for row in db.execute(_ON_HAND + """
        SELECT e.revision,i.patient_id,i.item_key,i.version,i.visit_id,h.visit_date,i.drug_name,i.quantity,i.unit,
               i.reason,i.storage,i.appearance,i.action,i.reuse,i.note
        FROM on_hand h JOIN pharmacy_residual_items i USING(item_key) CROSS JOIN edition e
        WHERE :before IS NULL OR h.item_key<:before ORDER BY h.item_key DESC LIMIT :limit""", args)]
    revision = rows[0]["revision"] if rows else None
    for row in rows:
        del row["revision"]
    return {"patient_id": patient, "revision": revision, "items": rows[:limit], "more": len(rows) > limit}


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
                f"SELECT i.*, ({_RECOUNT}) AS recounted_on, "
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


def _remaining(row, uses):
    if row["quantity"] is None:
        return None
    total = Decimal(str(row["quantity"])) - Decimal(str(row["taken_quantity"] or 0))
    return total - sum(Decimal(str(u["used_quantity"])) for u in uses if u["cancelled_at"] is None)


def _use_limit_error(field, limit, *, line_no, amount):
    error = Conflict("residual_amount_exceeds")
    error.fields = [field]
    error.line_no = line_no
    error.used_quantity = float(amount)
    error.comparison = {"limit_days": limit["days"], "limit_quantity": float(limit["quantity"]),
                        "unit": limit["unit"], "basis": limit["basis"]}
    raise error


def _applied_quantity(uses, prescription, line_no=None):
    """同じ処方の同じ行へすでに充てた有効な数量。取消済みや別の割当は差し引かない。"""
    return sum((Decimal(str(u["used_quantity"])) for u in uses
                if u["prescription_id"] == prescription and u["cancelled_at"] is None
                and (line_no is None or u["line_no"] == line_no)), Decimal(0))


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
        uses = by_key[row["item_key"]]
        remaining = _remaining(row, uses)
        row.update(uses=uses, remaining=None if remaining is None else float(remaining))


def related_items(db, patient, prescription):
    """Read potential matches, including superseded counts and uses whose target line was corrected."""
    rows = [dict(row) for row in db.execute(f"""
        SELECT i.*, ({_RECOUNT}) AS recounted_on, v.visit_date, v.version AS visit_version,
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
                       AND u.item_key=i.item_key AND u.prescription_id=?)
            OR EXISTS (SELECT 1 FROM pharmacy_residual_uses u JOIN pharmacy_inquiries q
                       ON q.patient_id=u.patient_id AND q.category='residual'
                       AND q.status IN ('reflected','partial')
                       AND ((q.prescription_id=u.prescription_id AND q.reflected_prescription_id=?)
                            OR (q.reflected_prescription_id=u.prescription_id AND q.prescription_id=?))
                       WHERE u.item_key=i.item_key
                       AND (q.residual_item_key IS NULL OR q.residual_item_key=i.item_key)))
        ORDER BY i.item_key""", (patient, prescription, prescription, prescription, prescription))]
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


def _use_product_matches(use, system, drug, drug_name):
    """Use the registration-time product identity, including a legacy name-only key."""
    return ((use["drug_system"], use["drug_key"]) == (system, drug)
            or use["drug_system"] == "" and use["drug_key"] == drug_name)


def _use_refs(uses):
    return [{"use_id": use["use_id"], "item_key": use["item_key"], "prescription_id": use["prescription_id"],
             "prescription_version": use["prescription_version"], "line_no": use["line_no"],
             "used_quantity": use["used_quantity"]} for use in uses]


def _duplicate_error(uses, inquiry_ids=()):
    error = Conflict("residual_duplicate")
    comparison = {"existing_uses": _use_refs(uses)}
    if inquiry_ids:
        comparison["inquiry_ids"] = sorted(inquiry_ids)
    error.comparison = comparison
    raise error


def _drug_text_matches(text, row, line):
    return drug_name_key(text) in {drug_name_key(line["drug_name"]), drug_name_key(row["drug_name"])}


def _scope_positions(scope):
    if scope.startswith("{"):
        try:
            positions = json.loads(scope).get("positions")
        except (AttributeError, ValueError):
            return ()
        return tuple(positions) if isinstance(positions, list) and all(type(p) is int and p > 0 for p in positions) else ()
    tokens = [adjustments._POS_TOKEN_RE.fullmatch(part.strip())
              for part in adjustments._SCOPE_SEPARATOR.split(scope)]
    return tuple(int(token.group(1)) for token in tokens) if tokens and all(tokens) else ()


def _inquiry_applies_to_item(db, inquiry, row, line, *, uncertain=False):
    """照会に現物または対象薬の指定があるときは、その範囲だけを重複判定に使う。"""
    if inquiry["residual_item_key"] is not None:
        return inquiry["residual_item_key"] == row["item_key"]
    scope = (inquiry["reflected_scope"] or "").strip()
    if scope:
        positions = _scope_positions(scope)
        if scope.startswith("{") or positions:
            if not positions:
                return uncertain
            marks = ",".join("?" for _ in positions)
            names = [r[0] for r in db.execute(
                f"SELECT drug_name FROM pharmacy_prescription_lines WHERE prescription_id=? AND position IN ({marks})",
                (inquiry["prescription_id"], *positions))]
            if not names:
                return uncertain
            return any(drug_name_key(name) in {drug_name_key(line["drug_name"]), drug_name_key(row["drug_name"])}
                       for name in names)
        for part in adjustments._SCOPE_SEPARATOR.split(scope):
            part = part.strip().removesuffix("のみ").removesuffix("だけ")
            if part and _drug_text_matches(part, row, line):
                return True
        return False
    target = (inquiry["target_drug"] or "").strip()
    if not target:
        return True
    if target.startswith(("{", "pos:")) or adjustments._SCOPE_SEPARATOR.search(target):
        return uncertain
    return _drug_text_matches(target, row, line)


def inquiry_use_links(db, row, prescription_id):
    """確定した照会で今の処方と結ばれる側へ記録した使用を、照会IDごとに返す。"""
    result = {}
    for inquiry in db.execute(
            f"SELECT * FROM pharmacy_inquiries WHERE patient_id=? AND {_RESIDUAL_INQUIRY} "
            "AND (prescription_id=? OR reflected_prescription_id=?) "
            "AND prescription_id IS NOT NULL AND reflected_prescription_id IS NOT NULL",
            (row["patient_id"], prescription_id, prescription_id)):
        line = {"drug_name": row["drug_name"], "drug_code": row["drug_code"]}
        if not _inquiry_applies_to_item(db, inquiry, row, line, uncertain=True):
            continue
        sides = {inquiry["prescription_id"], inquiry["reflected_prescription_id"]}
        marks = ",".join("?" for _ in sides)
        for use in db.execute(
                f"SELECT * FROM pharmacy_residual_uses WHERE item_key=? AND prescription_id IN ({marks})",
                (row["item_key"], *sorted(sides))):
            result.setdefault(use["use_id"], set()).add(inquiry["inquiry_id"])
    return result


def _decision_prescriptions(course, rx):
    """照会の元行と反映先行が一意に結ばれたときだけ、その2処方を返す。"""
    effective = course.effective
    source = effective.get("source_prescription_id")
    reflected = effective.get("effective_prescription_id")
    if type(source) is not int or type(reflected) is not int or source == reflected:
        return ()
    if rx["prescription_id"] not in (source, reflected):
        return ()
    return tuple(sorted((source, reflected)))


def _inquiry_rows_for_pair(db, row, pair):
    marks = ",".join("?" for _ in pair)
    return [dict(r) for r in db.execute(
        f"SELECT * FROM pharmacy_inquiries WHERE patient_id=? AND {_RESIDUAL_INQUIRY} "
        f"AND prescription_id IN ({marks}) AND reflected_prescription_id IN ({marks})",
        (row["patient_id"], *pair, *pair))]


def _inquiry_linked_uses(db, row, rx, line, system, drug, course):
    """同じ残薬明細を、一意に結ばれた照会の元処方と反映先の両方へ充てていないか調べる。"""
    pairs = {}
    if pair := _decision_prescriptions(course, rx):
        pairs[pair] = "line"
    effective = course.effective
    ambiguous = effective.get("conflict") or (effective.get("regimen_unconfirmed") and not pairs)
    if not ambiguous:
        for inquiry in db.execute(
                f"SELECT * FROM pharmacy_inquiries WHERE patient_id=? AND {_RESIDUAL_INQUIRY} "
                "AND (prescription_id=? OR reflected_prescription_id=?) "
                "AND prescription_id IS NOT NULL AND reflected_prescription_id IS NOT NULL",
                (row["patient_id"], rx["prescription_id"], rx["prescription_id"])):
            inquiry = dict(inquiry)
            if not _inquiry_applies_to_item(db, inquiry, row, line):
                continue
            sides = tuple(sorted((inquiry["prescription_id"], inquiry["reflected_prescription_id"])))
            if len(set(sides)) == 2 and rx["prescription_id"] in sides:
                pairs.setdefault(sides, "target")
    for inquiry in db.execute(
            f"SELECT * FROM pharmacy_inquiries WHERE patient_id=? AND {_RESIDUAL_INQUIRY} "
            "AND residual_item_key=? AND (prescription_id=? OR reflected_prescription_id=?) "
            "AND prescription_id IS NOT NULL AND reflected_prescription_id IS NOT NULL",
            (row["patient_id"], row["item_key"], rx["prescription_id"], rx["prescription_id"])):
        sides = tuple(sorted((inquiry["prescription_id"], inquiry["reflected_prescription_id"])))
        if len(set(sides)) == 2 and rx["prescription_id"] in sides:
            pairs[sides] = "item"
    matches, inquiry_ids = [], set()
    for pair in pairs:
        other = tuple(pid for pid in pair if pid != rx["prescription_id"])
        inquiries = [r for r in _inquiry_rows_for_pair(db, row, pair)
                     if r["residual_item_key"] is None or r["residual_item_key"] == row["item_key"]]
        if not inquiries:
            continue
        marks = ",".join("?" for _ in other)
        for use in db.execute(
                f"SELECT * FROM pharmacy_residual_uses WHERE item_key=? AND prescription_id IN ({marks}) "
                "AND cancelled_at IS NULL ORDER BY use_id", (row["item_key"], *other)):
            if pairs[pair] == "item" or _use_product_matches(use, system, drug, line["drug_name"]):
                if use["use_id"] not in {existing["use_id"] for existing in matches}:
                    matches.append(dict(use))
                inquiry_ids.update(r["inquiry_id"] for r in inquiries)
    return matches, inquiry_ids


def _plan(db, row, rx, body, uses, *, courses):
    if not row["reuse"] or row["removed"] or row["taken_at"] or not row["quantity"]:
        raise Conflict("bad_transition")
    if row["visit_id"] is not None and db.execute(
            "SELECT 1 FROM visits WHERE visit_id=? AND status='cancelled'", (row["visit_id"],)).fetchone():
        raise Conflict("bad_transition")
    same_prescription = [u for u in uses if u["prescription_id"] == rx["prescription_id"] and u["cancelled_at"] is None]
    if same_prescription:
        _duplicate_error(same_prescription)

    if db.execute(f"SELECT ({_RECOUNT}) FROM pharmacy_residual_items i WHERE i.item_key=?", (row["item_key"],)).fetchone()[0]:
        raise Conflict("residual_recounted")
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
    same_product = [dict(u) for u in db.execute(
        "SELECT * FROM pharmacy_residual_uses WHERE prescription_id=? AND cancelled_at IS NULL "
        "AND ((drug_system=? AND drug_key=?) OR (drug_system='' AND drug_key=?)) ORDER BY use_id",
        (rx["prescription_id"], system, drug, line["drug_name"]))]
    if same_product:
        _duplicate_error(same_product)
    course = courses[number - 1]
    linked, inquiry_ids = _inquiry_linked_uses(db, row, rx, line, system, drug, course)
    if linked:
        _duplicate_error(linked, inquiry_ids)
    unit = line.get("quantity_unit") or line.get("total_unit")
    if unit and row["unit"] != unit:
        raise InvalidFields(["unit"])
    daily = line.get("daily_quantity")
    amount = body.get("used_quantity")
    limit = course.use_limit()
    if "days" in body:
        days = body["days"]
        if not daily or not unit or "used_quantity" in body or type(days) is not int or not 1 <= days <= 9999:
            raise InvalidFields(["days"])
        if name_only or course.day_reason(days):
            raise Conflict("residual_days_unavailable")
        amount_decimal = Decimal(str(daily)) * days
        if limit and days > limit["days"]:
            _use_limit_error("days", limit, line_no=number, amount=amount_decimal)
        amount = float(amount_decimal)
    else:
        amount_decimal = Decimal(str(amount)) if quantity(amount) else None
    if not quantity(amount) or not amount or Decimal(str(amount)) > _remaining(row, uses):
        raise InvalidFields(["used_quantity"])
    if amount_decimal is None:
        amount_decimal = Decimal(str(amount))
    if limit:
        available = limit["quantity"] - _applied_quantity(uses, rx["prescription_id"], number)
        if amount_decimal > max(Decimal(0), available):
            _use_limit_error("days" if "days" in body else "used_quantity", limit, line_no=number, amount=amount_decimal)
    if "days" not in body:
        # An explicit quantity remains usable even when it cannot be expressed in whole days.
        ratio = amount_decimal / Decimal(str(daily)) if daily and not name_only and not course.reasons else None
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
    keys = ("reason",) if cancel else ("used_quantity", "days", "prescription_version", "line_no")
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
        plan = _plan(db, row, rx, body, uses, courses=courses)
        if op == "residual.preview":
            return {"plan": plan}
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
