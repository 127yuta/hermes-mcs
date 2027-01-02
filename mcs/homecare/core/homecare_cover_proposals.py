"""急な欠勤のときの振り直しの案（#701）。

欠勤した職員の予定済みの訪問を抽出し、「担当だけ変更できる」「時刻の相談が必要」「代わりが見つからない」
に分けて提示する。提案は読取りだけ——元の予定・連絡履歴を変更しない。実施済み・取消済みは保護し、
同行だけの欠勤では主担当を維持する（主担当や本人への連絡を自動で変えない）。移動不能を黙って
取消さず、未割当は未割当のまま残す。"""
from __future__ import annotations

# 資格の照合は「訪問を引き受けるには欠勤者と同じ資格の1つが要る」という最小の決まり。
# 職種ごとの厳密な要件は #699/#1159 の確定の側で扱う（正直な注記）。

def _overlaps(a_start, b_start):
    """時刻のある訪問どうしは、同じ時刻なら重なるとみなす（所要は種類で違うため最小の決まり）。"""
    return a_start is not None and a_start == b_start


def proposals(db, absent_staff_id, day, *, qualifications_of=None):
    """欠勤する職員の、その日の予定の振り直しの案。読取りだけで何も変更しない。"""
    primary = db.execute(
        "SELECT * FROM visits WHERE staff_id=? AND visit_date=? AND status='planned' ORDER BY start_time, visit_id",
        (absent_staff_id, day)).fetchall()
    companions = db.execute(
        "SELECT v.* FROM visits v JOIN visit_staff vs ON vs.visit_id = v.visit_id"
        " WHERE vs.staff_id=? AND v.visit_date=? AND v.status='planned' AND v.staff_id IS NOT ?",
        (absent_staff_id, day, absent_staff_id)).fetchall()
    staff_rows = db.execute("SELECT * FROM staff WHERE active=1 AND staff_id IS NOT ?",
                            (absent_staff_id,)).fetchall() if _has_active(db) else \
        db.execute("SELECT * FROM staff WHERE staff_id IS NOT ?", (absent_staff_id,)).fetchall()
    quals = {}
    for row in staff_rows:
        quals[row["staff_id"]] = {r[0] for r in db.execute(
            "SELECT code FROM staff_qualifications WHERE staff_id=?", (row["staff_id"],))}
    absent_quals = {r[0] for r in db.execute(
        "SELECT code FROM staff_qualifications WHERE staff_id=?", (absent_staff_id,))}
    items = []
    for visit in primary:
        candidates = []
        for row in staff_rows:
            if absent_quals and not (quals.get(row["staff_id"]) & absent_quals):
                continue  # 資格のない職員は候補にしない
            clash = db.execute(
                "SELECT 1 FROM visits WHERE staff_id=? AND visit_date=? AND status='planned'"
                " AND start_time IS ?", (row["staff_id"], day, visit["start_time"])).fetchone()
            if not clash:
                candidates.append(row["staff_id"])
        qualified = [row["staff_id"] for row in staff_rows
                     if not absent_quals or (quals.get(row["staff_id"]) & absent_quals)]
        if candidates:
            cls, why = "staff_only", "担当だけ変えれば入れます"
        elif not qualified:
            cls, why = "unassigned", "資格のある代わりの職員がいません"
        else:
            cls, why = "time_consult", "同じ時刻に入れる職員がいないため、時刻の相談が要ります"
        items.append({"visit_id": visit["visit_id"], "patient_id": visit["patient_id"],
                      "kind": visit["kind"], "start_time": visit["start_time"],
                      "class": cls, "reason": why, "candidates": candidates if cls == "staff_only" else []})
    companion_only = [{"visit_id": row["visit_id"], "patient_id": row["patient_id"]} for row in companions]
    counts = {"staff_only": sum(1 for i in items if i["class"] == "staff_only"),
              "time_consult": sum(1 for i in items if i["class"] == "time_consult"),
              "unassigned": sum(1 for i in items if i["class"] == "unassigned")}
    names = {row[0]: row[1] for row in db.execute("SELECT patient_id, name FROM patients")}
    for item in items:
        item["patient_name"] = names.get(item["patient_id"], "")
    return {"staff_id": absent_staff_id, "day": day, "items": items, "counts": counts,
            "total": len(items), "companion_only": companion_only,
            "note": "提案だけで元の予定・連絡履歴は変わりません。同行だけの欠勤では主担当を維持します。"
                    "実施済み・取消済みは対象外です。資格の照合は最小の決まりで、確定は人が行います。"}


def _has_active(db):
    cols = [row[1] for row in db.execute("PRAGMA table_info(staff)")]
    return "active" in cols
