"""複数の職員への割当の案（#699 PR 1 の最小の決まり）。

予定の訪問を、制約を確かめながら職員へ割り当てる案を返す。読取りだけで予定を変更しない。
決定的（同じ条件では同じ結果）で、入らない理由は区分して返し、原因を推測しない。
最小の決まり（正直な注記）: 資格は訪問の種類の職種の資格を1つ持つこと、時刻の重なりは同じ時刻、
勤務は勤務表の行がある日だけ見る（行がなければ勤務扱い）、件数の上限は引数で渡す。
担当の優先・固定・同行・施設の親子の不可分・移動時間は、この最小の決まりでは扱わない。"""
from __future__ import annotations

CAPACITY_DEFAULT = 8


def _working(db, staff_id, day):
    rows = db.execute("SELECT kind FROM staff_shifts WHERE staff_id=? AND shift_date=?", (staff_id, day)).fetchall()
    if not rows:
        day_rows = db.execute("SELECT count(*) FROM staff_shifts WHERE shift_date=?", (day,)).fetchone()[0]
        if day_rows == 0:
            return True  # その日の勤務表がなければ勤務扱い（最小の決まり）
        return False  # 勤務表がある日で行がない職員は休み
    kinds = {row["kind"] for row in rows}
    off = db.execute("SELECT count(*) FROM shift_kinds WHERE code IN (%s) AND on_visit=0"
                     % ",".join("?" * len(kinds)), tuple(kinds)).fetchone()[0]
    return off < len(kinds)  # 全部が非稼働の種類なら休み


def _module_of(kind):
    return kind.split(".", 1)[0] if "." in kind else ""


def proposals(db, registry, day, *, capacity=CAPACITY_DEFAULT, visit_ids=None):
    """その日の予定の割当の案。確定せず、訪問IDの重複割当なし、未配置は理由つきで残す。"""
    sql = "SELECT * FROM visits WHERE visit_date=? AND status='planned'"
    args = [day]
    if visit_ids:
        sql += " AND visit_id IN (%s)" % ",".join("?" * len(visit_ids))
        args.extend(visit_ids)
    rows = db.execute(sql + " ORDER BY start_time IS NULL, start_time, visit_id", tuple(args)).fetchall()
    staff_rows = db.execute("SELECT staff_id FROM staff WHERE active=1 ORDER BY staff_id").fetchall()
    quals = {row["staff_id"]: {r[0] for r in db.execute(
        "SELECT code FROM staff_qualifications WHERE staff_id=?", (row["staff_id"],))} for row in staff_rows}
    working = {row["staff_id"]: _working(db, row["staff_id"], day) for row in staff_rows}
    load = {}
    for row in db.execute("SELECT staff_id, count(*) FROM visits WHERE visit_date=? AND status='planned'"
                          " AND staff_id IS NOT NULL GROUP BY staff_id", (day,)):
        load[row[0]] = row[1]
    taken = {}  # (staff, time) already used in this proposal or existing
    for row in db.execute("SELECT staff_id, start_time FROM visits WHERE visit_date=? AND status='planned'"
                          " AND staff_id IS NOT NULL AND start_time IS NOT NULL", (day,)):
        taken[(row[0], row[1])] = True
    items = []
    for visit in rows:
        if visit["staff_id"] is not None:
            items.append({"visit_id": visit["visit_id"], "state": "already",
                          "staff_id": visit["staff_id"], "reason": "担当が決まっています"})
            continue
        module = _module_of(visit["kind"])
        reasons = {}
        for row in staff_rows:
            sid = row["staff_id"]
            if not working[sid]:
                reasons[sid] = "未勤務"
                continue
            if module and not any(q.startswith(module + ".") for q in quals[sid]):
                reasons[sid] = "無資格"
                continue
            if visit["start_time"] is not None and taken.get((sid, visit["start_time"])):
                reasons[sid] = "重複"
                continue
            if load.get(sid, 0) >= capacity:
                reasons[sid] = "時間不足"
                continue
            reasons[sid] = None
        free = [sid for sid, why in reasons.items() if why is None]
        if free:
            chosen = free[0]  # 決定的: 職員番号の順
            taken[(chosen, visit["start_time"])] = True
            load[chosen] = load.get(chosen, 0) + 1
            items.append({"visit_id": visit["visit_id"], "state": "proposal", "staff_id": chosen,
                          "reason": "制約を確かめた職員の先頭です",
                          "rejected": {str(sid): why for sid, why in reasons.items() if why}})
        else:
            items.append({"visit_id": visit["visit_id"], "state": "unassigned",
                          "reason": "入れられる職員がいません",
                          "rejected": {str(sid): why for sid, why in reasons.items() if why}})
    unassigned = sum(1 for item in items if item["state"] == "unassigned")
    staff_names = {row[0]: row[1] for row in db.execute("SELECT staff_id, name FROM staff")}
    patient_names = {row[0]: row[1] for row in db.execute("SELECT patient_id, name FROM patients")}
    visit_rows = {row["visit_id"]: row for row in rows}
    for item in items:
        visit = visit_rows.get(item["visit_id"])
        if visit is not None:
            item["patient_id"] = visit["patient_id"]
            item["patient_name"] = patient_names.get(visit["patient_id"], "")
            item["start_time"] = visit["start_time"]
            item["kind"] = visit["kind"]
        if item.get("staff_id") is not None:
            item["staff_name"] = staff_names.get(item["staff_id"], "")
    rejected_names = {str(sid): staff_names.get(sid, str(sid)) for row in staff_rows for sid in [row["staff_id"]]}
    return {"day": day, "items": items, "unassigned": unassigned, "staff_names": rejected_names,
            "note": "案だけで予定は変わりません。理由は区分で、原因の推測ではありません。"
                    "資格・時刻・勤務の決まりは最小限で、担当の優先・固定・移動時間は確定の側で扱います。"}
