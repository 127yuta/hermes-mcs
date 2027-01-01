"""施設ごとの月次の振り返り（#579）。

施設・月ごとに、訪問の数（実施・取消）と申し送り票の行と確認の数を台帳から集める。
確認の率は出さない——分母の取り方で印象が変わるため、件数を並べるだけにする。職員ごとの数は
出さない。MCS の側の返信までの時間は台帳に無いので出さず、無いことを明記する。評価・順位は付けない。"""
from __future__ import annotations


def review(db, facility_id, month):
    """month は 'YYYY-MM'。読取りだけで、評価の計算をしない。"""
    residents = db.execute(
        "SELECT patient_id FROM patient_residencies WHERE facility_id=?"
        " AND started_on<=? AND (ended_on IS NULL OR ended_on>=?)",
        (facility_id, month + "-28", month + "-01")).fetchall()
    pids = [row["patient_id"] for row in residents]
    visits = {"done": 0, "cancelled": 0, "planned": 0}
    if pids:
        marks = ",".join("?" * len(pids))
        for row in db.execute(
                f"SELECT status, count(*) FROM visits WHERE patient_id IN ({marks})"
                " AND visit_date LIKE ? GROUP BY status", tuple(pids) + (month + "-%",)):
            visits[row[0]] = row[1]
    sheets = db.execute(
        "SELECT count(*) FROM sheet_issues WHERE facility_id=? AND on_date LIKE ?", (facility_id, month + "-%")).fetchone()[0]
    confirmed = db.execute(
        "SELECT count(*) FROM sheet_line_confirmations c JOIN sheet_lines l ON l.sheet_line_id=c.sheet_line_id"
        " JOIN sheet_issues i ON i.sheet_issue_id=l.sheet_issue_id WHERE i.facility_id=?",
        (facility_id,)).fetchone()[0]
    lines = db.execute(
        "SELECT count(*) FROM sheet_lines l JOIN sheet_issues i ON i.sheet_issue_id=l.sheet_issue_id"
        " WHERE i.facility_id=? AND i.on_date LIKE ?", (facility_id, month + "-%")).fetchone()[0]
    return {"facility_id": facility_id, "month": month, "residents": len(pids), "visits": visits,
            "sheet_issues": sheets, "sheet_lines": lines, "sheet_confirmations_total": confirmed,
            "note": "件数を並べるだけで、率・順位・評価は付けません。職員ごとの数は出しません。"
                    "変更の連絡に対する施設の確認や返信までの時間は MCS の側の記録で、台帳には無いため出せません。"}
