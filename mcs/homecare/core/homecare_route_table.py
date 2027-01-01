"""地図なしで読めるルート表（#648）。

職員ごと・日ごとに、予定の時刻順で訪問を並べ、実際の開始・終了（記録がなければ「未記録」）と
状態を示す。時刻のない訪問と、担当の決まっていない（未割当の）訪問は別の段に出す——
時刻の順に並べられないものを推定で並べない。読取りだけで、位置の推定・地図・通信を使わない。"""
from __future__ import annotations


def _row(visit):
    return {"visit_id": visit["visit_id"], "patient_id": visit["patient_id"],
            "staff_id": visit["staff_id"], "kind": visit["kind"],
            "start_time": visit["start_time"], "status": visit["status"],
            "actual_start_time": visit["actual_start_time"],
            "actual_end_time": visit["actual_end_time"],
            "time_recorded": bool(visit["actual_start_time"])}


def day(db, day, *, staff_id=None):
    """1日のルート表。時刻のある訪問は時刻順、時刻のない訪問と未割当は別の段。"""
    sql = "SELECT * FROM visits WHERE visit_date=?"
    args = [day]
    if staff_id is not None:
        sql += " AND staff_id=?"
        args.append(staff_id)
    rows = db.execute(sql + " ORDER BY start_time, visit_id", tuple(args)).fetchall()
    timed, untimed, unassigned = [], [], []
    for visit in rows:
        if visit["staff_id"] is None:
            unassigned.append(_row(visit))
        elif visit["start_time"] is None:
            untimed.append(_row(visit))
        else:
            timed.append(_row(visit))
    unrecorded = sum(1 for row in timed if row["status"] == "done" and not row["time_recorded"])
    return {"day": day, "timed": timed, "untimed": untimed, "unassigned": unassigned,
            "done_without_times": unrecorded,
            "note": "実際の開始・終了は記録されたときだけ示し、未記録は推定しません。"
                    "時刻のない訪問と未割当は別の段です。車着・帰着の記録はこの表では推定しません。"}
