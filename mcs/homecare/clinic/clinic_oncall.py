"""訪問診療の連絡先の候補（#2008）: 主治医・期間中の代医・時間帯の当番を区別して返す。

当番は予定の空きでも訪問の実施者でもない。どの候補もいなければ空で返し、誰かに丸めない。
過去の実績の実施者は訪問の行が持ち、ここでの解決は過去の記録を書き換えない。"""
import datetime

import homecare_duty
import homecare_records as records

_JST = datetime.timezone(datetime.timedelta(hours=9))  # 日本に夏時間はない


def _epoch(stamp):
    """A local ``YYYY-MM-DDTHH:MM`` as epoch seconds; Japan keeps a fixed offset all year."""
    return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M").replace(tzinfo=_JST).timestamp()


def _holder(db, patient_id, role):
    row = db.execute(
        "SELECT a.assignment_id,a.staff_id,a.started_at,a.ended_at,s.name FROM care_team a "
        "JOIN staff s ON s.staff_id=a.staff_id "
        "WHERE a.patient_id=? AND a.role=? AND a.ended_at IS NULL "
        "ORDER BY a.started_at DESC LIMIT 1", (patient_id, role)).fetchone()
    if row is None:
        return None
    return {"staff_id": row["staff_id"], "name": row["name"], "assignment_id": row["assignment_id"]}


def resolve(db, patient_id, at, registry):
    """The contact candidates of one patient at one local stamp, each source in its own slot.

    ``duty`` is the office's time-band duty rows covering the minute (#695), which carry their own
    future spans. ``attending`` and ``deputy`` answer the current holders of the team assignments —
    assignments record only when they truly started and ended, so the resolution never reconstructs
    a past or future holder the ledger does not actually know; a deputy whose period has ended never
    answers, and no one is substituted for a missing holder. The phone is never a personal one.
    """
    if type(patient_id) is not int or not positive_patient(db, patient_id):
        raise ValueError("not_found")
    try:
        _epoch(at)
    except (TypeError, ValueError):
        raise records.InvalidFields(["at"]) from None
    return {"patient_id": patient_id, "at": at,
            "attending": _holder(db, patient_id, "clinic.attending"),
            "deputy": _holder(db, patient_id, "clinic.deputy"),
            "duty": homecare_duty.on_duty(db, at),
            "duty_phone": homecare_duty.phone(db, registry)}


def positive_patient(db, patient_id):
    return bool(db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone())


def now_stamp():
    """The office-local minute of right now in the duty system's own shape."""
    return datetime.datetime.now(_JST).strftime("%Y-%m-%dT%H:%M")
