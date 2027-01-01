"""非交付の明示記録から、同じ患者の照合に必要な処方版・判断・交付と残薬の版を一括で読む。"""
from collections import defaultdict
import json

from homecare_store import in_values
from mcs_util import payload_hash, search_fold
import pharmacy_change_impact as impact
import pharmacy_change_reasons as reasons
import pharmacy_dispensing_sources as dispensing
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_adjustments as residual
import pharmacy_zero_dispense_adjustments as adjustments
import pharmacy_zero_dispense_followups as followups


def _adjustments(db, patient, current):
    # 別患者と判明した処方の存在は、過去版・調整・照会のどの経路からも返さない。
    return [dict(row) for row in db.execute("""
        SELECT a.*, p.issued_on FROM pharmacy_zero_dispense_adjustments a
        JOIN pharmacy_prescriptions p USING(patient_id,prescription_id)
        JOIN pharmacy_prescriptions s ON s.patient_id=a.patient_id AND s.prescription_id=a.source_prescription_id
        LEFT JOIN pharmacy_rx_sources k ON k.source_id=s.source_id
        WHERE a.patient_id=? AND a.cancelled_at IS NULL AND p.issued_on<?
          AND s.void_kind IS NOT 'wrong_patient' AND p.void_kind IS NOT 'wrong_patient'
          AND coalesce(k.merged_into,s.source_id) IS ?
        ORDER BY a.adjustment_id""", (patient, current["issued_on"], current["source_key"]))]


def _papers(db, patient, current, rows, draft):
    day = current["issued_on"]
    ids = {row[key] for row in rows for key in ("prescription_id", "source_prescription_id")}
    first = min((row["issued_on"] for row in rows), default=day)
    # 日付訂正で今回の群から外れた別紙は、旧日付と現在版だけで確認を失効させる。
    headers = db.execute("""
        SELECT p.prescription_id,p.version,p.issued_on,p.voided_at,coalesce(k.merged_into,p.source_id) AS source_key,
               p.prescription_id IN (SELECT value FROM json_each(?)) OR p.issued_on=? OR
               (p.issued_on BETWEEN ? AND ? AND p.voided_at IS NULL AND
                (p.prescription_kind='regular' OR p.medication_changes IS NOT NULL)
                AND coalesce(k.merged_into,p.source_id) IS ?) AS needed,
               CASE WHEN p.issued_on<>? AND p.version>1 THEN (
                   SELECT min(json_extract(a.after_json,'$.version')) FROM audit_events a
                   WHERE a.entity_id=p.prescription_id AND a.kind IN ('pharmacy.prescription.create',
                       'pharmacy.prescription.update','pharmacy.prescription.restore','pharmacy.prescription.confirm-periods')
                     AND CASE WHEN json_valid(a.after_json) THEN json_extract(a.after_json,'$.patient_id')=p.patient_id
                       AND json_extract(a.after_json,'$.prescription_id')=p.prescription_id
                       AND json_extract(a.after_json,'$.issued_on')=?
                       AND json_extract(a.after_json,'$.version')<p.version END) END AS old_version
        FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources k ON k.source_id=p.source_id
        WHERE p.patient_id=? AND p.void_kind IS NOT 'wrong_patient' AND p.prescription_id IS NOT ?
          AND (needed OR old_version IS NOT NULL) ORDER BY p.prescription_id""",
        (json.dumps(sorted(ids)), day, first, day, current["source_key"], day, day, patient,
         current.get("prescription_id") if draft else None))
    headers = {r["prescription_id"]: dict(r) for r in headers}
    courses = prescriptions.courses_by_id(db, [i for i, r in headers.items() if r["needed"]], positions=True)
    old = []
    for ident, header in headers.items():
        if ident in courses:
            rx = courses[ident]
            rx.update(authorized=True, source_key=header["source_key"],
                      original_read=followups.original_read(rx))
        else:
            old.append(dict(header, patient_id=patient, authorized=True))
        if header["old_version"] is not None:
            old.append(dict(patient_id=patient, authorized=True, prescription_id=ident,
                            version=header["old_version"], issued_on=day, voided_at=None))
    return courses, old


