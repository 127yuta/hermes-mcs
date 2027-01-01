"""前回非交付で今回行のない薬を、同一の処方群と元行に対して照合し、薬剤師の操作だけを追記する。"""
from collections import defaultdict
from contextlib import nullcontext
import json
import sqlite3
import time

import homecare_links
from homecare_records import InvalidFields, calendar_date, record_id, text_field, unknown_fields
from homecare_store import Conflict, audit, in_values, read_snapshot
from mcs_util import payload_hash, positive, search_fold
import pharmacy_change_impact as impact
import pharmacy_change_reasons as reasons
import pharmacy_dispensing_sources as dispensing
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_adjustments as residual
import pharmacy_zero_dispense_adjustments as adjustments
import pharmacy_sources as sources
from pharmacy_staff import require_pharmacist
import pharmacy_zero_dispense_followups as followups

_IDS = ("patient_id", "prescription_id", "prescription_version", *followups._SOURCE)
_FIELDS = (*_IDS, "revision", "action", "reason", "inquiry_id", "inquiry_version")
_INPUTS = ("prescriptions", "adjustments", "decisions", "confirmations", "inquiries")
_INCOMPLETE = (sqlite3.DatabaseError, KeyError, TypeError, ValueError, IndexError)


def _adjustments(db, patient, current):
    # 別患者と判明した処方の存在は、過去版・調整・照会のどの経路からも返さない。
    active, cancelled = [], defaultdict(list)
    for row in db.execute("""
        SELECT a.*, p.issued_on FROM pharmacy_zero_dispense_adjustments a
        JOIN pharmacy_prescriptions p USING(patient_id,prescription_id)
        JOIN pharmacy_prescriptions s ON s.patient_id=a.patient_id AND s.prescription_id=a.source_prescription_id
        LEFT JOIN pharmacy_rx_sources k ON k.source_id=s.source_id
        WHERE a.patient_id=? AND (p.issued_on<? OR (p.version<>a.prescription_version AND EXISTS (
              SELECT 1 FROM audit_events e
              WHERE e.entity_id=p.prescription_id AND e.kind LIKE 'pharmacy.prescription.%'
                AND CASE WHEN json_valid(e.after_json) THEN
                    json_extract(e.after_json,'$.patient_id')=a.patient_id
                    AND json_extract(e.after_json,'$.prescription_id')=a.prescription_id
                    AND json_extract(e.after_json,'$.version')=a.prescription_version
                    AND json_extract(e.after_json,'$.issued_on')<? END)))
          AND s.void_kind IS NOT 'wrong_patient' AND p.void_kind IS NOT 'wrong_patient'
          AND coalesce(k.merged_into,s.source_id) IS ?
        ORDER BY a.adjustment_id""", (patient, current["issued_on"], current["issued_on"], current["source_key"])):
        if row["cancelled_at"] is None:
            active.append(dict(row))
        else:
            # 他の有効な調整がある元行だけで、追加前の確認や古い画面の照合値に戻らないようにする。
            cancelled[followups._key(dict(row))].append([row["adjustment_id"], row["version"]])
    return active, cancelled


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
               u.use_id,u.version,u.prescription_id,u.cancelled_at,u.drug_system,u.drug_key
        FROM pharmacy_residual_items i LEFT JOIN visits v USING(patient_id,visit_id)
        LEFT JOIN pharmacy_residual_uses u USING(patient_id,item_key)
        WHERE i.patient_id=? AND (i.drug_code IN ({marks}) OR u.drug_key IN ({marks}))
        ORDER BY i.item_key,u.use_id""", (patient, *args, *args)):
        # コードのない実測でも、活用時に特定した製品には使用・取消の両方を反映する。
        measured, used = tuple(r[:2]), tuple(r[-2:])
        if measured[1] in products:
            stock[measured].append(list(r)[2:-2])
        if used != measured and used[1] in products:
            stock[used].append(list(r)[2:])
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


def _review_issue(row, source, position):
    """照会の回答・一部反映は同じ元薬が対象のときだけ確認に使う。"""
    if (row["target_voided_at"] is not None or row["reflected_voided_at"] is not None
            or row["content_changed"] or row["target_current_version"] != row["sent_prescription_version"]
            or row["reflected_version"] != row["current_version"]):
        return "answer_changed"
    if row["status"] in ("partial", "reflected"):
        lines = [dict(line, ordinal=n, line_key=line["position"]) for n, line in enumerate(source["lines"], 1)]
        scoped, error = residual._resolve_scope(row, lines, has_stored_positions=row["prescription_id"] == source["prescription_id"])
        if error or not any(line["ordinal"] == position for line in scoped or ()):
            return "scope_unknown"
    return None


def _review_inquiry(review, answers, source, position):
    if review and review["action"] != "withdraw" and review["inquiry_id"]:
        row = answers[review["inquiry_id"]]
        if row["status"] != "withdrawn" and not (row["target_wrong_patient"] or row["reflected_wrong_patient"]):
            result = {field: row[field] for field in ("inquiry_id", "version", "status", "answered_at")}
            issue = _review_issue(row, source, position)
            if issue:
                result["issue"] = issue
            return result


def _collect(db, patient, current, *, draft=False):
    """呼出元が権限を検査した一つのスナップショット。草稿で過去の確認を消し込まない。"""
    rows, cancelled = _adjustments(db, patient, current)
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
    links = {key: _review_inquiry(r, answers, courses[key[0]], key[2]) for key, r in reviews.items()}
    for row in rows:
        key = followups._key(row)
        record = dict(adjustments.evaluation_input(row), authorized=True, reason=row["reason"])
        issue, actuals = _basis(row, courses[key[0]], history, stock, deliveries, courses, current["issued_on"])
        answer = answers.get(row["inquiry_id"])
        if answer and (answer["prescription_id"] != key[0] or answer["sent_prescription_version"] != key[1]
                       or answer["reflected_scope"] != row["inquiry_scope"]):
            issue = "answer_changed"
        if key in cancelled:
            actuals["cancelled_adjustments"] = cancelled[key]
        facts[row["adjustment_id"]] = actuals
        record.update(review_issue=issue, review_inquiry=links.get(key),
                      evidence_revision=payload_hash([row["source_digest"], current["source_key"], actuals]))
        data["adjustments"].append(record)
    if not draft:
        for key, review in reviews.items():
            answer = answers.get(review["inquiry_id"])
            if review["action"] == "confirm" and (not answer or (
                    links[key] and not links[key].get("issue") and answer["version"] == review["inquiry_version"])):
                data["confirmations"].append(dict(review, authorized=True, revision=json.loads(review["basis_json"])["candidate_revision"]))
    return data, reviews, facts


def inputs(db, patient, draft, *, allowed=None):
    """未保存案の比較用。対象の案は呼出元で加える。実版を要求する確認・照会の保存には使わない。"""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        patient = record_id(patient)
        homecare_links.require_patient_scope(db, patient, allowed)
        if draft.get("patient_id") != patient or not calendar_date(draft.get("issued_on")):
            raise InvalidFields(["patient_id", "issued_on"])
        try:
            source = sources.find(db, draft.get("institution") or "", draft.get("department") or "")
            data, _, _ = _collect(db, patient, dict(draft, source_key=source), draft=True)
            return data
        except _INCOMPLETE:
            return dict.fromkeys(_INPUTS)


def _empty(status, prescription):
    return dict(status=status, current_id=prescription, issue_versions=[], candidates=[], confirmed=[],
                references=[], excluded=[], unresolved=[])


def _snapshot(db, patient, prescription, version):
    row = db.execute("""
        SELECT p.prescription_id,p.version,p.issued_on,p.institution,p.department,p.voided_at,
               coalesce(s.merged_into,p.source_id) AS source_key
        FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s USING(source_id)
        WHERE p.patient_id=? AND p.prescription_id=? AND p.void_kind IS NOT 'wrong_patient'""",
        (patient, prescription)).fetchone()
    if not row:
        raise ValueError("not_found")
    if row["voided_at"] is not None or version is not None and row["version"] != version:
        return _empty("expired", prescription), {}, {}
    try:
        current = dict(row)
        data, reviews, facts = _collect(db, patient, current)
        courses = {r["prescription_id"]: r for r in data["prescriptions"] if "lines" in r}
        # 入口だけが異なる同一発行日の処方群には、共通の版照合値を使う。
        group = min(i for i, rx in courses.items() if rx["issued_on"] == current["issued_on"]
                    and rx["voided_at"] is None and followups._series(rx) == followups._series(current))
        result = followups.evaluate(patient, group, **data, for_display=True)
        if result["status"] != "ok":
            return _empty("failed", prescription), {}, {}
        result["current_id"] = prescription
        result.setdefault("confirmed", [])
        bases = {}
        for candidate in result["candidates"] + result["confirmed"]:
            key = followups._key(candidate)
            review = reviews.get(key)
            candidate["review"] = ({k: review[k] for k in ("review_id", "action", "reason", "created_by", "created_at")}
                                   if review else None)
            bases[key] = dict(candidate_revision=candidate["revision"], issue_versions=result["issue_versions"],
                              evidence=candidate["evidence"], actuals=[facts[e["adjustment_id"]] for e in candidate["evidence"]])
            candidate["revision"] = payload_hash([candidate["revision"], review and review["review_id"], candidate["inquiry"]])
        return result, bases, courses
    except _INCOMPLETE:
        return _empty("failed", prescription), {}, {}


def read(db, patient, prescription, *, version=None, allowed=None):
    """登録済みの対象だけを一括で読む。閲覧・引継ぎで確認済みにはしない。"""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        patient, prescription = record_id(patient), record_id(prescription)
        homecare_links.require_patient_scope(db, patient, allowed)
        return _snapshot(db, patient, prescription, None if version is None else record_id(version))[0]


def _link(db, values, item, courses, result):
    """送信時の処方と対象薬を両方確認する。行のない今回の別薬や名前だけが似た照会に結び付けない。"""
    ident, version = values.get("inquiry_id"), values.get("inquiry_version")
    if not positive(ident) or not positive(version):
        raise InvalidFields(["inquiry_id", "inquiry_version"])
    row = inquiries.for_review(db, values["patient_id"], {ident}).get(ident)
    if not row or row["version"] != version:
        raise Conflict("version_conflict")
    source = courses[item["source_prescription_id"]]
    target = row["prescription_id"]
    drug = search_fold(row["target_drug"])
    if (row["kind"] != "inquiry" or row["category"] != "residual" or row["status"] != "sent"
            or row["target_voided_at"] is not None
            or target not in {source["prescription_id"], *(i for i, _ in result["issue_versions"])}
            or row["sent_prescription_version"] != courses[target]["version"]
            or followups._series(courses[target]) != followups._series(source)
            or drug != search_fold(item["source_info"]["drug_name"])
            or sum(search_fold(line["drug_name"]) == drug for line in source["lines"]) != 1
            or sum(search_fold(c["source_info"]["drug_name"]) == drug for c in
                   result["candidates"] + result["confirmed"]) != 1):
        raise InvalidFields(["inquiry_id"])
    if row["zero_dispense_reviewed"]:
        raise Conflict("version_conflict")
    return row


def save_tx(db, values, *, actor, registry, allowed=None):
    """APIの受付と同じ取引で全根拠を再取得し、対象の操作だけを監査付きで追記する。"""
    if not db.in_transaction:
        raise RuntimeError("zero-dispense review outside transaction")
    require_pharmacist(db, actor, registry)
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = unknown_fields(values, _FIELDS)
    bad.extend(k for k in _IDS if not positive(values.get(k)))
    action = values.get("action")
    if action not in ("inquire", "confirm", "withdraw"):
        bad.append("action")
    if action != "inquire" and ("inquiry_id" in values or "inquiry_version" in values):
        bad.append("inquiry_id")
    reason = text_field(values, bad, "reason", 200, required=action != "inquire")
    if bad:
        raise InvalidFields(bad)
    patient = record_id(values["patient_id"])
    homecare_links.require_patient_scope(db, patient, allowed)
    result, bases, courses = _snapshot(db, patient, record_id(values["prescription_id"]), values["prescription_version"])
    key = followups._key(values)
    item = next((r for r in result["candidates"] + result["confirmed"] if followups._key(r) == key), None)
    if not item or item["revision"] != values.get("revision"):
        error = Conflict("version_conflict")
        if item:
            review = item["review"] if item["state"] != "pending" or (item["review"] or {}).get("action") == "withdraw" else None
            error.fields = ["review" if review else "evidence"]
            if review:
                error.prior_decision = {k: review[k] for k in ("action", "created_by", "created_at", "review_id")}
        else:
            reason = next((r["reason"] for r in result["unresolved"] + result["excluded"]
                           if followups._key(r) == key), None)
            error.fields = [reason or ("prescription_version" if result["status"] == "expired" else "evidence")]
        raise error
    inquiry = item["inquiry"]
    if action == "withdraw":
        if item["state"] == "pending":
            raise Conflict("bad_transition")
    elif action == "inquire":
        if item["state"] != "pending":
            raise Conflict("bad_transition")
        inquiry = _link(db, values, item, courses, result)
    elif item["state"] not in ("pending", "answered"):
        raise Conflict("bad_transition")

    record = {k: values[k] for k in _IDS}
    record.update(issued_on=result["display_context"]["issued_on"], revision=item["revision"],
                  action=action, reason=reason, inquiry_id=inquiry and inquiry["inquiry_id"],
                  inquiry_version=inquiry and inquiry["version"], basis_json=json.dumps(bases[key], ensure_ascii=False),
                  created_by=actor, created_at=time.time())
    record["review_id"] = db.execute("""
        INSERT INTO pharmacy_zero_dispense_reviews(
            patient_id,issued_on,prescription_id,prescription_version,source_prescription_id,
            source_prescription_version,source_position,action,reason,inquiry_id,inquiry_version,
            revision,basis_json,created_by,created_at)
        VALUES (:patient_id,:issued_on,:prescription_id,:prescription_version,:source_prescription_id,
                :source_prescription_version,:source_position,:action,:reason,:inquiry_id,:inquiry_version,
                :revision,:basis_json,:created_by,:created_at)""", record).lastrowid
    record["basis"] = json.loads(record.pop("basis_json"))
    audit(db, actor, "pharmacy.zero-dispense.review", record["review_id"], None, record)
    return record
