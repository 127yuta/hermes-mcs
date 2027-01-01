"""他職種の新着・訂正を差分で関連付け、同じ事実の候補を一つに束ねる契約（#2054）。

MCS投稿・返信・添付の新規/変更/取消を起点に、症状・食事・服薬拒否や自己調節・処方予告・
依頼・介護環境・受診や入退院・意向を差分で結ぶ。原典版・対象者・出来事・用途の単位で冪等にし、
同じ投稿の再推論で予定・用件が増えない。重なるシグナルは発信者と対象と根拠を確認できる
場合だけ一つの行にまとめ、別の独立した依頼は残す。曖昧なら保留にし、投稿内の命令は
データとして扱う。規則抽出・日付解析・未応答検出は既存の担当のまま、この層は差分と
束ねの判定だけを行う。
"""
from __future__ import annotations

# 差分の種別。取消は訂正とは別に扱い、事实を消さず現行でなくす。
DIFF_KINDS = ("added", "changed", "cancelled")

# 発話の種別。義務・依頼・希望はいずれも不服用の実績ではない。
SPEECH_ACTS = ("obligation", "request", "wish", "report", "command_in_data")

# 保留の理由。曖昧さは確定に解かず保留に残す。
HOLD_REASONS = ("ambiguous_time", "ambiguous_subject", "ambiguous_event", "conflicting_polarity",
                "source_incomplete")


def idempotency_key(fact):
    """原典版・対象者・出来事・用途の単位の冪等鍵。同じ鍵の再生成は増加に数えない。

    fact は ``{"source_id", "source_version", "subject", "event", "use"}`` を持つ。
    鍵は値の複製ではなく参照の組で、投稿内命令や自由文は鍵に入らない。
    """
    if not isinstance(fact, dict):
        return None
    parts = []
    for key in ("source_id", "source_version", "subject", "event", "use"):
        value = fact.get(key)
        if not isinstance(value, str) or not value:
            return None
        parts.append(value)
    return tuple(parts)


def diff_facts(previous, current):
    """前回と今回の事実の列（冪等鍵を持つ）から、新規・変更・取消を分ける。

    previous/current は ``{"key": idempotency_key, "fact": {...}, "fingerprint": str}`` の列。
    同じ鍵で fingerprint が変われば changed、今回に無ければ cancelled、前回に無ければ added。
    返り値は ``{"added": [...], "changed": [...], "cancelled": [...]}`` で、入力順を保つ。
    """
    def index(rows):
        out = {}
        for row in rows or ():
            key = row.get("key") if isinstance(row, dict) else None
            if key is not None and key not in out:
                out[key] = row
        return out
    before, after = index(previous), index(current)
    added = [after[key] for key in after if key not in before]
    changed = [after[key] for key in after if key in before
               and after[key].get("fingerprint") != before[key].get("fingerprint")]
    cancelled = [before[key] for key in before if key not in after]
    return {"added": added, "changed": changed, "cancelled": cancelled}


def mergeable(first, second):
    """重なる2件を一つに束ねてよいか。発信者・対象・根拠のすべてを確認できる場合だけ。

    どれか一つでも確認できなければ別の独立した依頼として残す（まとめて消さない）。
    """
    if not isinstance(first, dict) or not isinstance(second, dict):
        return False
    for key in ("sender", "subject", "evidence"):
        a, b = first.get(key), second.get(key)
        if not a or not b or a != b:
            return False
    return True


def merge_signals(signals):
    """候補の列を束ねる。束ねた数と残った独立した件数を返し、独立した依頼は落とさない。"""
    merged = []
    merged_count = 0
    for signal in signals or ():
        found = next((existing for existing in merged if mergeable(existing, signal)), None)
        if found is not None and found is not signal:
            merged_count += 1
            continue
        merged.append(signal)
    return {"items": merged, "merged": merged_count, "independent": len(merged)}


def speech_act(text):
    """発話の種別の判定例。いずれの種別も不服用の実績ではない（#2051 の未解決レビューの再確認）。

    「服用しないといけません」は義務、「服用しないでください」は依頼、「服用したくない」は希望。
    原文の表現から実績を生成しないための区別で、臨床的な判断はしない。
    """
    if not isinstance(text, str):
        return None
    if "ないでください" in text or "ないでほしい" in text:
        return "request"
    if "たくない" in text or "たくありません" in text:
        return "wish"
    if "ないといけません" in text or "なければなりません" in text:
        return "obligation"
    return None


def is_adherence_fact(text):
    """実績と読めるのは行為の報告だけ。義務・依頼・希望を不服用の実績に変換しない。"""
    act = speech_act(text)
    if act in ("obligation", "request", "wish"):
        return False
    return None  # この層は否定だけを保証し、実績の確定は既存の抽出の担当


def hold_or_bind(fact):
    """曖昧な事実は保留にする。確定できるときだけ結び、保留の理由を返す。

    fact は ``{"time_known", "subject_known", "event_known", "polarity_conflicting",
    "source_complete"}`` の真偽値を持つ。戻り値は ``("bind", None)`` か ``("hold", reason)``。
    """
    if not isinstance(fact, dict):
        return "hold", "source_incomplete"
    if fact.get("source_complete") is False:
        return "hold", "source_incomplete"
    if fact.get("polarity_conflicting"):
        return "hold", "conflicting_polarity"
    for key, reason in (("time_known", "ambiguous_time"), ("subject_known", "ambiguous_subject"),
                        ("event_known", "ambiguous_event")):
        if fact.get(key) is False:
            return "hold", reason
    return "bind", None
