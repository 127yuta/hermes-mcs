"""Canonical labels for follow-up kinds, states, and acquisition states."""

FOLLOWUP_KINDS = {
    "urgent": "緊急",
    "request": "依頼",
    "unanswered": "返信記録なし",
    "silence": "沈黙",
    "unusual": "いつもと違う",
    "handoff": "伝達の確認",
    "unknown_resident": "入居者不明",
    "rx_deadline": "処方の期限",
    "acceptance": "受け入れ待ち",
    "work": "作業",
}

# The open-item kinds of the follow-up inbox (followup_items.kind), in the order the screens list them.
# The inbox, the patient board, the facility board and the board marks all use these words.
ITEM_KINDS = {
    "urgent": "緊急",
    "task": "依頼",
    "mention": "宛先確認",
    "own_unreacted": "自分の投稿の反応",
    "rx_period": "処方期限",
    "signal": "シグナル",
    "notify_review": "通知レベルの見直し",
    "loop": "未完了のやり取り候補",
}

FOLLOWUP_STATES = {
    "unseen": "未確認",
    "acknowledged": "確認済み",
    "assigned": "担当あり",
    "digest": "まとめへ",
    "external_done": "MCSの外で対応済み",
}

ACQUISITION_STATES = {
    "not_fetched": "未取得",
    "fetch_failed": "取得失敗",
    "pending": "判定中",
}

REQUEST_STATUSES = {
    "open": FOLLOWUP_KINDS["acceptance"],
    "in_progress": "対応中",
    "done": "完了",
    "cancelled": "取り消し",
}

# 患者の状態: the items, and the words for what a record's own time and relation establish.
STATE_ITEMS = {
    "medication": "服薬",
    "nutrition": "食事・水分",
    "excretion": "排泄",
    "pain": "痛み",
    "sleep": "睡眠",
    "mobility": "移動・転倒",
    "assistance": "介助",
    "patient_wish": "本人の希望",
    "family_wish": "家族の希望・不安",
    "unknown_wish": "希望（だれの希望か未確認）",
}

ITEM_STATES = {
    "conflicting": "相反する報告",
    "ongoing": "継続を確認",
    "latest": "最終報告",
    "ended": "終了を確認",
    "unconfirmed": "関係未確認",
    "time_unknown": "時点不明",
    "plan": "予定・条件",
    "history": "履歴",
}

STATE_SOURCES = {
    "direct": "直接の記録",
    "patient_said": "本人の発言",
    "hearsay": "伝聞",
    "quoted": "過去の記録の引用",
}

STATE_SUBJECTS = {"patient": "本人", "family": "家族", "other": "ほかの人", "unknown": "未確認"}


def payload():
    """The browser-visible vocabulary as plain JSON-compatible mappings."""
    return {"followup_kinds": FOLLOWUP_KINDS, "item_kinds": ITEM_KINDS, "followup_states": FOLLOWUP_STATES,
            "acquisition_states": ACQUISITION_STATES, "request_statuses": REQUEST_STATUSES}
