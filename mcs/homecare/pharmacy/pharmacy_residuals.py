"""訪問時の残薬確認と薬ごとの数量・持ち帰りを記録する。"""
from decimal import Decimal
import hashlib
import json
import math
import time

from homecare_records import (InvalidFields, get, page, record_id, require_actor, require_same_version,
                              text_field, unknown_fields)
from homecare_store import Conflict, audit
import homecare_carryovers
import pharmacy_dispensing as dispensing
import pharmacy_prescriptions as prescriptions
from pharmacy_receipts import active_prescription, active_visit, local_minute, patient_reference
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_regimen as regimen
from pharmacy_state_comparisons import unobserved
from pharmacy_staff import require_pharmacist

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


# 入力順は実測順ではない。日付が重ならない訪問だけを日付で比べ、同日は実終了が実開始より
# 前の組だけを確定順とする。訪問外・同日の時刻欠落・同時刻・時間帯の重なりは新旧を決めない。
def _as_visit(row):
    """共通の訪問実績順の判定へ渡す形。残薬行では status を visit_status として持つ。"""
    return {"patient_id": row["patient_id"], "visit_id": row["visit_id"], "visit_date": row["visit_date"],
            "status": row["visit_status"], "actual_start_time": row["actual_start_time"],
            "actual_end_time": row["actual_end_time"], "actual_end_next_day": row["actual_end_next_day"]}


def _certainly_before(first, second):
    """first の計数が second より確実に前か。予定時刻・作成順・IDでは決めない。"""
    if not first.get("visit_id") or not second.get("visit_id"):
        return False
    if first.get("visit_status") == "cancelled" or second.get("visit_status") == "cancelled":
        return False
    return homecare_carryovers.earlier_visit(_as_visit(first), _as_visit(second))


def _single_confirmed_place(row):
    """現行版の現物確認が1か所へ確かめられる場所だけ。申告や旧版では別現物と断定しない。"""
    places = row.get("confirmed_places") or set()
    return next(iter(places)) if len(places) == 1 else None


def _confirmed_separate(first, second):
    first_place, second_place = _single_confirmed_place(first), _single_confirmed_place(second)
    return bool(first_place and second_place and first_place[1].casefold() != second_place[1].casefold())


def _product_relation(first, second):
    """同じ薬の同じ単位だけを確定できる。保管場所の差だけでは別現物と断定しない。"""
    if _confirmed_separate(first, second):
        return "incompatible"
    first_coded, second_coded = bool(first["drug_code"]), bool(second["drug_code"])
    if first_coded and second_coded:
        if (first["code_system"], first["drug_code"]) == (second["code_system"], second["drug_code"]):
            relation = "same"
        else:
            return "incompatible"
    elif first["drug_name"] != second["drug_name"]:
        return "incompatible"
    else:
        # コードを持たない旧記録は、表示名と単位が一致するときだけ同じ対象の候補とみなす。
        relation = "same"
    if first.get("unit") and second.get("unit") and first["unit"] != second["unit"]:
        return "incompatible"
    if (first.get("storage") or "") != (second.get("storage") or ""):
        return "uncertain"
    return relation


def _count_rows(db, patient):
    rows = [dict(row) for row in db.execute("""
        SELECT i.item_key,i.patient_id,i.visit_id,i.drug_name,i.code_system,i.drug_code,i.quantity,i.unit,i.storage,
               i.reason,i.appearance,i.action,i.note,i.reuse,i.taken_at,i.removed,i.version,i.created_at,
               v.visit_date,v.status AS visit_status,v.version AS visit_version,
               v.actual_start_time,v.actual_end_time,v.actual_end_next_day,
               EXISTS(SELECT 1 FROM pharmacy_residual_uses u WHERE u.item_key=i.item_key AND u.cancelled_at IS NULL)
                   AS active_use
        FROM pharmacy_residual_items i LEFT JOIN visits v USING(patient_id,visit_id)
        WHERE i.patient_id=? ORDER BY i.item_key""", (patient,))]
    for row in rows:
        row["confirmed_places"] = set()
    by_item = {row["item_key"]: row for row in rows}
    if by_item:
        # 現行の直接観察が現行の残薬版へ向いているときだけ、別場所の現物と確認できた証拠にする。
        observed = db.execute("""
            SELECT o.place_kind,o.place,t.value AS target
            FROM pharmacy_home_observations o JOIN visits v USING(patient_id,visit_id)
            JOIN json_each(o.targets) t
            WHERE o.patient_id=? AND o.cancelled=0 AND o.source='direct' AND o.result='set' AND v.status!='cancelled'
              AND NOT EXISTS(SELECT 1 FROM pharmacy_home_observations n WHERE n.supersedes=o.observation_id)""",
            (patient,))
        for row in observed:
            target = json.loads(row["target"])
            item = by_item.get(target.get("item_key"))
            place = row["place"].strip()
            unknown = unobserved(place.casefold()) or place in ("不詳", "場所不明", "確認できず", "?", "？")
            if item and target.get("item_version") == item["version"] and place and not unknown:
                item["confirmed_places"].add((row["place_kind"], place))
    return rows


