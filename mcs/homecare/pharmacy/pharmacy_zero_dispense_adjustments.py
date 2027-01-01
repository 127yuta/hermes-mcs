"""残薬のため交付しなかった薬の明示記録を、調整した処方と元の処方行へ結び付けて保存する。"""
from __future__ import annotations

from collections import defaultdict
import sqlite3
import time

import homecare_links
from homecare_records import InvalidFields, get as records_get, page, require_same_version, text_field, unknown_fields
from homecare_store import Conflict, audit, in_values
from mcs_util import positive, search_fold
import pharmacy_dispensing_sources as dispensing_sources
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_adjustments as residual_adjustments
import pharmacy_sources as sources
import pharmacy_read_matches as matches
from pharmacy_zero_dispense_followups import original_read
from pharmacy_change_impact import archived_course, audit_batch, audited_prescriptions
from pharmacy_rx_products import product_key
from pharmacy_staff import require_pharmacist

OUTCOMES = ("not_dispensed", "removed")
# ``not_continue`` は継続しないことの明示であって、未確認や中止の推定ではない。
ROLES = ("continue", "temporary", "bridge", "not_continue")
SCOPES = ("linked",)
VALUE_FIELDS = ("patient_id", "prescription_id", "prescription_version", "source_prescription_id",
                "source_prescription_version", "source_position", "source_digest", "category", "outcome",
                "scope", "role", "reason", "inquiry_id", "inquiry_version")
_IMPLICIT_TARGET = ("patient_id", "prescription_id", "prescription_version")
_IMPLICIT_INQUIRY = ("inquiry_id", "inquiry_version")


def _positive(values, bad, field):
    value = values.get(field)
    if not positive(value):
        bad.append(field)
        return None
    return value


def _active_prescription(db, patient, ident, field):
    rx = prescriptions.prescription(db, ident)
    if rx["patient_id"] != patient:
        raise InvalidFields([field])
    if rx["voided_at"] is not None:
        raise Conflict("prescription_voided")
    return rx


def _series(db, rx):
    return sources.key_of(db, rx), search_fold(rx.get("department") or "")


def _audited_line(db, rx, version, position):
    """保存当時の版だけから表示行を確かめる。監査が一意でなければ近い版で補わない。"""
    editions = audited_prescriptions(db, rx, rx["version"], version=version)
    saved = editions.get(version)
    course = archived_course(saved) if saved else None
    if not course or not positive(position) or position > len(course["lines"]):
        raise InvalidFields(["source_position"])
    line = dict(course["lines"][position - 1])
    comparable = {key: value for key, value in line.items() if key != "position"}
    return course, line, dispensing_sources.line_digest(comparable)


def _within_inquiry_scope(db, source, course, position, inquiry):
    """照会の範囲を、既存の部分反映読取りと同じ規則で元の処方行へ照合する。

    ``pos:`` は保存済みの行番号、記録の ``source_position`` は表示順。両者が混ざると
    欠番のある紙で別行を選ぶため、ここで対応付けた行だけを有効とする。"""
    stored = [row["position"] for row in db.execute(
        "SELECT position FROM pharmacy_prescription_lines WHERE prescription_id=? ORDER BY position",
        (source["prescription_id"],))]
    if len(stored) != len(course["lines"]):
        return False
    rows = [dict(line, ordinal=index, position=stored[index - 1], line_key=stored[index - 1])
            for index, line in enumerate(course["lines"], 1)]
    scoped, error = residual_adjustments._resolve_scope(inquiry, rows, has_stored_positions=True)
    return error is None and any(row.get("ordinal") == position for row in scoped or ())


