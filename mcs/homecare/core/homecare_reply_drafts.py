"""人が書いた返信の下書きの台帳（#1194 の配線、#942 の契約に従う）。

- 本文は人が書いたものだけ。machine_generated の印のある本文は受け付けない。
- 承認は本文・部屋・元の投稿の版に結ぶ。承認後にどれかが変われば取り直し。
- 部屋との結びつきが外れた・部屋がアーカイブされた場合は送らない（送出の
  直前の検査は送信の処理が行う。ここでは承認の検査を固定する）。
- 二重押し・同時承認では同じ承認の受付を返し、新しい受付を作らない。
- 送出はここでは行わない。結果の記録は 渡した/拒まれた/不明 の3語だけで、
  不明は自動で送り直さない。
"""
import hashlib
import time

import homecare_outbound_send as outbound
import homecare_reply_post as rules


def _key(reply_id, now):
    return hashlib.sha256(f"reply-receipt:{reply_id}:{now}".encode()).hexdigest()[:24]


def _row(db, reply_id):
    row = db.execute("SELECT * FROM reply_drafts WHERE reply_id=?", (reply_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def create_tx(db, patient_id, project_id, parent_post, parent_version, text, *,
              machine_generated=False, now=None, link_generation=None):
    """人が書いた本文の下書きを保存する。AI や内部メモの転記は受け付けない。"""
    now = time.time() if now is None else now
    if machine_generated or not text or not text.strip():
        raise ValueError("approval_required")
    cur = db.execute(
        "INSERT INTO reply_drafts(patient_id, project_id, parent_post, parent_version, body,"
        " state, created_at, updated_at, link_generation) VALUES(?,?,?,?,?,?,?,?,?)",
        (patient_id, project_id, parent_post, parent_version, text.strip(), "draft", now, now,
         link_generation))
    db.commit()
    return {"reply_id": cur.lastrowid}


def edit_tx(db, reply_id, text, *, now=None):
    """人が直す。版を上げると承認は無効になる（承認は版に結ぶ）。"""
    now = time.time() if now is None else now
    row = _row(db, reply_id)
    if row["state"] != "draft":
        raise ValueError("not_editable")
    db.execute("UPDATE reply_drafts SET body=?, body_version=body_version+1, updated_at=?, version=version+1"
               " WHERE reply_id=?", (text.strip(), now, reply_id))
    db.commit()
    return {"reply_id": reply_id}


def approve_tx(db, reply_id, *, approver, reason, now=None):
    """承認は本文・部屋・元の投稿の版に結ぶ。二重押しは既存の受付を返す。"""
    now = time.time() if now is None else now
    if not approver or not reason:
        raise ValueError("approval_required")
    row = _row(db, reply_id)
    if row["state"] != "draft":
        raise ValueError("not_approvable")
    approval = rules.approval_of(body={"text": row["body"]}, room_ref=row["project_id"],
                                 parent_post=row["parent_post"], body_version=row["body_version"],
                                 parent_version=row["parent_version"])
    existing = db.execute("SELECT * FROM reply_receipts WHERE approval_hash=? AND state='accepted'",
                          (approval["hash"],)).fetchone()
    if existing is not None:
        return {"receipt_id": existing["receipt_id"], "duplicate": True,
                "note": "同じ返信はもう受け付けています。投稿は1件だけです。"}
    receipt_id = _key(reply_id, now)
    db.execute("INSERT INTO reply_receipts(receipt_id, reply_id, approval_hash, approver, reason,"
               " approved_at, state, created_at) VALUES(?,?,?,?,?,?,?,?)",
               (receipt_id, reply_id, approval["hash"], approver, reason, now, "accepted", now))
    db.execute("UPDATE reply_drafts SET state='approved', approval_hash=?, receipt_id=?,"
               " updated_at=?, version=version+1 WHERE reply_id=?",
               (approval["hash"], receipt_id, now, reply_id))
    db.commit()
    return {"receipt_id": receipt_id, "duplicate": False}


def validity(db, reply_id, *, parent_version, room_linked=True, room_archived=False):
    """送出の前の検査: 承認の対象と今の版が一致するか。結びつきの外れた部屋へは送らない。"""
    row = _row(db, reply_id)
    if row["state"] != "approved":
        return {"valid": False, "reason": "not_approved"}
    approval = {"body_version": row["body_version"], "parent_version": row["parent_version"],
                "room_ref": row["project_id"]}
    return rules.still_valid(approval, body_version=row["body_version"],
                             parent_version=parent_version, room_ref=row["project_id"],
                             room_linked=room_linked, room_archived=room_archived)


def cancel_tx(db, reply_id, *, now=None):
    now = time.time() if now is None else now
    row = _row(db, reply_id)
    if row["state"] in ("sent", "unknown"):
        return {"cancelled": False, "note": "試行済みは取消しません。"}
    db.execute("UPDATE reply_drafts SET state='cancelled', updated_at=?, version=version+1"
               " WHERE reply_id=?", (now, reply_id))
    if row["receipt_id"]:
        db.execute("UPDATE reply_receipts SET state='cancelled' WHERE receipt_id=? AND state='accepted'",
                   (row["receipt_id"],))
    db.commit()
    return {"cancelled": True}


def record_result(db, receipt_id, result, *, note="", now=None):
    """結果の記録。語は3つだけ。不明は自動で送り直さない。"""
    now = time.time() if now is None else now
    if result not in (outbound.HANDED, outbound.REJECTED, outbound.UNKNOWN):
        raise ValueError("unknown_result_word")
    receipt = db.execute("SELECT * FROM reply_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
    if receipt is None:
        raise ValueError("not_found")
    state = {"渡した": "sent", "拒まれた": "rejected", "不明": "unknown"}[result]
    db.execute("UPDATE reply_receipts SET state=? WHERE receipt_id=?", (state, receipt_id))
    draft_state = {"sent": "sent", "rejected": "cancelled", "unknown": "unknown"}[state]
    db.execute("UPDATE reply_drafts SET state=?, result=?, result_note=?, updated_at=?, version=version+1"
               " WHERE receipt_id=?", (draft_state, result, note, now, receipt_id))
    db.commit()
    return {"recorded": True, "state": draft_state}


def list_drafts(db, *, patient_id=None, states=("draft", "approved")):
    marks = ",".join("?" for _ in states)
    sql = f"SELECT * FROM reply_drafts WHERE state IN ({marks})"
    args = list(states)
    if patient_id is not None:
        sql += " AND patient_id=?"
        args.append(patient_id)
    sql += " ORDER BY created_at"
    return [dict(r) for r in db.execute(sql, args)]