def _count_competitor(row):
    return not row["removed"] and (row["visit_status"] != "cancelled" or row["active_use"])


def _order_relation(first, second):
    """second が first より後なら after。測定対象か順序を確かめられなければ unclear。"""
    if first["item_key"] == second["item_key"] or not _count_competitor(second):
        return None
    product = _product_relation(first, second)
    if product == "incompatible":
        return None
    if _certainly_before(first, second):
        order = "after"
    elif _certainly_before(second, first):
        order = "before"
    else:
        order = "unclear"
    reasons = []
    if product == "uncertain":
        # 別現物か再計数かを確かめられない記録は、新旧どちら側でも活用根拠にしない。
        reasons.append("product_unconfirmed")
    if (first.get("storage") or "") != (second.get("storage") or ""):
        reasons.append("storage_unclear")
    if order == "before" and not reasons:
        return None
    if order == "unclear":
        reasons.append("order_unclear")
    elif order == "after" and second["quantity"] is None:
        reasons.append("unmeasured_recount")
    if reasons:
        return "unclear", tuple(dict.fromkeys(reasons))
    return "after", ()


def _order_evidence(row, others):
    keys = ("item_key", "visit_id", "version", "visit_version", "drug_name", "code_system", "drug_code",
            "quantity", "unit", "storage", "taken_at", "removed", "visit_date", "visit_status",
            "actual_start_time", "actual_end_time", "actual_end_next_day", "active_use")
    relevant = [row]
    for other in others:
        if other["item_key"] != row["item_key"] and _product_relation(row, other) != "incompatible":
            relevant.append(other)
    packed = []
    for item in sorted(relevant, key=lambda x: x["item_key"]):
        state = {key: item.get(key) for key in keys}
        state["confirmed_places"] = sorted(item.get("confirmed_places") or [])
        packed.append(state)
    return hashlib.sha256(json.dumps(packed, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()[:24]


def annotate_count_order(rows, others):
    """実測順が確かな再計数と、新旧を確かめられない競合を各行へ付ける。書き込みはしない。"""
    states = {}
    for row in rows:
        recounted, unclear = [], set()
        for other in others:
            relation = _order_relation(row, other)
            if relation is None:
                continue
            outcome, reasons = relation
            if outcome == "after":
                recounted.append(other)
            else:
                unclear.update(reasons)
        if recounted:
            latest = max(recounted, key=lambda item: (item.get("visit_date") or "", item["item_key"]))
            row["recounted_on"] = latest.get("visit_date")
        else:
            row["recounted_on"] = None
        row["recount_unclear"] = bool(unclear) and not row["recounted_on"]
        row["recount_unclear_reasons"] = sorted(unclear) if row["recount_unclear"] else []
        row["recount_order_revision"] = _order_evidence(row, [o for o in others if _count_competitor(o)])
        states[row["item_key"]] = {key: row[key] for key in
                                   ("recounted_on", "recount_unclear", "recount_unclear_reasons", "recount_order_revision")}
    return states


def apply_count_order(db, patient, rows):
    """画面や確定処理へ渡す行へ、同じ患者の全履歴から見た実測順だけを付ける。"""
    if not rows:
        return rows
    all_rows = _count_rows(db, patient)
    states = annotate_count_order(all_rows, all_rows)
    empty = {"recounted_on": None, "recount_unclear": False, "recount_unclear_reasons": [], "recount_order_revision": ""}
    for row in rows:
        row.update(states.get(row["item_key"], empty))
    return rows


def count_order_state(db, row):
    rows = _count_rows(db, row["patient_id"])
    states = annotate_count_order(rows, rows)
    return states.get(row["item_key"], {"recounted_on": None, "recount_unclear": False,
                                        "recount_unclear_reasons": [], "recount_order_revision": ""})



def _previsit(db, patient, params):
    """最初の5件・独立した件数・または continuation。新旧判定は実測順の共通実装だけを使う。"""
    rows = _count_rows(db, patient)
    annotate_count_order(rows, rows)
    revision = sum((row["version"] or 0) + (row.get("visit_version") or 0) for row in rows)
    # 現物確認も実測順の根拠なので、訂正や取消でページの版を失効させる。
    revision += db.execute("SELECT coalesce(sum(version),0) FROM pharmacy_home_observations WHERE patient_id=?",
                           (patient,)).fetchone()[0]
    current = [row for row in rows if not row["removed"] and not row["taken_at"]
               and row["visit_status"] != "cancelled" and not row["recounted_on"]]
    current.sort(key=lambda row: row["item_key"], reverse=True)
    if params["part"] == "previsit-count":
        if "before" in params:
            raise ValueError("bad_request")
        return {"patient_id": patient, "revision": revision, "total": len(current)}
    if params["part"] != "previsit":
        raise ValueError("bad_request")
    limit = 50 if "before" in params else 5
    before = record_id(params["before"]) if "before" in params else None
    if before is not None:
        current = [row for row in current if row["item_key"] < before]
    keys = ("patient_id", "item_key", "version", "visit_id", "visit_date", "drug_name", "quantity", "unit",
            "reason", "storage", "appearance", "action", "reuse", "note", "recounted_on", "recount_unclear",
            "recount_unclear_reasons", "recount_order_revision")
    shown = [{key: row.get(key) for key in keys} for row in current[:limit + 1]]
    return {"patient_id": patient, "revision": revision, "items": shown[:limit], "more": len(shown) > limit}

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
                "SELECT i.*, NULL AS recounted_on, "
                "v.visit_date, v.status='cancelled' AS visit_cancelled "
                f"FROM pharmacy_residual_items i LEFT JOIN visits v ON v.visit_id=i.visit_id "
                f"WHERE {where} ORDER BY i.item_key DESC LIMIT ? OFFSET ?",
                (*args, limit, offset)):
            row = dict(r)
            row["visit_cancelled"] = bool(row["visit_cancelled"])
            rows.append(row)
        return rows

    result = page(fetch, params, size=50)
    apply_count_order(db, patient, result["items"])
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
    rows = [dict(row) for row in db.execute("""
        SELECT i.*, NULL AS recounted_on, v.visit_date, v.version AS visit_version,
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
    apply_count_order(db, patient, rows)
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


def _plan(db, row, rx, body, uses, *, courses):
    if not row["reuse"] or row["removed"] or row["taken_at"] or not row["quantity"]:
        raise Conflict("bad_transition")
    if row["visit_id"] is not None and db.execute(
            "SELECT 1 FROM visits WHERE visit_id=? AND status='cancelled'", (row["visit_id"],)).fetchone():
        raise Conflict("bad_transition")
    if any(u["prescription_id"] == rx["prescription_id"] and u["cancelled_at"] is None for u in uses):
        raise Conflict("residual_duplicate")

    order = count_order_state(db, row)
    if order["recounted_on"] or order["recount_unclear"]:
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
    if db.execute("SELECT 1 FROM pharmacy_residual_uses WHERE prescription_id=? AND cancelled_at IS NULL "
                  "AND ((drug_system=? AND drug_key=?) OR (drug_system='' AND drug_key=?))",
                  (rx["prescription_id"], system, drug, line["drug_name"])).fetchone():
        raise Conflict("residual_duplicate")
    unit = line.get("quantity_unit") or line.get("total_unit")
    if unit and row["unit"] != unit:
        raise InvalidFields(["unit"])
    daily = line.get("daily_quantity")
    amount = body.get("used_quantity")
    course = courses[number - 1]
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
