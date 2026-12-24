"""薬歴へ写す要点の文と「薬歴へ写した」の印（#1418・#1417）。

要点の文は、確定した訪問記録の記入のある欄をすべて、欄の名前つきで切り詰めずに並べる（所有者の決定 2026-12-24 の 20-3）。
推論は通さず、記録の値だけで組む。文は出力の記録を書いてから返し、文そのものは台帳に残さない（処方の写しと同じ形）。
印は訪問記録ごとに1つで（同 20-7）、人が押したときだけ付く。写した記録の版と文の digest だけを持ち、外すときは
打ち消しの行を足す。印の後に記録が訂正されると、読取りの changed が真になる。
"""
import hashlib
import time

import homecare_outputs
import homecare_records as records
import pharmacy_records_reports as records_reports
from homecare_store import Conflict, audit
from mcs_util import positive

REPORT = "pharmacy.visit-record.chart-text"


def _record(db, record_id):
    """訪問記録と、その訪問の日・担当・確定した職員の名前。無ければ not_found。"""
    row = db.execute(
        "SELECT r.*,v.visit_date,s.name AS staff_name,c.name AS confirmer_name,p.name AS patient_name "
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
    return row


def chart_text(row):
    """要点の文。患者名・訪問日・薬剤師の後に、記入のある欄を記録の欄の順に「欄名: 値」で並べる。空欄は行ごと出さない。"""
    staff = row["staff_name"] or "担当未定"
    lines = [f"患者名 {row['patient_name']}", f"訪問日 {row['visit_date']}　薬剤師 {staff}"]
    if row["confirmer_name"] and row["confirmer_name"] != row["staff_name"]:
        lines.append(f"確定した薬剤師 {row['confirmer_name']}")
    for field in records_reports.RECORD_FIELDS:
        value = (row[field] or "").strip()
        if field == "leftover" and row["leftover_none"]:
            value = "　".join(filter(None, ("残薬なし", value)))
        if value:
            lines.append(f"{records_reports.LABELS[field]}: {value}")
    return "\n".join(lines)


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
    digest = text_digest(chart_text(row)) if confirmed else None
    mark = _current_mark(db, record_id)
    return {"record_id": row["record_id"], "patient_id": row["patient_id"], "version": row["version"],
            "status": row["status"], "digest": digest, "mark": mark,
            "changed": bool(mark and confirmed and mark["digest"] != digest)}


def copy_text_tx(db, record_id, *, expected_version, expected_digest, actor):
    """確認した版と digest の要点の文を、出力の記録を書いてから返す。記録が書けなければ文は返らない。"""
    if not db.in_transaction:
        raise RuntimeError("copy outside transaction")
    records.require_actor(db, actor)
    row = _confirmed(db, record_id)
    text = chart_text(row)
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
    if text_digest(chart_text(row)) != expected_digest:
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
