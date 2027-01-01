"""巡回の中の1人ずつの記録（#570）。

「確認した・変化なし」「要フォロー」「処方提案あり」「不在」を、巡回の子訪問に1つずつ追記で残す。
後で戻って会えた場合は同じ子訪問に経過を足し、不在の履歴を消さない。不在を記録しても訪問の取消・
入院の推定・連絡済みにはならない——取消は既存の明示操作。記録のない入居者は「未記録」のままで、
一括の実施で暗黙に完了しない。"""
from __future__ import annotations

import time

import homecare_store
from homecare_fields import InvalidFields

OUTCOMES = {"confirmed": "確認した・変化なし", "followup": "要フォロー", "proposal": "処方提案あり", "absent": "不在"}


def _visit(db, visit_id):
    row = db.execute("SELECT * FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["round_id"] is None:
        raise InvalidFields(["visit_id"])  # 巡回の子訪問にだけ記録する
    return row


def record(db, visit_id, outcome, *, actor, note=""):
    """子訪問に1つ記録する。同じ子訪問に何度でも経過を残せる。訪問の状態は変えない。"""
    row = _visit(db, visit_id)
    if outcome not in OUTCOMES:
        raise InvalidFields(["outcome"])
    if row["status"] == "cancelled":
        raise homecare_store.Conflict("visit_cancelled")
    cursor = db.execute(
        "INSERT INTO round_outcomes(visit_id, patient_id, outcome, note, at, staff_id) VALUES(?,?,?,?,?,?)",
        (visit_id, row["patient_id"], outcome, str(note or "")[:200], time.time(), actor))
    return {"round_outcome_id": cursor.lastrowid}


def of_round(db, round_id):
    """巡回の記録の一覧: 子訪問ごとに最新の記録と経過の数。記録のない子訪問は「未記録」。"""
    visits = db.execute("SELECT * FROM visits WHERE round_id=? ORDER BY visit_id", (round_id,)).fetchall()
    items = []
    for visit in visits:
        rows = db.execute("SELECT * FROM round_outcomes WHERE visit_id=? ORDER BY at, round_outcome_id",
                          (visit["visit_id"],)).fetchall()
        latest = rows[-1] if rows else None
        items.append({"visit_id": visit["visit_id"], "patient_id": visit["patient_id"],
                      "visit_status": visit["status"],
                      "outcome": latest["outcome"] if latest else None,
                      "outcome_label": OUTCOMES[latest["outcome"]] if latest else "未記録",
                      "entries": len(rows)})
    unrecorded = sum(1 for item in items if item["entries"] == 0)
    return {"round_id": round_id, "items": items, "unrecorded": unrecorded,
            "note": "不在の記録は訪問の取消や入院の推定ではありません。記録のない人は未記録のままです。"}


def trail(db, visit_id):
    """同じ子訪問の経過の並び。消えない。"""
    rows = db.execute("SELECT * FROM round_outcomes WHERE visit_id=? ORDER BY at, round_outcome_id",
                      (visit_id,)).fetchall()
    return {"entries": [{"round_outcome_id": row["round_outcome_id"], "outcome": row["outcome"],
                         "outcome_label": OUTCOMES[row["outcome"]], "note": row["note"], "at": row["at"]}
                        for row in rows]}
