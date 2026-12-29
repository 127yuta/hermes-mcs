"""薬歴へ写す要点の文と「薬歴へ写した」の印（#1418・#1417）。

要点の文は、確定した訪問記録の記入のある欄をすべて、欄の名前つきで切り詰めずに並べる（所有者の決定 2026-12-24 の 20-3）。
推論は通さず、記録の値だけで組む。文は出力の記録を書いてから返し、文そのものは台帳に残さない（処方の写しと同じ形）。
印は訪問記録ごとに1つで（同 20-7）、人が押したときだけ付く。写した記録の版と文の digest だけを持ち、外すときは
打ち消しの行を足す。今の印は打ち消していない印のうち最後のもので、最後の印を打ち消すと、その前の印が今の印に戻る。
読取りは、確認の画面に出す項目（患者名・訪問日・担当・記入のある欄）を、文の digest と同じ読取りで返す。印の後に
記録が訂正されると corrected、患者名・訪問日・担当の名前など文だけが変わると text_changed が真になる。
"""
import hashlib
import time

import homecare_outputs
import homecare_records as records
import pharmacy_records_reports as records_reports
from pharmacy_hearing_evidence import require_record_current
from pharmacy_staff import PHARMACIST
from homecare_store import Conflict, audit
from mcs_util import positive

REPORT = "pharmacy.visit-record.chart-text"


def _record(db, record_id):
    """訪問記録と、その訪問の日・担当・確定した職員の名前。無ければ not_found。"""
    row = db.execute(
        "SELECT r.*,v.visit_date,v.staff_id AS visit_staff_id,s.name AS staff_name,c.name AS confirmer_name,"
        "p.name AS patient_name "
        "FROM pharmacy_visit_records r JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=r.patient_id "
        "JOIN patients p ON p.patient_id=r.patient_id LEFT JOIN staff s ON s.staff_id=v.staff_id "
        "LEFT JOIN staff c ON c.staff_id=r.confirmed_by WHERE r.record_id=?",
        (record_id,)).fetchone() if positive(record_id) else None
    if row is None:
        raise ValueError("not_found")
    return row


def _confirmed(db, record_id):
    row = _record(db, record_id)
    if row["status"] != "confirmed":
        raise Conflict("not_confirmed")
    require_record_current(db, row)
    return row


def chart_items(db, row):
    """確認の画面と要点の文に共通の項目。見出し（患者名・訪問日・担当、別の人が確定したときは確定した薬剤師）と、
    記入のある欄を記録の欄の順に (名前, 値) で返す。空欄と未選択は出さない。選択の欄は表示名で返す。

    訪問の担当は、今の台帳で薬剤師の資格を確かめられたときだけ「薬剤師」と書き、ほかは「担当」と書く（配薬のみの
    訪問は事務の職員も担当できる）。確定は薬剤師だけが行うので、確定した人は「確定した薬剤師」の行に書く。"""
    staff = row["visit_staff_id"]
    role = "薬剤師" if staff is not None and PHARMACIST in records.qualifications(db, staff) else "担当"
    header = [("患者名", row["patient_name"]), ("訪問日", row["visit_date"]), (role, row["staff_name"] or "担当未定")]
    if row["confirmer_name"] and not (role == "薬剤師" and row["confirmed_by"] == staff):
        header.append(("確定した薬剤師", row["confirmer_name"]))
    fields = []
    for field in records_reports.RECORD_FIELDS:
        value = (row[field] or "").strip()
        # 選択の欄は、内部の符号でなく記録の画面と同じ表示名で書く。未選択は空欄と同じく出さない。
        choices = records_reports.RECORD_CHOICES.get(field)
        if choices and value:
            value = choices[value]
        if field == "leftover" and row["leftover_none"]:
            value = "　".join(filter(None, ("残薬なし", value)))
        if value:
            fields.append((records_reports.LABELS[field], value))
    return header, fields


def chart_text(header, fields):
    """要点の文。1行目に患者名、2行目に訪問日と担当、続けて確定した薬剤師、記入のある欄を「欄名: 値」で並べる。"""
    (_, patient), (_, day), (role, staff), *rest = header
    lines = [f"患者名 {patient}", f"訪問日 {day}　{role} {staff}", *(f"{label} {value}" for label, value in rest)]
    return "\n".join([*lines, *(f"{label}: {value}" for label, value in fields)])


def text_digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _marks(db, record_id):
    """訪問記録の印の行（古い順）に、打ち消されたか（reversed）を足したもの。"""
    return [{**dict(row), "reversed": bool(row["reversed"])} for row in db.execute(
        "SELECT c.*,EXISTS(SELECT 1 FROM pharmacy_chart_copies r WHERE r.reverses=c.copy_id) AS reversed "
        "FROM pharmacy_chart_copies c WHERE c.record_id=? ORDER BY c.copy_id", (record_id,))]


