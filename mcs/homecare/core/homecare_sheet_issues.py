"""施設の申し送り票の版と行（#572）。

票は版つきで、行は対象者・変更のキー・適用時点・版を持つ。訂正は変わった行だけ新しい版で出し直し、
古い版は残る。行ごとの確認は版に結び付き、再発行で版が上がった行は古い版の確認では足りない。
印刷・PDFは配付や施設の確認の事実にならない（この表には印刷の記録を持たない）。"""
from __future__ import annotations

import time

from homecare_fields import InvalidFields


def issue(db, facility_id, lines, *, on_date, actor):
    """票を1回発行する。lines は [{patient_id, change_key, content, applied_on}] の形。
    同じ患者・変更キーの行は、前の版と内容が同じなら版を据え置き、変わっていれば版を1つ上げる。"""
    if not lines:
        raise InvalidFields(["lines"])
    for line in lines:
        if not line.get("patient_id") or not line.get("change_key") or line.get("content") is None:
            raise InvalidFields(["lines"])
    cursor = db.execute("INSERT INTO sheet_issues(facility_id, on_date, at, staff_id) VALUES(?,?,?,?)",
                        (facility_id, on_date, time.time(), actor))
    issue_id = cursor.lastrowid
    out = []
    for line in lines:
        prev = db.execute(
            "SELECT content, version FROM sheet_lines WHERE patient_id=? AND change_key=?"
            " ORDER BY version DESC LIMIT 1", (line["patient_id"], line["change_key"])).fetchone()
        if prev is None:
            version = 1
        elif prev["content"] == line["content"]:
            version = prev["version"]
        else:
            version = prev["version"] + 1
        db.execute("INSERT INTO sheet_lines(sheet_issue_id, patient_id, change_key, content, version, applied_on)"
                   " VALUES(?,?,?,?,?,?)",
                   (issue_id, line["patient_id"], line["change_key"], line["content"], version,
                    line.get("applied_on") or ""))
        out.append({"patient_id": line["patient_id"], "change_key": line["change_key"], "version": version})
    return {"sheet_issue_id": issue_id, "lines": out}


def confirm(db, sheet_line_id, *, actor):
    """行を1つ確認する。一括の確認はしない。"""
    row = db.execute("SELECT sheet_line_id FROM sheet_lines WHERE sheet_line_id=?", (sheet_line_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    cursor = db.execute("INSERT INTO sheet_line_confirmations(sheet_line_id, at, staff_id) VALUES(?,?,?)",
                        (sheet_line_id, time.time(), actor))
    return {"confirmation_id": cursor.lastrowid}


def _confirmed_ids(db, line_ids):
    if not line_ids:
        return set()
    marks = ",".join("?" * len(line_ids))
    return {row[0] for row in db.execute(
        f"SELECT DISTINCT sheet_line_id FROM sheet_line_confirmations WHERE sheet_line_id IN ({marks})",
        tuple(line_ids))}


def of_issue(db, sheet_issue_id):
    """票の1版を読む。各行に版と「この版が確認されたか」を付ける。"""
    rows = db.execute("SELECT * FROM sheet_lines WHERE sheet_issue_id=? ORDER BY sheet_line_id",
                      (sheet_issue_id,)).fetchall()
    if not rows:
        raise ValueError("not_found")
    confirmed = _confirmed_ids(db, [row["sheet_line_id"] for row in rows])
    return {"sheet_issue_id": sheet_issue_id,
            "lines": [{"sheet_line_id": row["sheet_line_id"], "patient_id": row["patient_id"],
                       "change_key": row["change_key"], "content": row["content"],
                       "version": row["version"], "applied_on": row["applied_on"],
                       "confirmed": row["sheet_line_id"] in confirmed} for row in rows],
            "note": "印刷やPDFの出力は配付・確認の事実になりません。配付と施設の確認は別に記録します。"}


def unconfirmed(db, facility_id):
    """最新の版でまだ確認されていない行。再発行で版が上がると、古い版の確認は数えない。"""
    rows = db.execute(
        "SELECT l.* FROM sheet_lines l JOIN sheet_issues i ON i.sheet_issue_id = l.sheet_issue_id"
        " WHERE i.facility_id=?", (facility_id,)).fetchall()
    latest = {}
    for row in rows:
        key = (row["patient_id"], row["change_key"])
        if key not in latest or row["version"] > latest[key]["version"]:
            latest[key] = row
    current = [row for row in latest.values()]
    confirmed = _confirmed_ids(db, [row["sheet_line_id"] for row in current])
    items = [{"sheet_line_id": row["sheet_line_id"], "patient_id": row["patient_id"],
              "change_key": row["change_key"], "version": row["version"]}
             for row in current if row["sheet_line_id"] not in confirmed]
    return {"items": items, "note": "版が上がった行は、古い版の確認では足りません。"}


def diff_versions(db, patient_id, change_key):
    """同じ行の版の並び。訂正のたどりに使う。古い版は消えない。"""
    rows = db.execute(
        "SELECT sheet_line_id, sheet_issue_id, version, content, applied_on FROM sheet_lines"
        " WHERE patient_id=? AND change_key=? ORDER BY version",
        (patient_id, change_key)).fetchall()
    return {"versions": [dict(row) for row in rows]}

def issues_of(db, facility_id):
    """施設の票の一覧（新しい順）。行の数と未確認の数を付ける。"""
    out = []
    for row in db.execute(
            "SELECT * FROM sheet_issues WHERE facility_id=? ORDER BY sheet_issue_id DESC", (facility_id,)):
        lines = db.execute("SELECT sheet_line_id, version, patient_id, change_key FROM sheet_lines"
                           " WHERE sheet_issue_id=?", (row["sheet_issue_id"],)).fetchall()
        confirmed = _confirmed_ids(db, [line["sheet_line_id"] for line in lines])
        out.append({"sheet_issue_id": row["sheet_issue_id"], "on_date": row["on_date"], "at": row["at"],
                    "lines": len(lines), "unconfirmed": sum(1 for line in lines if line["sheet_line_id"] not in confirmed)})
    return {"items": out,
            "note": "印刷やPDFの出力は配付・確認の事実になりません。配付と施設の確認は別に記録します。"}
