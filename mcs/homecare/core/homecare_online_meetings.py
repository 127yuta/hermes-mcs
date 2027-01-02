"""オンラインの面談の記録（#675）。訪問とは別の台帳で、地図・ルートの対象にしない。

- 訪問ではないので訪問の件数・ルート・位置検索には一切入らない
- 会議のリンクや相手先の情報を地図へ渡さない（このモジュールは外部へ渡す道を持たない）
- 同じ患者の同じ時間の対面の訪問との二重予約は提案の段で示す（自動で止めない）
- 取消は行を残したままの印で、実施の記録は訪問の記録と混ぜない"""
from __future__ import annotations

import sqlite3


def record(db, patient_id, day, start_time=None, end_time=None, link=None, note=None, now=0):
    cur = db.execute(
        "INSERT INTO online_meetings(patient_id, day, start_time, end_time, link, note, created_at, updated_at)"
        " VALUES(?,?,?,?,?,?,?,?)", (patient_id, day, start_time, end_time, link, note, now, now))
    db.commit()
    return cur.lastrowid


def cancel(db, meeting_id, now=0):
    db.execute("UPDATE online_meetings SET cancelled=1, version=version+1, updated_at=? WHERE meeting_id=?",
               (now, meeting_id))
    db.commit()


def of_day(db, day, patient_id=None):
    sql = ("SELECT meeting_id, patient_id, day, start_time, end_time, link, note, cancelled, version"
           " FROM online_meetings WHERE day=? AND cancelled=0")
    args = [day]
    if patient_id is not None:
        sql += " AND patient_id=?"
        args.append(patient_id)
    sql += " ORDER BY start_time, meeting_id"
    return [dict(row) for row in db.execute(sql, args)]


def upcoming(db, patient_id, from_day):
    """これからの面談（from_day 以降・取消されていないもの）。読取りだけ。"""
    return [dict(row) for row in db.execute(
        "SELECT meeting_id, patient_id, day, start_time, end_time, link, note, cancelled, version"
        " FROM online_meetings WHERE patient_id=? AND day>=? AND cancelled=0 ORDER BY day, start_time, meeting_id",
        (patient_id, from_day))]


def overlaps(db, day):
    """同じ患者でオンラインと対面の訪問の時間が重なる組（提案の材料。自動では止めない）。"""
    out = []
    for meeting in of_day(db, day):
        if not meeting["start_time"]:
            continue
        for visit in db.execute(
                "SELECT visit_id, start_time FROM visits WHERE visit_date=? AND patient_id=? AND status='planned'",
                (day, meeting["patient_id"])):
            if visit["start_time"] and visit["start_time"] == meeting["start_time"]:
                out.append({"meeting_id": meeting["meeting_id"], "visit_id": visit["visit_id"],
                            "patient_id": meeting["patient_id"],
                            "note": "時間の重なりの候補です。自動では変更しません。"})
    return out


def verify_no_visit_mixing(db, day):
    """オンラインの面談が訪問の集計に入っていないことの検査（読取り専用）。"""
    visits = db.execute("SELECT count(*) FROM visits WHERE visit_date=?", (day,)).fetchone()[0]
    meetings = len(of_day(db, day))
    return {"visits": visits, "online_meetings": meetings,
            "note": "オンラインの面談は訪問ではありません。件数・ルート・位置検索には入りません。"}
