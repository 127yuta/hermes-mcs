"""施設の往診日と入居者の処方日数からの定期処方のカレンダー（#576）。

施設ごとに、次の訪問（巡回）の日・それより前に薬が切れる入居者・期間の分からない入居者を
1つの読取りに並べる。薬が切れる日は服用開始日から数える（#621・#629 の決定。交付日からは数えない）。
日数や服用開始日のない行は「計算できない」として人数に入れ、0日にはしない。同じ人の複数の薬を
人数に重ねない。入院中・外泊中の入居者は別に分ける。台帳の記録からの計算で、投稿の記載と混ぜない。
推定で周期を決めず、次の訪問の日は台帳の予定（巡回）から読む。"""
from __future__ import annotations

from datetime import date, timedelta


def _plus(day, n):
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


def _residents(db, facility_id, today):
    return db.execute(
        "SELECT patient_id, unit_id FROM patient_residencies WHERE facility_id=?"
        " AND started_on<=? AND (ended_on IS NULL OR ended_on>=?)", (facility_id, today, today)).fetchall()


def _medication_end(db, patient_id, today):
    """いちばん早く切れる日と、計算できない行の数。開始日のない行は計算しない。"""
    rows = db.execute(
        "SELECT l.started_on, l.days FROM pharmacy_prescriptions p"
        " JOIN pharmacy_prescription_lines l ON l.prescription_id = p.prescription_id"
        " WHERE p.patient_id=?", (patient_id,)).fetchall()
    ends, unknown = [], 0
    for row in rows:
        if row["started_on"] is None or not row["days"]:
            unknown += 1
            continue
        end = _plus(row["started_on"], int(row["days"]) - 1)
        if end >= today:
            ends.append(end)
    return (min(ends) if ends else None), unknown


def calendar(db, facility_id, *, today):
    """施設の1面。読取りだけで予定を変えない。"""
    residents = _residents(db, facility_id, today)
    rounds = db.execute(
        "SELECT round_date FROM visit_rounds WHERE facility_id=? AND round_date>=? AND status='planned'"
        " ORDER BY round_date LIMIT 1", (facility_id, today)).fetchone()
    next_round = rounds["round_date"] if rounds else None
    absences = {row[0] for row in db.execute(
        "SELECT patient_id FROM patient_absences WHERE started_on<=? AND (ended_on IS NULL OR ended_on>=?)",
        (today, today))}
    items, short, unknown_persons, away = [], [], [], []
    for row in residents:
        pid = row["patient_id"]
        end, unknown_count = _medication_end(db, pid, today)
        entry = {"patient_id": pid, "unit_id": row["unit_id"], "medication_end": end,
                 "unknown_lines": unknown_count}
        if pid in absences:
            away.append(entry)  # 入院中・外泊中は別に分ける
            continue
        if end is None:
            unknown_persons.append(entry)
            continue
        entry["short_before_next"] = bool(next_round) and end < next_round
        items.append(entry)
        if entry["short_before_next"]:
            short.append(entry)
    items.sort(key=lambda item: (item["medication_end"], item["patient_id"]))
    return {"facility_id": facility_id, "today": today, "next_round_date": next_round,
            "residents": len(residents), "items": items,
            "short_before_next": len(short), "unknown_period": len(unknown_persons),
            "away": len(away),
            "note": "台帳の記録からの計算です（投稿の記載とは混ぜません）。日数や開始日のない行は"
                    "計算できないとして人数に入れ、0日にはしません。次の訪問の日は台帳の予定から読み、"
                    "施設の周期の推定ではありません。予定上の服用を実績とはみなしません。"}
