"""予定表を渡した事実の記録と「渡した後に予定が変わった相手」の一覧（#707）。

FAX・郵送は「送った」までで、「届いた」「読んだ」とは書かない。追記だけの表で、誤りは打ち消しの行で直す。
備考に患者の病状や薬を書かないよう、画面の促しの文で示す。"""
import time

import homecare_absences
import homecare_records as records
import homecare_recipient_schedules as recipient_schedules
import homecare_store as store
import homecare_visits as visits
from homecare_store import transaction
from mcs_util import positive

METHODS = {"hand": "手渡し", "mail": "郵送", "fax": "FAX", "phone": "電話で伝えた", "board": "掲示"}


FIELDS = ("recipient_type", "recipient_id", "month", "method", "handed_on", "note")


def _clean(values):
    if not isinstance(values, dict) or records.unknown_fields(values, FIELDS):
        raise records.InvalidFields(["values"])
    bad = []
    recipient_type = values.get("recipient_type")
    if recipient_type not in recipient_schedules.FIELDS:
        bad.append("recipient_type")
    recipient_id = values.get("recipient_id")
    if not positive(recipient_id):
        bad.append("recipient_id")
    month = values.get("month")
    if not records.calendar_month(month):
        bad.append("month")
    method = values.get("method")
    if method not in METHODS:
        bad.append("method")
    handed_on = values.get("handed_on")
    # 渡した事実の記録なので、先の日付は受け付けない。日付はサイトの暦（日本時間）で比べる。
    if not records.calendar_date(handed_on) or handed_on > visits.site_today():
        bad.append("handed_on")
    note = records.text_field(values, bad, "note", 200)
    if bad:
        raise records.InvalidFields(bad)
    return {"recipient_type": recipient_type, "recipient_id": recipient_id, "month": month,
            "method": method, "handed_on": handed_on, "note": note}


def _insert_tx(db, row, digest, *, reverses, actor):
    if not db.in_transaction:
        raise RuntimeError("handover write outside transaction")
    records.require_actor(db, actor)
    cursor = db.execute(
        "INSERT INTO schedule_handovers(recipient_type,recipient_id,month,hash,method,handed_on,note,reverses,actor,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (row["recipient_type"], row["recipient_id"], row["month"], digest, row["method"], row["handed_on"],
         row["note"], reverses, actor, time.time()))
    store.audit(db, actor, "handover.record", cursor.lastrowid, None,
                {"recipient_type": row["recipient_type"], "recipient_id": row["recipient_id"], "month": row["month"],
                 "method": row["method"], "reverses": reverses})
    return {"handover_id": cursor.lastrowid, **row, "hash": digest, "reverses": reverses}


def record_tx(db, registry, values, *, actor, expected=None, scope="all"):
    """Record one handover of the recipient's schedule as it stands now: the hash is always the server's summary
    of the current rows, never one the client sends."""
    if not db.in_transaction:
        raise RuntimeError("handover write outside transaction")
    records.require_actor(db, actor)
    row = _clean(values)
    checked = recipient_schedules.preview(db, registry, row["recipient_type"], row["recipient_id"], row["month"],
                                         expected=expected, scope=scope, actor=actor)
    digest = recipient_schedules._hash(checked["schedule"])
    return _insert_tx(db, row, digest, reverses=None, actor=actor)


def record(db, registry, values, *, actor, expected=None, scope="all"):
    with transaction(db):
        return record_tx(db, registry, values, actor=actor, expected=expected, scope=scope)