def _decisions(db, patient, courses, current):
    """時点や用法を限定した判断で薬全体を閉じない。根拠の版も一括で照合する。"""
    entries = [(rx, change) for rx in courses.values() if rx["voided_at"] is None
               for change in rx.get("medication_changes", ()) if "prescription_id" in change.get("previous", {})]
    evidence = reasons.medication_evidence(db, patient, {c["reason_id"] for _, c in entries if c.get("reason_id")})
    day = current["issued_on"]
    for rx, change in entries:
        ref = change["previous"]
        valid = (not change.get("timings") and not change.get("first_timing") and not change.get("last_timing")
                 and (change.get("starts_on") or "") <= day <= (change.get("ends_on") or day)
                 and (not change.get("reason_id") or
                      evidence.get(change["reason_id"], {}).get("version") == change["reason_version"]))
        yield dict(patient_id=patient, authorized=True, prescription_id=rx["prescription_id"],
                   prescription_version=rx["version"], source_prescription_id=ref["prescription_id"],
                   source_prescription_version=ref["version"], source_position=ref["position"],
                   scope="linked" if valid else "unknown", relation=change["relation"], role=change.get("role"),
                   position=change.get("position"), confirmation=change["confirmation"])


def _actuals(db, patient, rows, products):
    """保存済みの調剤資料・残薬実測・活用だけを照合値に含める。見込み日の調整IDとは結合しない。"""
    stock = defaultdict(list)
    marks, args = in_values(sorted(products))
    for r in db.execute(f"""
        SELECT i.code_system,i.drug_code,i.item_key,i.version,v.version,v.status,
               u.use_id,u.version,u.prescription_id,u.cancelled_at
        FROM pharmacy_residual_items i LEFT JOIN visits v USING(patient_id,visit_id)
        LEFT JOIN pharmacy_residual_uses u USING(patient_id,item_key)
        WHERE i.patient_id=? AND i.drug_code IN ({marks}) ORDER BY i.item_key,u.use_id""", (patient, *args)):
        stock[r[0], r[1]].append(list(r)[2:])
    deliveries = adjustments.delivery_history(db, patient, {r["prescription_id"] for r in rows})
    return stock, deliveries


def _basis(row, source, history, stock, deliveries, courses, day):
    index = row["source_position"] - 1
    saved = history.get(source["prescription_id"], {}).get(row["source_prescription_version"])
    if (not saved or source["version"] != row["source_prescription_version"]
            or index >= len(source["lines"]) or index >= len(saved["lines"])):
        return "source_changed", {}
    line = source["lines"][index]
    if any(dispensing.line_digest({k: v for k, v in item.items() if k != "position"}) != row["source_digest"]
           for item in (line, saved["lines"][index])):
        return "source_changed", {}
    product = followups._product(line)
    if not product:
        return "product_unknown", {}
    name = search_fold(line["drug_name"])
    target = courses[row["prescription_id"]]
    issue, versions = adjustments.delivery_status(deliveries[row["prescription_id"]], product, name)
    actuals = {"stock": stock[product], "deliveries": versions}
    if issue:
        return issue, actuals
    for rx in courses.values():
        if (rx["voided_at"] is not None or rx["prescription_kind"] != "regular"
                or not target["issued_on"] < rx["issued_on"] < day or followups._series(rx) != followups._series(source)):
            continue
        found = [other for other in rx["lines"]
                 if product == followups._product(other) or name == search_fold(other["drug_name"])]
        if found:
            if (len(found) == 1 and not followups._unread(rx) and product == followups._product(found[0])
                    and name == search_fold(found[0]["drug_name"])):
                return "reappeared", actuals
            issue = "product_unknown"
    return issue, actuals


def _reviews(db, patient, day):
    rows = db.execute("""
        SELECT r.* FROM pharmacy_zero_dispense_reviews r
        JOIN pharmacy_prescriptions p USING(patient_id,prescription_id)
        WHERE r.patient_id=? AND r.issued_on=? AND p.void_kind IS NOT 'wrong_patient'
        ORDER BY r.review_id""", (patient, day))
    return {followups._key(dict(row)): dict(row) for row in rows}


