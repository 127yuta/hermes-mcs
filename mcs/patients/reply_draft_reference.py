"""MCS返信・追加確認の参考案を原文の横に表示する契約（#2070）。

受けた質問・確認済みの事実・不足情報をまとめ、返信文案と追加確認を頼む相手の候補、依頼文案を
薬局内で表示する。投稿者・参加者と実担当は別に確認する。内部参考案から送信欄への自動転記・
直接送信・承認代行は実装しない。投稿欄は人が記入し、管理者有効化・個別許可・人の承認を維持
する。文案を送信APIの入力にしない。返信案は内部専用。
"""
from __future__ import annotations

# 参考案の種類。返信文案・追加確認の相手候補・依頼文案。
DRAFT_KINDS = ("reply_draft", "confirmation_target", "request_draft")


def reference_display(question, facts, missing):
    """薬局内表示用の参考案。受けた質問・確認済みの事実・不足情報をまとめる。"""
    return {"question": question, "confirmed_facts": [f for f in (facts or ())
                                                      if f.get("confirmed") is True],
            "missing": list(missing or ()), "internal_only": True}


def confirmation_candidates(participants, assignee):
    """追加確認を頼む相手の候補。投稿者・参加者と実担当は別に確認する。"""
    candidates = []
    for person in participants or ():
        if person == assignee:
            continue  # 実担当は候補から外す（確認は別）
        candidates.append(person)
    return {"candidates": candidates, "assignee": assignee}


def auto_transcribe_to_send_field():
    """内部参考案から送信欄への自動転記は実装しない明示。"""
    return False


def direct_send_or_approval_proxy():
    """直接送信や承認代行は実装しない明示。"""
    return False


def draft_as_send_api_input():
    """文案を送信APIの入力にしない明示。"""
    return False


def human_posting_requirements():
    """投稿欄は人が記入し、管理者有効化・個別許可・人の承認を維持する。"""
    return {"human_entry": True, "admin_activation": True, "individual_permission": True,
            "human_approval": True}


def internal_only(draft):
    """返信案は内部専用。外部へ出さない。"""
    return draft.get("internal_only") is True