def reverse_tx(db, handover_id, *, actor, registry=None, expected=None, scope="all"):
    """Correct a mistaken record with a reversal row; the original stays. A record is reversed once, and a
    reversal row itself is never reversed."""
    if not db.in_transaction:
        raise RuntimeError("handover write outside transaction")
    records.require_actor(db, actor)
    row = db.execute("SELECT * FROM schedule_handovers WHERE handover_id=?", (handover_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["reverses"] is not None:
        raise store.Conflict("not_reversible")
    if db.execute("SELECT 1 FROM schedule_handovers WHERE reverses=?", (handover_id,)).fetchone():
        raise store.Conflict("already_reversed")
    if expected is not None:
        recipient_schedules.preview(db, registry, row["recipient_type"], row["recipient_id"], row["month"],
                                    expected=expected, scope=scope, actor=actor)
    reversal = {field: row[field] for field in FIELDS if field != "note"}
    return _insert_tx(db, {**reversal, "note": f"記録 {handover_id} の打ち消し"}, row["hash"],
                      reverses=handover_id, actor=actor)


def reverse(db, handover_id, *, actor, registry=None, expected=None, scope="all"):
    with transaction(db):
        return reverse_tx(db, handover_id, actor=actor, registry=registry, expected=expected, scope=scope)


def _active_handovers(db, month):
    """Handover rows of the month without the reversed ones and the reversal rows themselves."""
    rows = [dict(row) for row in db.execute(
            "SELECT * FROM schedule_handovers WHERE month=? ORDER BY handover_id", (month,))]
    reversed_ids = {row["reverses"] for row in rows if row["reverses"]}
    return [row for row in rows if row["handover_id"] not in reversed_ids and not row["reverses"]]


def changed_after_handover(db, registry, month, *, patients=None):
    """Recipients whose current schedule differs from the version they were last handed.

    Compare the saved summary. Only current row and cancellation counts can be reconstructed.
    Inactive recipients and currently absent patients are left out; expired months are not compared."""
    _, end = records.month_bounds(month)
    today = visits.site_today()
    if end < today:
        return {"changed": [], "unrecorded_count": 0}
    def visible(kind, recipient_id):
        return patients is None or kind != "patient" or recipient_id in patients

    out = []
    handed = {}
    for row in _active_handovers(db, month):
        key = (row["recipient_type"], row["recipient_id"])
        if visible(*key):
            handed[key] = row  # same append order as the preview, even if the clock was adjusted
    absent = homecare_absences.active_on(db, today, [rid for kind, rid in handed if kind == "patient"])
    for (recipient_type, recipient_id), handover in sorted(handed.items()):
        if recipient_type == "patient" and recipient_id in absent:
            continue
        if not recipient_schedules.recipient(db, recipient_type, recipient_id)["active"]:
            continue
        if recipient_type == "organization" and not db.execute(
                "SELECT 1 FROM patient_organizations WHERE organization_id=? AND ended_on IS NULL AND started_on<=? LIMIT 1",
                (recipient_id, today)).fetchone():
            continue
        rows = recipient_schedules.rows(db, registry, recipient_type, recipient_id, month)
        current = recipient_schedules._hash(rows)
        if current == handover["hash"]:
            continue
        # Compare the complete document, but only count the visible visits in the response.
        if patients is not None and recipient_type != "patient":
            rows = recipient_schedules.rows(db, registry, recipient_type, recipient_id, month, patients=patients)
        diffs = _diff_summary(rows)
        out.append({"recipient_type": recipient_type, "recipient_id": recipient_id, "month": month,
                    "method": handover["method"], "handed_on": handover["handed_on"], "differences": diffs})
    # 刷ったが渡した記録がない相手は数だけ。「知らせていない」とは書かない。
    issued = db.execute("SELECT recipient_type,recipient_id,at FROM schedule_output_summaries WHERE month=?", (month,))
    unrecorded = sum(1 for kind, rid, at in issued
                     if visible(kind, rid) and ((kind, rid) not in handed or handed[kind, rid]["created_at"] < at))
    return {"changed": out, "unrecorded_count": unrecorded}


def _diff_summary(rows):
    """The original rows were never stored. Return only counts on the current schedule."""
    diffs = {"cancelled": sum(1 for row in rows if row["cancelled"]),
             "count": len(rows)}
    return diffs
