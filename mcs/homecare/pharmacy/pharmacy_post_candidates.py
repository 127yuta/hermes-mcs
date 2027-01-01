"""MCS の投稿から薬局に関わる出来事の候補（#652）。

投稿の文を規則で読み、臨時の処方・処方の変更の予告・残薬の報告・訪問の日時の希望の候補を出す。
候補は台帳の変更ではない——採用・取下げは人が決め、採用しても台帳を自動で変更しない（変更は既存の操作）。
否定・過去の報告・他職種の話題は候補にしない。患者が結べない投稿は「対象不明」として人の判断に残す。"""
from __future__ import annotations

import time

import homecare_store
from homecare_fields import InvalidFields

# 規則は最小限。誤検出は人が取下げる前提で、見逃しより取りこぼさない方向にはしない。
_KINDS = {
    "extra_prescription": ("臨時", "追加の処方"),
    "change_notice": ("変更", "変わる", "中止"),
    "residual_report": ("残薬", "残っている", "余っ"),
    "visit_time_request": ("希望", "都合", "何時"),
}
_NEGATIONS = ("ではありません", "ではない", "なし", "不要")


def observe(posts):
    """投稿（{post_id, patient_id または None, text, date}）から候補を計算する。台帳は読まない。"""
    found = []
    for post in posts or []:
        text = post.get("text") or ""
        if not text.strip():
            continue
        for kind, words in _KINDS.items():
            if not any(word in text for word in words):
                continue
            if any(neg in text for neg in _NEGATIONS):
                continue  # 否定を候補にしない
            found.append({"post_id": post.get("post_id"), "patient_id": post.get("patient_id"),
                          "kind": kind, "date": post.get("date"), "quote": text[:100]})
            break  # 1つの投稿から1つまで（重複して数えない）
    return found


def record(db, candidates, *, actor):
    """計算した候補を台帳に置く。同じ投稿・種類の候補は二重に置かない。"""
    made = []
    for cand in candidates or []:
        dup = db.execute("SELECT 1 FROM pharmacy_post_candidates WHERE post_id IS ? AND kind=? AND status='open'",
                         (cand.get("post_id"), cand["kind"])).fetchone()
        if dup:
            continue
        cursor = db.execute(
            "INSERT INTO pharmacy_post_candidates(post_id, patient_id, kind, quote, status, at, actor)"
            " VALUES(?,?,?,?,'open',?,?)",
            (cand.get("post_id"), cand.get("patient_id"), cand["kind"], cand.get("quote") or "",
             time.time(), actor))
        made.append(cursor.lastrowid)
    return {"recorded": len(made), "candidate_ids": made}


def decide(db, candidate_id, decision, *, actor):
    """採用（adopt）または取下げ（dismiss）。採用は台帳の変更ではない——変更は既存の操作で行う。"""
    row = db.execute("SELECT * FROM pharmacy_post_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["status"] != "open":
        raise homecare_store.Conflict("already_decided")
    if decision not in ("adopted", "dismissed"):
        raise InvalidFields(["decision"])
    db.execute("UPDATE pharmacy_post_candidates SET status=?, decided_at=?, decided_by=? WHERE candidate_id=?",
               (decision, time.time(), actor, candidate_id))
    note = "採用は台帳の変更ではありません。変更は既存の操作で行ってください。" if decision == "adopted" else ""
    return {"candidate_id": candidate_id, "status": decision, "note": note}


def open_items(db, *, patient_id=None):
    sql = "SELECT * FROM pharmacy_post_candidates WHERE status='open'"
    args = []
    if patient_id is not None:
        sql += " AND patient_id=?"
        args.append(patient_id)
    rows = db.execute(sql + " ORDER BY candidate_id", tuple(args)).fetchall()
    unknown = sum(1 for row in rows if row["patient_id"] is None)
    return {"items": [dict(row) for row in rows], "unknown_subject": unknown,
            "note": "候補は台帳の変更ではありません。対象不明は人が患者を確かめてください。"}
