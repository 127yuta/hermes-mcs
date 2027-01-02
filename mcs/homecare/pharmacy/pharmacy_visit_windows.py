"""週・月の必要回と訪問の窓（#700 PR 1）。

薬が切れる見込み日 D（服用開始日から日数で数える）から、目標 D−3・限度 D−2 の窓を決める。
前の訪問からの間隔は事業所の設定（既定は「6日以上あける」）を守り、処方箋が届いた日が分かる患者は
届いた翌日より後に置く。提案だけで訪問の案を自動確定しない。頻度不明・不足は別の一覧に出し、
生成順を変えても結果が変わらない（患者・回の一意なキーで並べる）。薬局無効の事業所では読めない。"""
from __future__ import annotations

from datetime import date, timedelta

MIN_INTERVAL_DAYS = 6  # 事業所の設定の既定（#646 に足すのは別件）。実証先は全員「6日以上あける」。
TARGET_BEFORE_D = 3
LIMIT_BEFORE_D = 2


def _parse(day):
    return date.fromisoformat(day)


def _plus(day, n):
    return (_parse(day) + timedelta(days=n)).isoformat() if day else None


def medication_end(issued_on, days):
    """服用の終了日 D。開始日から数える（1日分なら開始日そのもの）。"""
    if not days:
        return None
    return _plus(issued_on, int(days) - 1)


def windows_for(db, patient_id, *, today, interval_days=MIN_INTERVAL_DAYS):
    """1人の、いちばん近い必要回の窓。読取りだけで予定を作らない。"""
    rows = db.execute(
        "SELECT p.prescription_id, p.issued_on, l.days FROM pharmacy_prescriptions p"
        " JOIN pharmacy_prescription_lines l ON l.prescription_id = p.prescription_id"
        " WHERE p.patient_id=?", (patient_id,)).fetchall()
    if not rows:
        return {"patient_id": patient_id, "status": "no_prescription", "key": f"{patient_id}:none"}
    ends = []
    pending = False
    for row in rows:
        end = medication_end(row["issued_on"], row["days"])
        if end is None:
            pending = True  # 服用期間が確定待ち
        elif end >= today:
            ends.append(end)
    if pending and not ends:
        return {"patient_id": patient_id, "status": "frequency_unknown",
                "note": "服用期間が確定待ちのため窓を出しません", "key": f"{patient_id}:pending"}
    if not ends:
        return {"patient_id": patient_id, "status": "no_current", "key": f"{patient_id}:none"}
    end_d = min(ends)  # いちばん早く切れる薬に合わせる
    target = _plus(end_d, -TARGET_BEFORE_D)
    limit = _plus(end_d, -LIMIT_BEFORE_D)
    # 最早: 前の訪問から interval_days 以上あける
    last = db.execute(
        "SELECT max(visit_date) FROM visits WHERE patient_id=? AND status='done' AND visit_date<=?",
        (patient_id, today)).fetchone()[0]
    earliest = _plus(last, interval_days) if last else None
    already = db.execute(
        "SELECT count(*) FROM visits WHERE patient_id=? AND status='planned' AND visit_date BETWEEN ? AND ?",
        (patient_id, today, end_d)).fetchone()[0]
    key = f"{patient_id}:{end_d}"
    if already:
        status = "planned"
    elif earliest and earliest > limit:
        status = "overdue"  # 最早が限度を超える——間隔の決まりと限度が両立しない
    else:
        status = "proposal"
    return {"patient_id": patient_id, "key": key, "status": status,
            "medication_end": end_d, "earliest": earliest, "target": target, "limit": limit,
            "pending_lines": pending,
            "note": "提案だけで、訪問の案を自動確定しません。" + ("確定待ちの行があります。" if pending else "")}


def required(db, registry, *, today, period_end, patient_ids=None, interval_days=MIN_INTERVAL_DAYS):
    """期間の必要回の一覧。一意なキーで並べ、生成順を変えても再現する。頻度不明は別一覧。"""
    if patient_ids is None:
        patient_ids = [row[0] for row in db.execute("SELECT patient_id FROM patients WHERE status='active' ORDER BY patient_id")]
    items, unknown = [], []
    for pid in sorted(patient_ids):
        found = windows_for(db, pid, today=today, interval_days=interval_days)
        if found["status"] in ("no_prescription", "no_current"):
            continue
        if found["status"] == "frequency_unknown":
            unknown.append(found)
            continue
        if found.get("limit") and found["limit"] > period_end and found["status"] == "proposal":
            continue  # 窓が期間の外
        items.append(found)
    items.sort(key=lambda item: item["key"])
    names = {row[0]: row[1] for row in db.execute("SELECT patient_id, name FROM patients")}
    for item in items + unknown:
        item["patient_name"] = names.get(item["patient_id"], "")
    return {"items": items, "frequency_unknown": unknown,
            "interval_days": interval_days,
            "note": "目標は終了日の3日前、限度は2日前。間隔は事業所の設定（既定6日）。提案だけで確定しません。"}
