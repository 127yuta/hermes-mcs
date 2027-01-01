"""残薬先行の選択履歴を読んで、現物ごとにまだ使っていない予定量を求める。"""
from collections import defaultdict
from decimal import Decimal
import json

from mcs_util import payload_hash
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_counts as counts


def required(course):
    """短縮は予約しない。連日と確認して選んだ日数だけを今回分から分離する。"""
    choice = course.course_decision
    if not choice or choice["status"] != "selected" or choice["action"] != "residual_first":
        return None
    days = choice["course"]["days"] - choice["supply"]["days"]
    return Decimal(str(course.lines[-1]["daily_quantity"])) * days


def _candidates(db, patient, keys, exclude):
    """監査から候補を絞るだけ。訂正・撤回・反映後の有効性は通常の期間照合で判定する。"""
    return db.execute("""
        SELECT DISTINCT p.prescription_id
        FROM pharmacy_inquiries i JOIN pharmacy_prescriptions p USING(patient_id,prescription_id)
        JOIN audit_events a ON a.entity_id=p.prescription_id AND a.kind='pharmacy.prescription.update'
        WHERE p.patient_id=? AND p.prescription_id IS NOT ? AND p.voided_at IS NULL
          AND i.category='residual' AND i.status IN ('sent','partial','reflected')
          AND i.answered_at IS NOT NULL AND i.sent_prescription_version<p.version
          AND CASE WHEN json_valid(a.after_json) THEN
              json_extract(a.after_json,'$.patient_id')=p.patient_id
              AND json_extract(a.after_json,'$.rp_split.inquiry_id')=i.inquiry_id
              AND EXISTS (SELECT 1 FROM json_each(a.after_json,'$.rp_split.course_decisions') d
                          WHERE CASE WHEN d.type='object' THEN json_extract(d.value,'$.action')='residual_first'
                          AND json_extract(d.value,'$.item_key') IN (SELECT value FROM json_each(?)) END) END
        ORDER BY p.prescription_id""", (patient, exclude, json.dumps(sorted(keys))))


def _keys(item):
    return {item["item_key"], *item.get("related_item_keys", ())}


def _stock_uses(db, patient, keys):
    """再実測前後の使用をまとめて取得し、使用元の現物のコードと単位も検査する。"""
    return {(row["prescription_id"], row["item_key"]): row for row in db.execute("""
        SELECT u.*, i.code_system, i.drug_code, i.unit
        FROM pharmacy_residual_uses u JOIN pharmacy_residual_items i USING(patient_id,item_key)
        WHERE u.patient_id=? AND u.cancelled_at IS NULL AND u.item_key IN (SELECT value FROM json_each(?))
        """, (patient, json.dumps(sorted(keys))))}


def _applied(uses, rx, number, course, item):
    line = rx["lines"][number - 1]
    for key in sorted(_keys(item)):
        use = uses.get((rx["prescription_id"], key))
        if use and _matches(use, line) and (amount := _used(use, rx, number, course)):
            return use["use_id"], amount
    return None, Decimal(0)


def _coverage(db, patient, items, exclude, destinations=None):
    by_key = defaultdict(list)
    for item in items:
        for key in _keys(item):
            by_key[key].append(item)
    if not by_key:
        return
    candidates = list(_candidates(db, patient, by_key, exclude))
    if not candidates:
        return
    uses = _stock_uses(db, patient, by_key)
    for pid, in candidates:
        inquiries = adjustments._inquiry_rows(db, patient, pid)
        rx, _, _, _, courses, _ = adjustments._evaluated_prescription(db, patient, pid, inquiries)
        for number, course in enumerate(courses, 1):
            amount = required(course)
            if amount is None:
                continue
            choice = course.course_decision
            key = choice["item_key"]
            if key not in by_key:
                continue
            line = rx["lines"][number - 1]
            for item in by_key[key]:
                use_id, used = _applied(uses, rx, number, course, item)
                outstanding = max(Decimal(0), amount - used)
                # 現物が同じ可能性があれば、コードや単位が未確認でも予定を解放しない。
                uncertain = bool(outstanding and not _matches(item, line))
                if destinations is not None and outstanding and not uncertain and not use_id:
                    destinations.setdefault(item["item_key"], []).append(
                        dict(prescription_id=pid, version=rx["version"], line_no=number, quantity=outstanding))
                yield item["item_key"], outstanding, uncertain, (
                    pid, rx["version"], number, choice["inquiry_id"], key, choice["item_version"],
                    str(amount), use_id, str(used), uncertain)