def _inquiry(db, patient, values, target, bad):
    inquiry_id = values.get("inquiry_id")
    if inquiry_id in (None, ""):
        if values.get("inquiry_version") is not None:
            bad.append("inquiry_version")
        return {"inquiry_id": None, "inquiry_version": None, "inquiry_reflected_version": None, "inquiry_scope": ""}
    if not positive(inquiry_id):
        bad.append("inquiry_id")
        return {"inquiry_id": None, "inquiry_version": None, "inquiry_reflected_version": None, "inquiry_scope": ""}
    row = db.execute("SELECT * FROM pharmacy_inquiries WHERE inquiry_id=?", (inquiry_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    row = dict(row)
    version = values.get("inquiry_version")
    if not positive(version):
        bad.append("inquiry_version")
    else:
        require_same_version(row, version)
    invalid = (
        row["patient_id"] != patient or row["category"] != "residual" or row["status"] not in ("reflected", "partial")
        or row["reflected_prescription_id"] != target["prescription_id"]
        or row["reflected_version"] != target["version"]
    )
    if invalid:
        bad.append("inquiry_id")
    return {"inquiry_id": inquiry_id, "inquiry_version": version,
            "inquiry_reflected_version": row["reflected_version"], "inquiry_scope": row["reflected_scope"],
            "_row": row}


def delivery_history(db, patient, ids):
    """実際に対応付けた交付明細だけを読む。再照合や取消後も以前の確認を復活させない。"""
    deliveries = defaultdict(list)
    limits = {}
    marks, args = in_values(sorted(ids))
    for r in db.execute(f"""
        SELECT v.prescription_id,v.prescription_version,d.read_source_id,d.version,d.state,v.version AS linked_version,
               e.prescription_line_digest,l.position,l.code_type,l.drug_code,l.drug_name,l.line_digest
        FROM pharmacy_dispensing_sources d
        JOIN pharmacy_dispensing_source_versions v ON v.read_source_id=d.read_source_id AND v.state='linked'
        JOIN pharmacy_dispensing_source_pairs e ON e.read_source_id=v.read_source_id AND e.version=v.version
        JOIN pharmacy_dispensing_source_lines l ON l.read_source_id=e.read_source_id AND l.position=e.source_position
        WHERE d.patient_id=? AND v.prescription_id IN ({marks})
        ORDER BY v.prescription_id,d.read_source_id,v.version,l.position,e.prescription_position""", (patient, *args)):
        deliveries[r["prescription_id"]].append(dict(r))
        if r["prescription_line_digest"]:
            ident = r["prescription_id"]
            limits[ident] = max(limits.get(ident, 0), r["prescription_version"])
    # 用量訂正や行の入替え後も、対応付けた当時の版で照合する。行番号の欠番には依存しない。
    history = audit_batch(db, patient, limits)
    for ident, editions in history.items():
        products = {(version, dispensing_sources.line_digest({k: v for k, v in line.items() if k != "position"})):
                    (line.get("code_system"), line.get("drug_code"))
                    for version, rx in editions.items() for line in rx["lines"]}
        for entry in deliveries[ident]:
            entry["paired_product"] = products.get((entry["prescription_version"], entry["prescription_line_digest"]))
    return deliveries


def delivery_status(entries, product, name):
    """手帳の行欠落を非交付の根拠にせず、逆向きの記録は照合へ戻す。"""
    versions, issue = [], None
    for entry in entries:
        code = matches._DRUG_CODES.get(entry["code_type"]), entry["drug_code"]
        linked = entry.get("paired_product") == product
        unknown = entry["prescription_line_digest"] and not entry.get("paired_product")
        if not unknown and not linked and product != code and name != search_fold(entry["drug_name"]):
            continue
        versions.append([entry[k] for k in ("read_source_id", "version", "linked_version",
                                             "position", "line_digest", "prescription_line_digest")])
        if entry["state"] == "linked" and entry["version"] == entry["linked_version"]:
            issue = "delivery_conflict" if linked or code == product else "product_unknown"
        elif entry["state"] == "stale" and entry["version"] == entry["linked_version"] + 1:
            issue = "delivery_changed"
    return issue, versions


def _row(db, adjustment_id):
    row = db.execute("SELECT * FROM pharmacy_zero_dispense_adjustments WHERE adjustment_id=?",
                     (adjustment_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def save_tx(db, values, *, actor, registry, allowed=None):
    """薬剤師が明示した1行分の非交付を、呼び出し元の取引で保存する。

    実測・活用・調剤・受取・服用はここでは更新しない。``values`` の処方版は現在の有効版と一致し、
    元行は同じ版の監査記録から読み取る。版や監査を確かめられない場合は推定で保存しない。"""
    if not db.in_transaction:
        raise RuntimeError("zero-dispense save outside transaction")
    require_pharmacist(db, actor, registry)
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = unknown_fields(values, VALUE_FIELDS)
    patient = _positive(values, bad, "patient_id")
    target_id = _positive(values, bad, "prescription_id")
    source_id = _positive(values, bad, "source_prescription_id")
    target_version = _positive(values, bad, "prescription_version")
    source_version = _positive(values, bad, "source_prescription_version")
    position = _positive(values, bad, "source_position")
    if bad:
        raise InvalidFields(bad)
    records_get(db, "patient", patient)
    homecare_links.require_patient_scope(db, patient, allowed)
    target = _active_prescription(db, patient, target_id, "prescription_id")
    source = _active_prescription(db, patient, source_id, "source_prescription_id")
    require_same_version(target, target_version)
    require_same_version(source, source_version)
    if not original_read(source) or not original_read(target):
        raise InvalidFields(["source_prescription_id"])
    series = _series(db, source)
    if (source_id == target_id or not source["issued_on"] < target["issued_on"]
            or not series[0] or series != _series(db, target)):
        raise InvalidFields(["source_prescription_id"])
    course, line, digest = _audited_line(db, source, source_version, position)
    if position > len(source["lines"]) or digest != dispensing_sources.line_digest(source["lines"][position - 1]):
        raise Conflict("version_conflict")
    if values.get("source_digest") not in (None, "", digest):
        raise InvalidFields(["source_digest"])

    category = values.get("category", "residual")
    outcome = values.get("outcome")
    scope = values.get("scope")
    role = values.get("role")
    for field, value, choices in (("category", category, ("residual",)), ("outcome", outcome, OUTCOMES),
                                  ("scope", scope, SCOPES), ("role", role, ROLES)):
        if value not in choices:
            bad.append(field)
    product = product_key(line.get("code_system"), line.get("drug_code"))
    listed = [other for other in target["lines"]
              if product and product_key(other.get("code_system"), other.get("drug_code")) == product]
    if (not product or (outcome == "removed" and listed) or (outcome == "not_dispensed" and
            (len(listed) != 1 or search_fold(listed[0]["drug_name"]) != search_fold(line["drug_name"])))):
        bad.append("outcome")
    reason = text_field(values, bad, "reason", 200, required=True)
    inquiry = _inquiry(db, patient, values, target, bad)
    inquiry_row = inquiry.pop("_row", None)
    if bad:
        raise InvalidFields(bad)
    if inquiry_row is not None and (
            inquiry_row["prescription_id"] != source_id or inquiry_row["sent_prescription_version"] != source_version
            or not inquiry_row["answered_at"]
            or not _within_inquiry_scope(db, source, course, position, inquiry_row)):
        raise InvalidFields(["inquiry_id"])

    delivery, _ = delivery_status(delivery_history(db, patient, {target_id})[target_id], product,
                                  search_fold(line["drug_name"]))
    if delivery:
        raise Conflict("residual_conflict")

    now = time.time()
    row = (patient, category, target_id, target_version, source_id, source_version, position, digest,
           outcome, scope, role, reason, inquiry["inquiry_id"], inquiry["inquiry_version"],
           inquiry["inquiry_reflected_version"], inquiry["inquiry_scope"], actor, now, now)
    try:
        adjustment_id = db.execute(
            "INSERT INTO pharmacy_zero_dispense_adjustments(patient_id,category,prescription_id,prescription_version,"
            "source_prescription_id,source_prescription_version,source_position,source_digest,outcome,scope,role,"
            "reason,inquiry_id,inquiry_version,inquiry_reflected_version,inquiry_scope,created_by,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row).lastrowid
    except sqlite3.IntegrityError as error:
        if "UNIQUE constraint failed: pharmacy_zero_dispense_adjustments." in str(error):
            raise Conflict("zero_dispense_adjustment_exists") from error
        raise
    created = _row(db, adjustment_id)
    audit(db, actor, "pharmacy.zero-dispense.save", adjustment_id, None, created)
    return created


def cancel_tx(db, adjustment_id, *, expected_version, actor, registry, reason="", allowed=None):
    """明示記録を取消す。行と保存時の根拠は残し、実測や使用量は戻さない。"""
    if not db.in_transaction:
        raise RuntimeError("zero-dispense cancel outside transaction")
    require_pharmacist(db, actor, registry)
    row = _row(db, adjustment_id)
    homecare_links.require_patient_scope(db, row["patient_id"], allowed)
    if row["cancelled_at"] is not None:
        raise Conflict("already_cancelled")
    require_same_version(row, expected_version)
    bad = []
    reason = text_field({"reason": reason}, bad, "reason", 200)
    if bad:
        raise InvalidFields(bad)
    before = dict(row)
    now = time.time()
    db.execute("UPDATE pharmacy_zero_dispense_adjustments SET cancelled_at=?,cancelled_by=?,cancel_reason=?,"
               "version=version+1,updated_at=? WHERE adjustment_id=?", (now, actor, reason, now, adjustment_id))
    after = _row(db, adjustment_id)
    audit(db, actor, "pharmacy.zero-dispense.cancel", adjustment_id, before, after)
    return after


def save_many_tx(db, items, *, patient_id, prescription, actor, registry, allowed=None, inquiry=None):
    """処方または照会反映と同じ取引で、暗黙の対象を補った明示記録を保存する。"""
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > 60 or any(not isinstance(item, dict) for item in items):
        raise InvalidFields(["zero_dispense_adjustments"])
    saved = []
    implicit = dict(zip(_IMPLICIT_TARGET, (patient_id, prescription["prescription_id"], prescription["version"])))
    if inquiry is not None:
        implicit.update(zip(_IMPLICIT_INQUIRY, (inquiry["inquiry_id"], inquiry["version"])))
    for index, item in enumerate(items, 1):
        values = dict(item)
        conflicts = [key for key, value in implicit.items() if key in values and values[key] != value]
        if conflicts:
            raise InvalidFields(conflicts)
        values.update({key: value for key, value in implicit.items() if key not in values})
        try:
            saved.append(save_tx(db, values, actor=actor, registry=registry, allowed=allowed))
        except (Conflict, InvalidFields) as error:
            error.batch_index = index
            raise
    return saved


def _adjustment_rows(db, where, args, limit, offset):
    return [dict(row, valid=bool(row["valid"])) for row in db.execute(f"""
        SELECT a.*, a.cancelled_at IS NULL AND p.version=a.prescription_version AND p.voided_at IS NULL
               AND s.version=a.source_prescription_version AND s.voided_at IS NULL
               AND (a.inquiry_id IS NULL OR (i.version=a.inquiry_version AND i.status IN ('reflected','partial')
                   AND i.prescription_id=s.prescription_id AND i.sent_prescription_version=s.version
                   AND i.reflected_prescription_id=p.prescription_id AND i.reflected_version=p.version
                   AND i.reflected_scope=a.inquiry_scope)) AS valid
        FROM pharmacy_zero_dispense_adjustments a
        JOIN pharmacy_prescriptions p USING(patient_id,prescription_id)
        JOIN pharmacy_prescriptions s ON s.patient_id=a.patient_id AND s.prescription_id=a.source_prescription_id
        LEFT JOIN pharmacy_inquiries i ON i.patient_id=a.patient_id AND i.inquiry_id=a.inquiry_id
        WHERE {where} ORDER BY a.adjustment_id DESC LIMIT ? OFFSET ?""", (*args, limit, offset))]


def saved_non_deliveries(db, rx, lines):
    """明示した非交付だけを、元版の監査と今回版で一意な製品の組に結ぶ。"""
    rows = _adjustment_rows(db, """a.patient_id=? AND a.prescription_id=? AND a.prescription_version=?
        AND a.cancelled_at IS NULL AND a.outcome='not_dispensed' AND a.scope='linked'
        AND p.void_kind IS NOT 'wrong_patient' AND s.void_kind IS NOT 'wrong_patient'""",
                            (rx["patient_id"], rx["prescription_id"], rx["version"]), -1, 0)
    history = audit_batch(db, rx["patient_id"], {r["source_prescription_id"]: r["source_prescription_version"]
                                               for r in rows if r["valid"]})
    result = defaultdict(list)
    if not history:
        return result
    targets = defaultdict(list)
    for line in lines:
        targets[product_key(line["code_system"], line["drug_code"])].append(line)
    for row in rows:
        if not row["valid"]:
            continue
        source = history.get(row["source_prescription_id"], {}).get(row["source_prescription_version"])
        pos = row["source_position"]
        if not source or not positive(pos) or pos > len(source["lines"]):
            continue
        old = {k: v for k, v in source["lines"][pos - 1].items() if k != "position"}
        product = product_key(old.get("code_system"), old.get("drug_code"))
        if (not product or len(targets[product]) != 1 or dispensing_sources.line_digest(old) != row["source_digest"]
                or search_fold(old["drug_name"]) != search_fold(targets[product][0]["drug_name"])):
            continue
        result[targets[product][0]["line_key"]].append({k: row[k] for k in (
            "adjustment_id", "version", "source_prescription_id", "source_prescription_version", "source_position")})
    return result


def listing(db, patient, params):
    """保存済みの明示記録を取消履歴ごと返す。権限範囲の絞り込みは呼び出し元で済んでいる。"""
    where = "a.patient_id=? AND p.void_kind IS NOT 'wrong_patient' AND s.void_kind IS NOT 'wrong_patient'"
    args = [patient]
    if "id" in params:
        where += " AND a.adjustment_id=?"
        args.append(params["id"])
    if "inquiry" in params:
        where += " AND a.inquiry_id=?"
        args.append(params["inquiry"])
    if "prescription" in params:
        rx = params["prescription"]
        where += " AND (a.prescription_id=? OR a.source_prescription_id=? OR i.prescription_id=? OR i.reflected_prescription_id=?)"
        args.extend((rx, rx, rx, rx))

    def fetch(limit, offset):
        return _adjustment_rows(db, where, args, limit, offset)

    return dict(page(fetch, params, size=50), patient_id=patient)


def evaluation_input(row):
    """#1855 の純粋判定へ渡す調整記録の形。取消・継続しない明示も候補を閉じる事実として渡す。"""
    keys = ("patient_id", "adjustment_id", "version", "prescription_id", "prescription_version",
            "source_prescription_id", "source_prescription_version", "source_position", "category",
            "outcome", "scope", "role", "cancelled_at")
    result = {key: row.get(key) for key in keys}
    for key in ("inquiry_id", "inquiry_version"):
        if row.get(key) is not None:
            result[key] = row[key]
    return result
