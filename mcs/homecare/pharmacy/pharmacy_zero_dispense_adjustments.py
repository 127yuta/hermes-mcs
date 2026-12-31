"""残薬のため交付しなかった薬の明示記録を、調整した処方と元の処方行へ結び付けて保存する。"""
from __future__ import annotations

import sqlite3
import time

import homecare_links
from homecare_records import InvalidFields, get as records_get, page, require_same_version, text_field, unknown_fields
from homecare_store import Conflict, audit
from mcs_util import positive
import pharmacy_copy
import pharmacy_dispensing_sources as dispensing_sources
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_adjustments as residual_adjustments
import pharmacy_sources as sources
from pharmacy_change_impact import archived_course, audited_prescriptions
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
    return sources.group_key(sources.key_of(db, rx), rx.get("institution"), rx.get("department"))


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


def _scoped_rows(db, source, course, inquiry):
    """照会の範囲を、既存の部分反映読取りと同じ規則で元の処方行へ対応付ける。

    ``pos:`` は保存済みの行番号、記録の ``source_position`` は表示順。両者が混ざると
    欠番のある紙で別行を選ぶため、ここで対応付けた行だけを有効とする。"""
    stored = [row["position"] for row in db.execute(
        "SELECT position FROM pharmacy_prescription_lines WHERE prescription_id=? ORDER BY position",
        (source["prescription_id"],))]
    if len(stored) != len(course["lines"]):
        return [], "line_positions_unavailable"
    rows = [dict(line, ordinal=index, position=stored[index - 1], line_key=stored[index - 1])
            for index, line in enumerate(course["lines"], 1)]
    return residual_adjustments._resolve_scope(inquiry, rows, has_stored_positions=True)


def _within_inquiry_scope(db, source, course, position, inquiry):
    scoped, error = _scoped_rows(db, source, course, inquiry)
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
    if source_id == target_id or not source["issued_on"] < target["issued_on"] or _series(db, source) != _series(db, target):
        raise InvalidFields(["source_prescription_id"])
    course, _, digest = _audited_line(db, source, source_version, position)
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
    reason = text_field(values, bad, "reason", 200, required=True)
    inquiry = _inquiry(db, patient, values, target, bad)
    inquiry_row = inquiry.pop("_row", None)
    if bad:
        raise InvalidFields(bad)
    if inquiry_row is not None and (
            inquiry_row["prescription_id"] not in (None, source_id)
            or not _within_inquiry_scope(db, source, course, position, inquiry_row)):
        raise InvalidFields(["inquiry_id"])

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
    for item in items:
        values = dict(item)
        conflicts = [key for key, value in implicit.items() if key in values and values[key] != value]
        if conflicts:
            raise InvalidFields(conflicts)
        values.update({key: value for key, value in implicit.items() if key not in values})
        saved.append(save_tx(db, values, actor=actor, registry=registry, allowed=allowed))
    return saved


def link_existing_tx(db, *, patient_id, prescription, inquiry, actor):
    """照会反映と同じ取引で、先に処方へ書かれた一致する独立記録へ照会版を結ぶ。

    新しい理由を推定で作らず、元処方・表示位置・反映範囲が照会と一致する有効な記録だけを更新する。"""
    if not db.in_transaction:
        raise RuntimeError("zero-dispense link outside transaction")
    source_id = inquiry.get("prescription_id")
    target_id = inquiry.get("reflected_prescription_id")
    target_version = inquiry.get("reflected_version")
    if (not positive(source_id) or not positive(target_id) or not positive(target_version)
            or target_id != prescription["prescription_id"] or target_version != prescription["version"]):
        return []
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_zero_dispense_adjustments WHERE patient_id=? AND prescription_id=? "
        "AND prescription_version=? AND source_prescription_id=? AND inquiry_id IS NULL AND cancelled_at IS NULL "
        "ORDER BY adjustment_id", (patient_id, target_id, target_version, source_id))]
    linked = []
    for row in rows:
        sent_version = inquiry.get("sent_prescription_version")
        if positive(sent_version) and row["source_prescription_version"] != sent_version:
            continue
        source = prescriptions.prescription(db, source_id)
        try:
            course, _, digest = _audited_line(db, source, row["source_prescription_version"], row["source_position"])
        except (InvalidFields, ValueError):
            continue
        if digest != row["source_digest"] or not _within_inquiry_scope(db, source, course, row["source_position"], inquiry):
            continue
        before = dict(row)
        now = time.time()
        db.execute(
            "UPDATE pharmacy_zero_dispense_adjustments SET inquiry_id=?,inquiry_version=?,"
            "inquiry_reflected_version=?,inquiry_scope=?,version=version+1,updated_at=? WHERE adjustment_id=?",
            (inquiry["inquiry_id"], inquiry["version"], target_version, inquiry.get("reflected_scope") or "",
             now, row["adjustment_id"]))
        after = _row(db, row["adjustment_id"])
        audit(db, actor, "pharmacy.zero-dispense.save", row["adjustment_id"], before, after)
        linked.append(after)
    return linked


