"""ケアボードから MCS へ、人が書いて承認した返信を投稿する規則（#1194 の契約層）。

実送信はしない。送出は #942 の基盤と共通契約（#720）に従う。

決めごと:
- 本文は人が書いたものだけ。推論の下書き・内部メモの自動転記は0。
  #2070 の回答参考案は内部表示限定で送信欄へ転記しない。
- 承認は本文・投稿先の部屋・元の投稿の版に結ぶ。承認後に本文か部屋が
  変われば承認を取り直す。版が一致しない送出は0。
- 管理者の有効化と本人の個別許可の両方が要る。スタンプの許可だけでは
  投稿させない。権限がないときは投稿の操作自体を出さない。
- 院内の連絡（#2014）と外部への投稿を見分ける。内部メモと下書きは分離し、
  受付が電話の結果を記録しても実送信はしない。
- 二度押し・別の職員の同時承認では投稿は1件だけ（受付の冪等）。
- 結果が不明なときは自動で再送しない。「送れたか確かめられていません」を
  出し、人が MCS で確かめて記録する。相手の確認まで代行しない。
- 承認の後に部屋との結びつきが外れた・部屋がアーカイブされた場合は送らない。
- 止めるスイッチは設定に持ち既定は無効。
"""

SCOPE_INTERNAL = "事業所内"
SCOPE_EXTERNAL = "MCS・対象の部屋"

UNKNOWN_NOTE = "送れたか確かめられていません。MCS で確かめて記録してください。"


def posting_visible(*, admin_enabled, individual_permit, feature_switch=True):
    """権限がないときは投稿の操作自体を出さない。既定は無効。"""
    return bool(feature_switch and admin_enabled and individual_permit)


def stamps_permit_is_not_enough(*, stamps_permit, post_permit):
    """スタンプの許可だけでは投稿させない。"""
    return bool(post_permit)


def approval_of(*, body, room_ref, parent_post, body_version, parent_version):
    """承認が結ぶ対象。人が書いた本文だけ（machine_generated なら作れない）。"""
    if not body or body.get("machine_generated"):
        raise ValueError("approval_required")
    import hashlib
    import json
    raw = json.dumps([body["text"], room_ref, parent_post, body_version, parent_version],
                     ensure_ascii=False, sort_keys=True)
    return {"hash": hashlib.sha256(raw.encode()).hexdigest(),
            "room_ref": room_ref, "parent_post": parent_post,
            "body_version": body_version, "parent_version": parent_version}


def still_valid(approval, *, body_version, parent_version, room_ref,
                room_linked=True, room_archived=False, in_scope=True):
    """承認がまだ有効か。どれか変わっていれば取り直し。結びつきが外れた部屋へは送らない。"""
    if not room_linked or room_archived or not in_scope:
        return {"valid": False, "reason": "room_unavailable",
                "note": "部屋との結びつきが外れているか、アーカイブされています。送りません。"}
    if (approval["body_version"] != body_version or approval["parent_version"] != parent_version
            or approval["room_ref"] != room_ref):
        return {"valid": False, "reason": "changed",
                "note": "本文か部屋か元の投稿が変わりました。承認を取り直してください。"}
    return {"valid": True}


def dedupe_receipt(existing, new):
    """二度押し・別の職員の同時承認: 同じ承認の受付は1件だけ。"""
    if existing and existing["approval_hash"] == new["approval_hash"]:
        return {"duplicate": True, "use": existing["receipt_id"],
                "note": "同じ返信はもう受け付けています。投稿は1件だけです。"}
    return {"duplicate": False}


def unknown_outcome():
    """結果不明は自動で再送しない。相手の確認まで代行しない。"""
    return {"state": "unknown", "message": UNKNOWN_NOTE, "auto_resend": False,
            "note": "返信を送っても、相手が確かめるまでを代行しません。"}


def scope_label(internal):
    """入力欄の直上に固定する範囲の表示。"""
    return SCOPE_INTERNAL if internal else SCOPE_EXTERNAL


def transfer_guard(source):
    """内部メモ・AI の参考案からの自動転記は0。人が写した場合だけ本文にできる。"""
    if source in ("internal_memo", "ai_suggestion", "reference_draft"):
        return {"allowed": False, "note": "自動では転記しません。人が書いてください。"}
    return {"allowed": True}
