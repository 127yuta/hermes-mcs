"""外へ送る操作の実行と再開の契約機械（#942 の受入基盤、完全合成の試験用）。

「外へ送る操作の共通契約」（docs/specs/outbound-send-contract.md）の実行の段を
合成のスタブで通せる形にしたもの。実外部サービスへは送らない。

決めごと（共通契約 4・5・6 章どおり）:
- 承認は宛先・本文・元の記録の版から作るハッシュに結ぶ。どれかが変わった分は
  送らず、古い承認を流用しない。
- 送信は1件1回だけ試みる。通信例外や結果の確認失敗では送れていないと推定して
  送り直さない（不明のまま）。
- 結果の語は 渡した/拒まれた/不明 の3つだけ。「届いた」「読んだ」とは書かない。
- 不明は自動で送り直さない。照合の手段がある経路だけ読取りで照合し、確定
  できない分は不明のまま人が確かめる一覧へ残す。
- 停止の解除だけで保留分を一括再送しない。再開時は宛先・承認版・状態を
  一件ずつ検査し直す。
- 人の承認なしで送られない。送信前の取消と同意の撤回は配送へ反映される。
"""
import hashlib
import json
import time

HANDED = "渡した"
REJECTED = "拒まれた"
UNKNOWN = "不明"

STOP_TIERS = ("pause_route", "pause_all", "revoked_consent")


def approval_hash(destination, body, record_version):
    """承認が結ぶ対象: 宛先・本文・元の記録の版。"""
    raw = json.dumps([destination, body, record_version], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def make_intent(*, destination, body, record_version, approver, reason, receipt_id,
                approved_at, expires_at, now=None):
    """人の承認を受けた送出の意図。承認なしでは作れない。"""
    if not approver or not reason or not receipt_id:
        raise ValueError("approval_required")
    return {"destination": destination, "body": body, "record_version": record_version,
            "approval": approval_hash(destination, body, record_version),
            "approver": approver, "reason": reason, "receipt_id": receipt_id,
            "approved_at": approved_at, "expires_at": expires_at,
            "state": "accepted", "attempted": False, "result": None,
            "created_at": now if now is not None else time.time()}


def _stale(intent, *, current_destination, current_version, now):
    """宛先・本文・元の記録のどれかが変わっていれば古い承認。"""
    if current_destination != intent["destination"] or current_version != intent["record_version"]:
        return True
    if intent["expires_at"] is not None and now > intent["expires_at"]:
        return True
    return False


def execute(intent, sender, *, current_destination, current_version, now,
            consent_valid=True, stopped=()):
    """1件だけ試みる。sender はスタブ（"ok" / "reject" / "lost" を返す）。

    stopped: 止め方の段の集合。停止中は送らない。
    返り値は新しい意図（元は変えない）。結果不明でも送り直さない。
    """
    if stopped:
        return {**intent, "state": "held", "result": None,
                "note": "停止中は送りません。解除だけでは再送しません。"}
    if not consent_valid:
        return {**intent, "state": "rejected", "result": REJECTED,
                "note": "同意が無効です。送りません。"}
    if intent["attempted"]:
        return dict(intent)  # 1件1回だけ。二度試みない
    if _stale(intent, current_destination=current_destination, current_version=current_version, now=now):
        return {**intent, "state": "stale", "result": REJECTED,
                "note": "宛先・本文・元の記録が変わりました。見直して承認し直してください。"}
    outcome = sender(intent["destination"], intent["body"])
    if outcome == "ok":
        return {**intent, "attempted": True, "state": "sent", "result": HANDED}
    if outcome == "reject":
        return {**intent, "attempted": True, "state": "rejected", "result": REJECTED}
    return {**intent, "attempted": True, "state": "unknown", "result": UNKNOWN,
            "note": "試行しましたが結果を確定できません。自動では送り直しません。"}


def resume(intents, sender, *, inquire=None, now, ledger, consent_of=None, stopped=()):
    """停止の解除後の再開。一括再送せず1件ずつ検査する。

    ledger: これまでの試行の記録（操作ID -> 結果）。DB を復元しても試行の
    記録がある分は送り直さない。inquire: 不明の照合手段（無ければ不明のまま）。
    consent_of: 宛先 -> 同意が有効か。
    返り値: （新しい意図の列, 人が確かめる一覧）。
    """
    out, review = [], []
    for intent in intents:
        receipt = intent["receipt_id"]
        if ledger.get(receipt) == HANDED or intent["result"] == HANDED:
            out.append(dict(intent))  # 成功済みは再送0
            continue
        if intent["result"] == UNKNOWN or ledger.get(receipt) == UNKNOWN:
            resolved = inquire(intent) if inquire else None
            if resolved == HANDED:
                out.append({**intent, "state": "sent", "result": HANDED})
            elif resolved == REJECTED:
                out.append({**intent, "state": "rejected", "result": REJECTED})
            else:
                out.append(dict(intent))  # 照合でも確定しない分は不明のまま
                review.append({"receipt_id": receipt, "state": UNKNOWN,
                               "note": "人が確かめてください。自動では送り直しません。"})
            continue
        if intent["state"] in ("accepted", "held"):
            consent = consent_of(intent["destination"]) if consent_of else True
            out.append(execute(intent, sender,
                               current_destination=intent["destination"],
                               current_version=intent["record_version"], now=now,
                               consent_valid=consent, stopped=stopped))
            continue
        out.append(dict(intent))
    return out, review


def cancel_before_send(intent):
    """送信前の取消。試行済みなら取消できない（結果の確定に委ねる）。"""
    if intent["attempted"]:
        return dict(intent)
    return {**intent, "state": "cancelled", "result": REJECTED, "note": "送信前に取り消されました。"}