def listing(db, patient, params):
    """保存済みの明示記録を取消履歴ごと返す。権限範囲の絞り込みは呼び出し元で済んでいる。"""
    where, args = "a.patient_id=?", [patient]
    if "id" in params:
        where += " AND a.adjustment_id=?"
        args.append(params["id"])
    if "inquiry" in params:
        where += " AND a.inquiry_id=?"
        args.append(params["inquiry"])
    if "prescription" in params:
        rx = params["prescription"]
        where += (" AND (a.prescription_id=? OR a.source_prescription_id=? OR EXISTS ("
                  "SELECT 1 FROM pharmacy_inquiries i WHERE i.inquiry_id=a.inquiry_id "
                  "AND (i.prescription_id=? OR i.reflected_prescription_id=?)))")
        args.extend((rx, rx, rx, rx))
    def fetch(limit, offset):
        return [dict(row) for row in db.execute(
            "SELECT a.* FROM pharmacy_zero_dispense_adjustments a "
            f"WHERE {where} ORDER BY a.adjustment_id DESC LIMIT ? OFFSET ?", (*args, limit, offset))]

    return page(fetch, params, size=50)


def _line_summary(line):
    keys = ("drug_name", "drug_code", "code_system", "line_kind", "usage", "per_day", "timings", "direction",
            "interval_days", "days", "times", "started_on", "ended_on", "route", "administration",
            "daily_quantity", "quantity_unit", "total_quantity", "total_unit", "dose")
    result = {key: line.get(key) for key in keys if line.get(key) not in (None, "")}
    dosage = line.get("dosage")
    if isinstance(dosage, dict):
        result["dosage"] = dosage
    return result


def _prepare_unavailable(reason, base):
    return {**base, "available": False, "reason": reason, "candidates": [], "existing": []}


def prepare(db, patient, params):
    """照会反映の入力欄が保存と同じ規則で結べる元行だけを読み取る。

    回答や範囲から薬を推定して保存対象を広げない。版が変わっていれば競合として返し、
    一意に結べないときは入力候補を空にする。書込みはしない。"""
    bad = []
    inquiry_id = _positive(params, bad, "inquiry")
    inquiry_version = _positive(params, bad, "inquiry_version")
    target_id = _positive(params, bad, "prescription")
    target_version = _positive(params, bad, "prescription_version")
    scope = params.get("reflected_scope") or ""
    if not isinstance(scope, str) or len(scope) > 500:
        bad.append("reflected_scope")
        scope = ""
    if bad:
        raise InvalidFields(bad)
    row = db.execute("SELECT * FROM pharmacy_inquiries WHERE inquiry_id=?", (inquiry_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    inquiry = dict(row)
    require_same_version(inquiry, inquiry_version)
    if inquiry["patient_id"] != patient:
        raise InvalidFields(["inquiry"])
    target = _active_prescription(db, patient, target_id, "prescription")
    require_same_version(target, target_version)
    base = {"patient_id": patient, "inquiry_id": inquiry_id, "inquiry_version": inquiry_version,
            "prescription_id": target_id, "prescription_version": target_version,
            "answer": inquiry.get("answer") or "", "answer_source": inquiry.get("answer_source") or "",
            "target_drug": inquiry.get("target_drug") or "", "reflected_scope": scope}
    if inquiry["category"] != "residual":
        return _prepare_unavailable("not_residual", base)
    if inquiry["status"] != "sent" or inquiry["answered_at"] is None:
        return _prepare_unavailable("not_answered", base)
    source_id = inquiry["prescription_id"]
    if not positive(source_id):
        return _prepare_unavailable("source_unlinked", base)
    source = _active_prescription(db, patient, source_id, "source_prescription_id")
    base.update(source_prescription_id=source_id, source_prescription_version=source["version"],
                source_issued_on=source["issued_on"], source_institution=source.get("institution") or "",
                source_department=source.get("department") or "", source_prescriber=source.get("prescriber") or "")
    if (source_id == target_id or not source["issued_on"] < target["issued_on"]
            or _series(db, source) != _series(db, target)):
        return _prepare_unavailable("series_mismatch", base)
    editions = audited_prescriptions(db, source, source["version"], version=source["version"])
    saved = editions.get(source["version"])
    course = archived_course(saved) if saved else None
    if not course:
        return _prepare_unavailable("source_version_unavailable", base)
    probe = dict(inquiry, reflected_scope=scope.strip(), status="partial" if scope.strip() else "reflected")
    scoped, error = _scoped_rows(db, source, course, probe)
    if error is not None:
        return _prepare_unavailable(error, base)
    if not scoped:
        return _prepare_unavailable("target_unclear", base)

    positions = sorted({row["ordinal"] for row in scoped})
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_zero_dispense_adjustments WHERE patient_id=? AND cancelled_at IS NULL AND ("
        "inquiry_id=? OR (prescription_id=? AND source_prescription_id=? AND source_prescription_version=?)) "
        "ORDER BY adjustment_id", (patient, inquiry_id, target_id, source_id, source["version"]))]
    exact = [row for row in rows if row["prescription_id"] == target_id and
             row["source_prescription_id"] == source_id and row["source_prescription_version"] == source["version"] and
             row["source_position"] in positions]
    linked = [row for row in rows if row["inquiry_id"] == inquiry_id]
    existing = []
    seen = set()
    for item in (*exact, *linked):
        if item["adjustment_id"] not in seen:
            seen.add(item["adjustment_id"])
            existing.append(item)
    candidates = []
    for position in positions:
        line = course["lines"][position - 1]
        comparable = {key: value for key, value in line.items() if key != "position"}
        digest = dispensing_sources.line_digest(comparable)
        try:
            text = pharmacy_copy.line_text(course, position)
        except (KeyError, TypeError, ValueError):
            text = line.get("drug_name") or ""
        candidates.append({"source_position": position, "source_digest": digest, "line_text": text,
                           "line": _line_summary(line)})
    return {**base, "available": True, "reason": None, "candidates": candidates, "existing": existing}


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
