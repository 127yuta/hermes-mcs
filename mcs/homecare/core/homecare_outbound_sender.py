"""承認済みの受付を引き取る送信の処理の境界（#942/#674/#677/#1194 の配線）。

スタンプ送信（stamp_write）と同じ分担に従う:
- 送信は1件1回だけ。試行の記録（witness）は DB の外の私有領域へ送る前に書く。
  DB を復元しても witness のある分は送り直さない。
- 実行の直前に宛先と版を確かめ直す（checker を注入。確かめられなければ送らない）。
- 結果は 渡した/拒まれた/不明 の3語だけ。不明は自動で送り直さず、照合
  （reconcile）は読取りだけで、確定しない分は不明のまま残す。
- 既定は無効: 設定で有効になり、sender（実際の POST を行う境界）が注入された
  ときだけ動く。sender の実装（公開クライアントの静的調査）はこのモジュールの
  外。ここではスタブだけで検証する。
"""
import json
import os
import time

import homecare_notice_drafts as notices
import homecare_reply_drafts as replies
import homecare_outbound_send as outbound

WITNESS_VERSION = 1


def enabled(cfg):
    """既定は無効。明示の有効化だけで動く。"""
    return bool((cfg or {}).get("outbound_post", {}).get("enabled") is True)


def _witness_path(witness_dir, receipt_id):
    return os.path.join(witness_dir, f"outbound-{receipt_id}.json")


def write_witness(witness_dir, receipt_id, record):
    """試行の記録を送る前に DB の外へ書く。本文は書かない（ハッシュだけ）。"""
    os.makedirs(witness_dir, mode=0o700, exist_ok=True)
    path = _witness_path(witness_dir, receipt_id)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as stream:
        json.dump({"version": WITNESS_VERSION, **record}, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)
    return path


def read_witness(witness_dir, receipt_id):
    path = _witness_path(witness_dir, receipt_id)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def due_receipts(db):
    """引き取れる受付: 承認済み（accepted）でまだ試行していないもの。"""
    out = []
    for table, kind in (("notice_receipts", "notice"), ("reply_receipts", "reply")):
        try:
            rows = db.execute(f"SELECT * FROM {table} WHERE state='accepted' ORDER BY created_at")
        except Exception:
            continue
        for row in rows:
            out.append({"kind": kind, "receipt": dict(row)})
    return out


def _body_hash(text):
    import hashlib
    return hashlib.sha256((text or "").encode()).hexdigest()


def run_once(db, sender, witness_dir, *, cfg=None, now=None, checkers=None):
    """引き取れる受付を1件ずつ処理する。sender は注入する境界（実装はまだない）。

    checkers: kind -> 事前検査の関数（ receipt -> None または "送らない理由" ）。
    確かめられなければ送らない。返り値は処理の一覧。
    """
    now = time.time() if now is None else now
    results = []
    if not enabled(cfg):
        return [{"skipped": True, "note": "既定は無効です。明示の有効化が要ります。"}]
    if sender is None:
        return [{"skipped": True, "note": "送信の境界（sender）が未実装です。"}]
    for item in due_receipts(db):
        receipt = item["receipt"]
        receipt_id = receipt["receipt_id"]
        if read_witness(witness_dir, receipt_id) is not None:
            # witness がある分は送り直さない（DB 復元後も同じ）
            results.append({"receipt_id": receipt_id, "skipped": True,
                            "note": "試行の記録があります。送り直しません。"})
            continue
        checker = (checkers or {}).get(item["kind"])
        refusal = checker(receipt) if checker else None
        if refusal:
            results.append({"receipt_id": receipt_id, "sent": False, "refused": refusal})
            continue
        witness = {"receipt_id": receipt_id, "kind": item["kind"],
                   "approval_hash": receipt["approval_hash"],
                   "approver": receipt["approver"], "attempted_at": now, "state": "attempting"}
        write_witness(witness_dir, receipt_id, witness)
        outcome = sender(receipt)
        result = {"ok": outbound.HANDED, "reject": outbound.REJECTED}.get(outcome, outbound.UNKNOWN)
        witness["state"] = result
        witness["settled_at"] = now
        write_witness(witness_dir, receipt_id, witness)
        if item["kind"] == "notice":
            notices.record_result(db, receipt_id, result, now=now)
        else:
            replies.record_result(db, receipt_id, result, now=now)
        results.append({"receipt_id": receipt_id, "result": result})
    return results


def reconcile(db, inquiry, witness_dir, *, now=None):
    """不明の照合。読取りだけ。確定しない分は不明のまま残す。

    inquiry: receipt -> "渡した" / "拒まれた" / None（確定しない）。
    """
    now = time.time() if now is None else now
    out, review = [], []
    for table, kind in (("notice_receipts", "notice"), ("reply_receipts", "reply")):
        try:
            rows = db.execute(f"SELECT * FROM {table} WHERE state='unknown'")
        except Exception:
            continue
        for row in rows:
            resolved = inquiry(dict(row)) if inquiry else None
            if resolved in (outbound.HANDED, outbound.REJECTED):
                if kind == "notice":
                    notices.record_result(db, row["receipt_id"], resolved, now=now)
                else:
                    replies.record_result(db, row["receipt_id"], resolved, now=now)
                out.append({"receipt_id": row["receipt_id"], "resolved": resolved})
            else:
                review.append({"receipt_id": row["receipt_id"], "state": outbound.UNKNOWN,
                               "note": "確定できません。人が確かめてください。"})
    return {"resolved": out, "review": review}


def _draft_of(db, kind, receipt):
    if kind == "notice":
        return db.execute("SELECT * FROM notice_drafts WHERE receipt_id=?",
                          (receipt["receipt_id"],)).fetchone()
    return db.execute("SELECT * FROM reply_drafts WHERE receipt_id=?",
                      (receipt["receipt_id"],)).fetchone()


def sendable_checker(db, rooms):
    """#726 の読取りに結んだ事前検査を作る。送信直前に結びつきの世代と部屋を再検査する。

    rooms: その時点の MCS の観測（sendable_rooms へ渡す witness）。
    送れないときは理由の文字列を返す。解除や再参加で世代が進んでいれば拒否する
    （古い下書きを送出しない）。
    """
    import homecare_sendable

    def check(receipt, kind):
        draft = _draft_of(db, kind, receipt)
        if draft is None:
            return "下書きが見つかりません。"
        generation = draft["link_generation"] if "link_generation" in draft.keys() else None
        if generation is None:
            return "結びつきの世代が記録されていません。確認し直してください。"
        try:
            homecare_sendable.require_fresh(db, draft["patient_id"], generation)
        except Exception:
            return "部屋との結びつきが変わりました。古い下書きは送出しません。"
        answer = homecare_sendable.sendable_rooms(db, draft["patient_id"], rooms=rooms)
        for room in answer["rooms"]:
            if room["project_id"] == draft["project_id"]:
                if room["sendable"]:
                    return None
                return "宛先の部屋は今は送れません（{}）。".format("・".join(room["reasons"]))
        return "宛先の部屋が結ばれていません。"

    return {"notice": lambda receipt: check(receipt, "notice"),
            "reply": lambda receipt: check(receipt, "reply")}