def _matches(item, line):
    return (item["unit"] == line.get("quantity_unit") and item["drug_code"]
            and (item["code_system"], item["drug_code"]) == (line["code_system"], line["drug_code"]))


def _used(use, rx, number, course):
    """選択時の元行か、分離後から現在まで一意に引き継いだ製品への使用だけを充当する。"""
    first = course.effective.get("choice_source_version")
    line = rx["lines"][number - 1]
    if (not use or not first or not first <= use["prescription_version"] <= rx["version"]
            or (use["drug_system"], use["drug_key"]) != (line["code_system"], line["drug_code"])
            or use["prescription_version"] == first and use["line_no"] != course.course_decision["original_position"]
            or use["prescription_version"] == rx["version"] and use["line_no"] != number):
        return Decimal(0)
    return Decimal(str(use["used_quantity"]))


def reserved_quantities(db, patient, items, *, exclude=None, unconfirmed=None, destinations=None):
    """実測後の残量から別に差し引く量。処方の一覧も同じ監査と有効使用を一括で照合する。"""
    reserved = {item["item_key"]: Decimal(0) for item in items}
    for key, amount, uncertain, _ in _coverage(db, patient, items, exclude, destinations):
        reserved[key] += amount
        if uncertain and unconfirmed is not None:
            unconfirmed.add(key)
    return reserved


def availability(db, rx, item):
    """対象処方の予約は自身で使える。他の処方が既に使った分は残量に反映済み。"""
    exclude = rx["prescription_id"] if item["drug_code"] else None
    other = list(_coverage(db, rx["patient_id"], [item], exclude))
    reserved = sum((amount for _, amount, _, _ in other), Decimal(0))
    revision = payload_hash([entry for _, _, _, entry in other]) if other else None
    if any(uncertain for _, _, uncertain, _ in other):
        return None, reserved, revision
    if "available_quantity" in item:
        balance = item["available_quantity"]
    else:
        balance = counts.remaining(item, item["uses"])
    if balance is None or item.get("count_reasons"):
        return None, reserved, revision
    return max(Decimal(0), Decimal(str(balance)) - reserved), reserved, revision


def _current_count(db, patient, item, line):
    if not item.get("recounted_on"):
        return item

    snapshot = counts.Counts(db, patient)
    candidates = [dict(snapshot.rows[key], **snapshot.review(key)) for key in item["related_item_keys"]
                  if _matches(snapshot.rows[key], line)]
    current = [row for row in candidates if row["available_quantity"] is not None]
    return current[0] if len(current) == 1 else item


def assessment(db, rx, number, course, item):
    """選択を変更せずに現在の充足可否だけを返す。取消時には未使用分が再び予定に戻る。"""
    amount = required(course)
    if amount is None:
        return None
    choice = course.course_decision
    line = rx["lines"][number - 1]
    available, reserved, revision = None, Decimal(0), None
    use_id, used = None, Decimal(0)
    if item and _matches(item, line):
        item = _current_count(db, rx["patient_id"], item, line)
        uses = _stock_uses(db, rx["patient_id"], _keys(item))
        use_id, used = _applied(uses, rx, number, course, item)
        available, reserved, revision = availability(db, rx, item)
        if (not item["reuse"] or item["removed"] or item["taken_at"] or item["recounted_on"]
                or item["visit_status"] == "cancelled" or item["remaining"] is None):
            available = None
    outstanding = max(Decimal(0), amount - used)
    reason = None
    if used > amount:
        reason = "residual_overallocated"
    elif outstanding and available is None:
        reason = "residual_allocation_unconfirmed"
    elif outstanding and outstanding > available:
        reason = "residual_reserved"
    return dict(item_key=choice["item_key"], item_version=choice["item_version"], use_id=use_id,
                required_quantity=float(amount), used_quantity=float(used), outstanding_quantity=float(outstanding),
                reserved_elsewhere=float(reserved), available_quantity=None if available is None else float(available),
                reason=reason, status="review" if reason else "reserved" if outstanding else "used",
                revision=payload_hash([choice, revision, use_id, item and item["version"], item and item.get("count_revision")]))