def _current_mark(db, record_id):
    """今の印。打ち消していない印のうち最後のもの。無ければ None。"""
    live = [mark for mark in _marks(db, record_id) if mark["reverses"] is None and not mark["reversed"]]
    return live[-1] if live else None


def state(db, record_id):
    """訪問記録1件の写しの状態。文は返さず、版・digest・今の印だけを返す。印の後に文が変われば changed が真。"""
    row = _record(db, record_id)
    confirmed = row["status"] == "confirmed"
    header, fields = chart_items(db, row) if confirmed else ((), ())
    digest = text_digest(chart_text(header, fields)) if confirmed else None
    mark = _current_mark(db, record_id)
    corrected = bool(mark and confirmed and mark["record_version"] != row["version"])
    text_changed = bool(mark and confirmed and mark["digest"] != digest)
    return {"record_id": row["record_id"], "patient_id": row["patient_id"], "version": row["version"],
            "status": row["status"], "digest": digest, "mark": mark,
            "review": {"header": [list(item) for item in header], "fields": [list(item) for item in fields]} if confirmed
            else None,
            "corrected": corrected, "text_changed": text_changed, "changed": corrected or text_changed}


def copy_text_tx(db, record_id, *, expected_version, expected_digest, actor):
    """確認した版と digest の要点の文を、出力の記録を書いてから返す。記録が書けなければ文は返らない。"""
    if not db.in_transaction:
        raise RuntimeError("copy outside transaction")
    records.require_actor(db, actor)
    row = _confirmed(db, record_id)
    text = chart_text(*chart_items(db, row))
    records.require_same_version(row, expected_version)
    if text_digest(text) != expected_digest:
        raise Conflict("version_conflict")
    # 出力の記録には患者・訪問記録・版だけを入れ、文は入れない。写しは印刷に近い出力として print で記録する。
    homecare_outputs.record_output(db, actor, REPORT, {"patient_id": row["patient_id"], "record_id": record_id,
                                                       "version": row["version"]}, "print", "chart", len(text.splitlines()))
    return {"record_id": record_id, "version": row["version"], "digest": expected_digest, "text": text}


def mark_tx(db, record_id, *, expected_version, expected_digest, actor):
    """「薬歴へ写した」の印を付ける。同じ版と文の印が今あれば、足さずにそれを返す。"""
    if not db.in_transaction:
        raise RuntimeError("mark outside transaction")
    records.require_actor(db, actor)
    row = _confirmed(db, record_id)
    records.require_same_version(row, expected_version)
    # 写したときの digest を受け取る。写した後に文が変わっていれば、写し直しを求める。
    if text_digest(chart_text(*chart_items(db, row))) != expected_digest:
        raise Conflict("version_conflict")
    held = _current_mark(db, record_id)
    if held and (held["record_version"], held["digest"]) == (expected_version, expected_digest):
        return held
    copy_id = db.execute(
        "INSERT INTO pharmacy_chart_copies(record_id,patient_id,record_version,digest,actor_staff_id,created_at) "
        "VALUES(?,?,?,?,?,?)", (record_id, row["patient_id"], expected_version, expected_digest, actor, time.time())).lastrowid
    audit(db, actor, "pharmacy.chart-copy.mark", record_id, None, {"copy_id": copy_id, "version": expected_version})
    return next(mark for mark in _marks(db, record_id) if mark["copy_id"] == copy_id)


def reverse_tx(db, copy_id, *, actor):
    """誤って付けた印を打ち消す行を足す。元の行は残る。打ち消しは1回だけで、打ち消しの行は打ち消せない。"""
    if not db.in_transaction:
        raise RuntimeError("reverse outside transaction")
    records.require_actor(db, actor)
    found = db.execute("SELECT record_id FROM pharmacy_chart_copies WHERE copy_id=?",
                       (copy_id,)).fetchone() if positive(copy_id) else None
    if found is None:
        raise ValueError("not_found")
    held = next(mark for mark in _marks(db, found["record_id"]) if mark["copy_id"] == copy_id)
    if held["reverses"] is not None:
        raise Conflict("not_reversible")
    if held["reversed"]:
        raise Conflict("already_reversed")
    reversal = db.execute(
        "INSERT INTO pharmacy_chart_copies(record_id,patient_id,record_version,digest,reverses,actor_staff_id,created_at) "
        "VALUES(?,?,?,?,?,?,?)", (held["record_id"], held["patient_id"], held["record_version"], held["digest"], copy_id,
                                  actor, time.time())).lastrowid
    audit(db, actor, "pharmacy.chart-copy.reverse", held["record_id"], None, {"copy_id": copy_id, "reversal": reversal})
    return next(mark for mark in _marks(db, held["record_id"]) if mark["copy_id"] == reversal)
