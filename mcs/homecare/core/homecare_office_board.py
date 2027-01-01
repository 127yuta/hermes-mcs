"""事業所の状況ボードの読取り（#550）。

今日の訪問の数（予定・実施・取消）・未割当・不在の人数・未確認の申し送りの数を1つに集める。
職員ごとの数字は出さない（評価に使わない）。率・順位・点数は付けない。欠測と0件を区別する——
読めないものは「未取得」として数えない。"""
from __future__ import annotations

import homecare_sheet_issues


def board(db, day):
    visits = {"planned": 0, "done": 0, "cancelled": 0}
    for row in db.execute("SELECT status, count(*) FROM visits WHERE visit_date=? GROUP BY status", (day,)):
        visits[row[0]] = row[1]
    unassigned = db.execute(
        "SELECT count(*) FROM visits WHERE visit_date=? AND staff_id IS NULL AND status='planned'", (day,)).fetchone()[0]
    absent = db.execute(
        "SELECT count(DISTINCT patient_id) FROM patient_absences WHERE started_on<=? AND (ended_on IS NULL OR ended_on>=?)",
        (day, day)).fetchone()[0]
    sheets_open = 0
    try:
        for fac in db.execute("SELECT facility_id FROM facilities"):
            sheets_open += len(homecare_sheet_issues.unconfirmed(db, fac["facility_id"])["items"])
    except Exception:
        sheets_open = None  # 欠測と0件を区別する
    return {"day": day, "visits": visits, "unassigned": unassigned, "absent_patients": absent,
            "sheet_lines_unconfirmed": sheets_open,
            "note": "職員ごとの数字は出しません（評価には使いません）。率・順位・点数は付けません。"
                    "未取得は0件とは区別します。"}
