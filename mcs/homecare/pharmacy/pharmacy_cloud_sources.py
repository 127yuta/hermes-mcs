"""クラウド用の入力は台帳の許可した列からだけ読み直す。"""
import re
import unicodedata

from mcs_util import positive

_SEPARATORS = re.compile(r"[\s\-‐‑‒–—―−ーｰ﹣()（）.・/]+")
_PRIVATE = re.compile(
    r"\d{7,}|(?:\+?81|0)\d{8,}|[0-9〇零一二三四五六七八九十百千]+(?:丁目|番地?|号|室|街区|の\d)"
    r"|\d+[-‐‑‒–—―−ーｰ﹣]\d+|電話|携帯|連絡先|連絡方法|住所|番地|丁目|tel|fax|メール|@"
    r"|暗証|パスワード|鍵|カギ|かぎ|ロック|解錠|施錠|キーボックス|入り方|入室|玄関|裏口|通用口|呼び鈴|インターホン",
    re.IGNORECASE)


def _compact(text):
    return _SEPARATORS.sub("", unicodedata.normalize("NFKC", text).casefold())


def _private_values(db, patient):
    queries = (
        "SELECT phone,keyperson_phone,contact_phone,address,contact_note,access_note FROM patients WHERE patient_id=?",
        "SELECT phone,note FROM patient_keypersons WHERE patient_id=?",
        "SELECT o.phone,o.fax,o.address,o.note,c.phone,c.note,p.note FROM patient_organizations p "
        "JOIN organizations o USING(organization_id) LEFT JOIN organization_contacts c USING(organization_id) "
        "WHERE p.patient_id=?",
        "SELECT f.address,c.phone,c.note FROM patient_residencies r JOIN facilities f USING(facility_id) "
        "LEFT JOIN facility_contacts c USING(facility_id) WHERE r.patient_id=?",
    )
    for query in queries:
        for row in db.execute(query, (patient,)):
            for value in row:
                if value and (token := _compact(value)):
                    yield token


def _check_text(db, patient, value):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))
    compact = _compact(text)
    if (_PRIVATE.search(text) or _PRIVATE.search(compact)
            or any(token in compact for token in _private_values(db, patient))):
        raise ValueError("invalid_fields")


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
        if table != "pharmacy_prescriptions":
            _check_text(db, patient, result[key])
    return result


def memo(db, patient, target):
    return read(db, patient, target, {"memo": ("visit_memos", "body")})


def report(db, patient, target):
    return read(db, patient, target, {k: ("pharmacy_visit_records", k) for k in ("guidance", "consultation", "points")})
