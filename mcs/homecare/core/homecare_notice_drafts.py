"""予定の知らせの下書きの台帳（#674/#677 の配線、#942/#1194 の契約に従う）。

- 下書きは患者ごと・その日1件に束ねる。未送信の下書きがある同じ患者・日では
  新しく作らず、時刻の差だけを反映する（手編集は消さない）。
- 比較は相手へ伝えた時刻と新しい時刻。根拠不明なら推測しない（#677 の規則）。
- 承認は宛先・本文・予定の版のハッシュに結び、承認後に版が変われば失効する。
  二重押下・同時承認では同じ承認の受付を使い、新しい受付を作らない。
- 送出はここでは行わない。承認済みの受付は送信の処理（別。結果は渡した/
  拒まれた/不明の3語）が引き取る。結果不明は自動で送り直さない。
- 取消は送る前だけ。試行済みは取消さない。
"""
import hashlib
import json
import time

import homecare_outbound_send as outbound
import homecare_schedule_notice as rules


def _key(draft_id, now):
    raw = f"notice-receipt:{draft_id}:{now}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _row(db, draft_id):
    row = db.execute("SELECT * FROM notice_drafts WHERE draft_id=?", (draft_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def active_rooms(db, patient_id):
    """患者に結ばれた部屋（project_id の列。最新の link だけ）。"""
    rows = db.execute(
        "SELECT project_id FROM patient_mcs_links l JOIN (SELECT max(link_id) AS link_id"
        " FROM patient_mcs_links WHERE patient_id=? GROUP BY patient_id) latest USING(link_id)"
        " WHERE patient_id=? AND action='link'", (patient_id, patient_id))
    return [r["project_id"] for r in rows]


def generate(db, patient_id, day, *, notified, current, office_name, schedule_version, now=None,
             link_generation=None):
    """予定の変化から下書きを作る。同じ患者・日の未送信があれば束ねて更新する。

    notified: 相手へ伝えた時刻（{"time_slot", "day"} または {"basis_unknown": True} または None）
    current: 新しい予定（{"time_slot", "day"}）
    返り値: 作った/更新した下書き、または作らなかった理由。
    """
    now = time.time() if now is None else now
    decision = rules.should_draft(notified, current)
    existing = db.execute(
        "SELECT * FROM notice_drafts WHERE patient_id=? AND day=?"
        " AND state IN ('unsent','hand_edited','approved') ORDER BY draft_id DESC LIMIT 1",
        (patient_id, day)).fetchone()
    if not decision["draft"]:
        if existing is not None and decision["reason"] == "no_diff":
            # 差が解消: 不要の明示。手編集は obsolete にしない（#677 の保護）
            if not existing["hand_edited"]:
                db.execute("UPDATE notice_drafts SET state='obsolete', updated_at=?, version=version+1"
                           " WHERE draft_id=?", (now, existing["draft_id"]))
                db.commit()
                return {"drafted": False, "obsoleted": existing["draft_id"],
                        "note": "差が解消しました。不要になった案内です。"}
            return {"drafted": False, "kept": existing["draft_id"],
                    "note": "手編集の案内は一括で破棄しません。"}
        return {"drafted": False, "reason": decision["reason"],
                "note": decision.get("note", "")}
    diff = decision["diff"]
    body = rules.draft_body(diff, office_name=office_name)["text"]
    rooms = active_rooms(db, patient_id)
    project_id = rooms[0] if rooms else None
    if existing is not None:
        # 束ねる: 手編集は本文を保ち、時刻の差だけを更新する
        if existing["hand_edited"]:
            db.execute("UPDATE notice_drafts SET time_before=?, time_after=?, schedule_version=?,"
                       " updated_at=?, version=version+1 WHERE draft_id=?",
                       (diff["before"], diff["after"], schedule_version, now, existing["draft_id"]))
        else:
            db.execute("UPDATE notice_drafts SET time_before=?, time_after=?, body=?, schedule_version=?,"
                       " updated_at=?, version=version+1 WHERE draft_id=?",
                       (diff["before"], diff["after"], body, schedule_version, now, existing["draft_id"]))
        db.commit()
        return {"drafted": True, "updated": existing["draft_id"], "bundled": True}
    cur = db.execute(
        "INSERT INTO notice_drafts(patient_id, day, project_id, time_before, time_after, body,"
        " schedule_version, state, created_at, updated_at, link_generation) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (patient_id, day, project_id, diff["before"], diff["after"], body,
         schedule_version, "unsent", now, now, link_generation))
    db.commit()
    return {"drafted": True, "draft_id": cur.lastrowid, "bundled": False}


def list_drafts(db, *, day=None, states=("unsent", "hand_edited", "approved")):
    marks = ",".join("?" for _ in states)
    sql = f"SELECT * FROM notice_drafts WHERE state IN ({marks})"
    args = list(states)
    if day:
        sql += " AND day=?"
        args.append(day)
    sql += " ORDER BY day, patient_id"
    return [dict(r) for r in db.execute(sql, args)]


def edit_tx(db, draft_id, text, *, actor, now=None):
    """手編集。版を上げ、手編集の印を付ける。承認済みは編集できない。"""
    now = time.time() if now is None else now
    row = _row(db, draft_id)
    if row["state"] not in ("unsent", "hand_edited"):
        raise ValueError("not_editable")
    db.execute("UPDATE notice_drafts SET body=?, hand_edited=1, updated_at=?, version=version+1"
               " WHERE draft_id=?", (text, now, draft_id))
    db.commit()
    return {"draft_id": draft_id, "hand_edited": True}


def approve_tx(db, draft_id, *, approver, reason, expires_at=None, now=None):
    """1件ずつの承認。宛先・本文・予定の版に結ぶ。二重押下は既存の受付を返す。"""
    now = time.time() if now is None else now
    row = _row(db, draft_id)
    if row["state"] not in ("unsent", "hand_edited"):
        raise ValueError("not_approvable")
    approval = outbound.approval_hash(row["project_id"], row["body"], row["schedule_version"])
    existing = db.execute("SELECT * FROM notice_receipts WHERE approval_hash=? AND state='accepted'",
                          (approval,)).fetchone()
    if existing is not None:
        return {"receipt_id": existing["receipt_id"], "duplicate": True,
                "note": "同じ案内はもう受け付けています。"}
    receipt_id = _key(draft_id, now)
    db.execute("INSERT INTO notice_receipts(receipt_id, draft_id, approval_hash, approver, reason,"
               " approved_at, expires_at, state, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
               (receipt_id, draft_id, approval, approver, reason, now, expires_at, "accepted", now))
    db.execute("UPDATE notice_drafts SET state='approved', approval_hash=?, receipt_id=?,"
               " updated_at=?, version=version+1 WHERE draft_id=?",
               (approval, receipt_id, now, draft_id))
    db.commit()
    return {"receipt_id": receipt_id, "duplicate": False}


def cancel_tx(db, draft_id, *, now=None):
    """送る前の取消。sent/unknown は取消さない。"""
    now = time.time() if now is None else now
    row = _row(db, draft_id)
    if row["state"] in ("sent", "unknown"):
        return {"cancelled": False, "note": "試行済みは取消しません。結果の確定に委ねます。"}
    db.execute("UPDATE notice_drafts SET state='cancelled', updated_at=?, version=version+1"
               " WHERE draft_id=?", (now, draft_id))
    if row["receipt_id"]:
        db.execute("UPDATE notice_receipts SET state='cancelled' WHERE receipt_id=? AND state='accepted'",
                   (row["receipt_id"],))
    db.commit()
    return {"cancelled": True}


def stale_approvals(db, current_versions):
    """承認後に予定の版が変わった下書き。変わった分は送らず承認を取り直す。

    current_versions: draft_id -> 現在の予定の版。
    """
    out = []
    for row in db.execute("SELECT * FROM notice_drafts WHERE state='approved'"):
        current = current_versions.get(row["draft_id"])
        if current is not None and current != row["schedule_version"]:
            out.append({"draft_id": row["draft_id"], "receipt_id": row["receipt_id"],
                        "note": "予定が変わりました。承認を取り直してください。",
                        "stale_version": row["schedule_version"], "current_version": current})
    return out


def record_result(db, receipt_id, result, *, note="", now=None):
    """送信の処理が戻す結果。語は 渡した/拒まれた/不明 の3つだけ。"""
    now = time.time() if now is None else now
    if result not in (outbound.HANDED, outbound.REJECTED, outbound.UNKNOWN):
        raise ValueError("unknown_result_word")
    receipt = db.execute("SELECT * FROM notice_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
    if receipt is None:
        raise ValueError("not_found")
    state = {"渡した": "sent", "拒まれた": "rejected", "不明": "unknown"}[result]
    db.execute("UPDATE notice_receipts SET state=? WHERE receipt_id=?", (state, receipt_id))
    draft_state = {"sent": "sent", "rejected": "cancelled", "unknown": "unknown"}[state]
    db.execute("UPDATE notice_drafts SET state=?, result=?, result_note=?, updated_at=?, version=version+1"
               " WHERE receipt_id=?", (draft_state, result, note, now, receipt_id))
    db.commit()
    return {"recorded": True, "state": draft_state}