def _review_issue(review, answers, source, position):
    """照会の回答・一部反映は同じ元薬が対象のときだけ確認に使う。"""
    if not review or not review["inquiry_id"] or review["action"] == "withdraw":
        return None
    row = answers[review["inquiry_id"]]
    if row["status"] == "withdrawn":
        return None
    if (row["target_voided_at"] is not None or row["reflected_voided_at"] is not None
            or row["content_changed"] or row["target_current_version"] != row["sent_prescription_version"]
            or row["reflected_version"] != row["current_version"]):
        return "answer_changed"
    if row["status"] == "partial":
        lines = [dict(line, ordinal=n, line_key=line["position"]) for n, line in enumerate(source["lines"], 1)]
        scoped, error = residual._resolve_scope(row, lines, has_stored_positions=row["prescription_id"] == source["prescription_id"])
        if error or not any(line["ordinal"] == position for line in scoped or ()):
            return "scope_unknown"
    return None


def _review_inquiry(review, answers):
    if review and review["action"] != "withdraw" and review["inquiry_id"]:
        row = answers[review["inquiry_id"]]
        if row["status"] != "withdrawn":
            return {field: row[field] for field in ("inquiry_id", "version", "status", "answered_at")}


def collect(db, patient, current, *, draft=False):
    """呼出元が権限を検査した一つのスナップショット。草稿で過去の確認を消し込まない。"""
    rows = _adjustments(db, patient, current)
    courses, old = _papers(db, patient, current, rows, draft)
    data = dict(prescriptions=[*courses.values(), *old], adjustments=[], decisions=[], confirmations=[], inquiries=[])
    if not rows:
        return data, {}, {}
    keys = {followups._key(row) for row in rows}
    reviews = {key: r for key, r in _reviews(db, patient, current["issued_on"]).items() if key in keys}
    ids = {r["inquiry_id"] for r in [*rows, *reviews.values()] if r["inquiry_id"]}
    answers = inquiries.for_review(db, patient, ids)
    if ids != answers.keys():
        raise ValueError("missing_inquiry")
    fields = ("patient_id", "inquiry_id", "category", "version", "status", "content_changed",
              "target_voided_at", "reflected_voided_at", "target_wrong_patient", "reflected_wrong_patient",
              "reflected_prescription_id", "reflected_version")
    data["inquiries"] = [{**{k: row[k] for k in fields}, "authorized": True} for row in answers.values()]
    data["decisions"] = list(_decisions(db, patient, courses, current))
    history = impact.audit_batch(db, patient, {key[0]: courses[key[0]]["version"] for key in keys})
    products = {line["drug_code"] for ident in {key[0] for key in keys}
                for line in courses[ident]["lines"] if line.get("drug_code")}
    stock, deliveries = _actuals(db, patient, rows, products)
    facts = {}
    for row in rows:
        key = followups._key(row)
        record = dict(adjustments.evaluation_input(row), authorized=True, reason=row["reason"])
        issue, actuals = _basis(row, courses[key[0]], history, stock, deliveries, courses, current["issued_on"])
        answer = answers.get(row["inquiry_id"])
        if answer and (answer["prescription_id"] != key[0] or answer["sent_prescription_version"] != key[1]
                       or answer["reflected_scope"] != row["inquiry_scope"]):
            issue = "answer_changed"
        issue = issue or _review_issue(reviews.get(key), answers, courses[key[0]], key[2])
        facts[row["adjustment_id"]] = actuals
        record.update(review_issue=issue, review_inquiry=_review_inquiry(reviews.get(key), answers),
                      evidence_revision=payload_hash([row["source_digest"], current["source_key"], actuals]))
        data["adjustments"].append(record)
    if not draft:
        for key, review in reviews.items():
            answer = answers.get(review["inquiry_id"])
            if review["action"] == "confirm" and (not answer or answer["version"] == review["inquiry_version"]):
                data["confirmations"].append(dict(review, authorized=True, revision=json.loads(review["basis_json"])["candidate_revision"]))
    return data, reviews, facts
