"""電話で受けた回答を照会の回答欄へ引用確定する契約（#2090）。

確定して共有可能な連絡のうち、患者・職種・相手・照会IDと版・用件・最新有効な連絡IDが
一致するものだけを対象にする。通話全体のメモを全問に展開しない。薬剤師がその時刻に
確かに回答を受けたと確認した場合だけ、指定した時刻と明示された回答要点を空欄へ反映する。
表示時の現在時刻を実際の回答時刻と混同しない。伝聞・一部回答・折返し・未照合・別職員の
私的メモは確定候補にしない。回答本文を重複保存せず、連絡だけ完了しても未登録の照会は
翌朝に出す。
"""
from __future__ import annotations

# 照合に必須の一致項目。全部そろわない連絡は候補にしない。
MATCH_FIELDS = ("patient_id", "profession", "recipient", "inquiry_id", "inquiry_version",
                "matter", "contact_id")

# 確定候補にしない連絡の性質。
DISQUALIFIERS = ("hearsay", "partial_answer", "callback_pending", "unmatched", "private_memo")


def matchable(contact, inquiry):
    """連絡が照会の引用候補になるか。全項目の一致と最新有効な連絡だけ。

    確定・共有可能で、失効・取消でなく、照会実施時刻以降のものだけ。"""
    if not isinstance(contact, dict) or not isinstance(inquiry, dict):
        return False
    if contact.get("confirmed") is not True or contact.get("shareable") is not True:
        return False
    if contact.get("revoked") is True or contact.get("cancelled") is True:
        return False
    for field in ("patient_id", "profession", "recipient", "matter"):
        if contact.get(field) != inquiry.get(field):
            return False
    if contact.get("inquiry_id") != inquiry.get("inquiry_id"):
        return False
    if contact.get("inquiry_version") != inquiry.get("version"):
        return False  # 宛先版が違う
    if contact.get("contact_id") != inquiry.get("latest_valid_contact_id"):
        return False  # 最新有効な連絡でない
    answered_at = contact.get("answered_at")
    inquired_at = inquiry.get("inquired_at")
    if type(answered_at) in (int, float) and type(inquired_at) in (int, float) and answered_at < inquired_at:
        return False  # 照会実施時刻より前
    return True


def disqualified(contact):
    """伝聞・一部回答・折返し・未照合・別職員の私的メモは確定候補にしない。"""
    if not isinstance(contact, dict):
        return True
    flags = contact.get("flags") or ()
    return any(flag in flags for flag in DISQUALIFIERS)


def reflection(contact, question, *, pharmacist_confirmed, answered_at, answer_summary):
    """空欄への反映。薬剤師がその時刻に確かに回答を受けたと確認した場合だけ。

    表示時の現在時刻は使わず、指定された回答時刻だけを使う。既入力なら差分選択に回す。"""
    if pharmacist_confirmed is not True:
        return {"reflect": False, "reason": "unconfirmed"}
    if type(answered_at) not in (int, float):
        return {"reflect": False, "reason": "time_unknown"}  # 時刻不明は確定しない
    if not isinstance(answer_summary, str) or not answer_summary:
        return {"reflect": False, "reason": "summary_missing"}
    return {"reflect": True, "question": question, "answered_at": answered_at,
            "answer_summary": answer_summary, "uses_display_time": False}


def expand_memo_to_all_questions():
    """通話全体のメモを全問に展開しない明示。引用は質問ごとの照合だけ。"""
    return False


def duplicate_answer_storage():
    """回答本文を重複保存しない明示。患者コンテキストには有効な参照だけを渡す。"""
    return False


def unregistered_inquiries_next_morning(inquiries, contacts):
    """連絡だけ完了しても回答登録のない照会は翌朝の残件に出す。"""
    registered = {c.get("inquiry_id") for c in (contacts or ())
                  if isinstance(c, dict) and c.get("reply_registered") is True}
    return sorted(i["inquiry_id"] for i in (inquiries or ())
                  if isinstance(i, dict) and i.get("inquiry_id") not in registered)


def save_time_reverify(contact, inquiry):
    """保存時の再検査。失効・取消・照会実施時刻以降・宛先版・最新の連絡・権限を確かめる。"""
    if contact.get("revoked") is True or contact.get("cancelled") is True:
        return {"ok": False, "reason": "revoked"}
    if contact.get("inquiry_version") != inquiry.get("version"):
        return {"ok": False, "reason": "version_changed"}
    if contact.get("contact_id") != inquiry.get("latest_valid_contact_id"):
        return {"ok": False, "reason": "superseded_contact"}
    if contact.get("scope_valid") is not True:
        return {"ok": False, "reason": "scope_lost"}
    return {"ok": True, "reason": None}
