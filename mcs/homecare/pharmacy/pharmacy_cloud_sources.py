"""クラウド用の入力は台帳の許可した列からだけ読み直す。"""
from mcs_util import positive


def prescription_allowed(db, patient, prescription):
    """A copied row inherits every ancestor's transfer restrictions, even after edits."""
    seen = set()
    while positive(prescription) and prescription not in seen:
        seen.add(prescription)
        row = db.execute("SELECT entry_method,copied_from FROM pharmacy_prescriptions "
                         "WHERE patient_id=? AND prescription_id=?", (patient, prescription)).fetchone()
        if row is None:
            return False
        method, prescription = row
        if method in ("manual", "read"):
            return prescription is None
        if method != "copy":
            return False
    return False


def read(db, patient, target, columns):
    """Only bundled collectors supply column identities. No caller-provided values or SQL."""
    result = {}
    for key, (table, column) in columns.items():
        if (table, column) == ("visit_memos", "body"):
            row = db.execute("SELECT body FROM visit_memos WHERE memo_id=? AND patient_id=?",
                             (target, patient)).fetchone()
        elif table == "pharmacy_visit_records" and column in ("guidance", "consultation", "points"):
            row = db.execute(f"SELECT {column} FROM pharmacy_visit_records WHERE record_id=? AND patient_id=? "
                             "AND status='confirmed'", (target, patient)).fetchone()
        elif (table, column) == ("pharmacy_prescriptions", "issued_on") and prescription_allowed(db, patient, target):
            row = db.execute("SELECT issued_on FROM pharmacy_prescriptions WHERE prescription_id=? AND patient_id=?",
                             (target, patient)).fetchone()
        else:
            raise ValueError("invalid_fields")
        if row is None:
            raise ValueError("not_found")
        result[key] = row[0] or ""
    return result


def memo(db, patient, target):
    return read(db, patient, target, {"memo": ("visit_memos", "body")})


def record_allowed(db, record):
    """会話の下書きを1つでも採用した記録は渡さない。確定時にまとめた依頼の用途で決め、用途の分からない依頼も断る。"""
    return db.execute(
        "SELECT 1 FROM audit_events c,json_each(c.after_json,'$.inference_requests') used "
        "LEFT JOIN audit_events r ON r.event_id=used.value AND r.kind='inference.request' "
        "WHERE c.kind='visit_record.confirm' AND c.entity_id=? "
        "AND json_extract(r.after_json,'$.purpose') IS NOT 'pharmacy.visit_memo' LIMIT 1", (record,)).fetchone() is None


def report(db, patient, target):
    if not record_allowed(db, target):
        raise ValueError("invalid_fields")
    return read(db, patient, target, {k: ("pharmacy_visit_records", k) for k in ("guidance", "consultation", "points")})
