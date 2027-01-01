"""退避からの復旧・職種の再有効化後の初回参照で、写しと現在を照合する契約（#2087）。

復旧した端末ではMCSの写し・台帳・推論結果の時点がずれ、以前の部屋・担当・同意が残る。
事業所IDの一致だけでは対象患者・原典・担当範囲・同意・公開版が現在も一致するとは限らない。
初回参照で事業所・所有職種・患者と入居期間・部屋リンク世代・原典版・公開可否・同意と
スコープを照合し、再確認不能は理由つきの保留とする。停止前の候補・旧検索結果・通知・
外部予約を再実行せず、確定記録と監査履歴を改変しない。復旧手順や保存基盤は作らない。
"""
from __future__ import annotations

# 照合の側面。一致しなかった側面はそれぞれ理由になる。
ASPECTS = ("office", "owner_modules", "residency", "room_generation", "source_version",
           "publication", "consent", "scope")

# 再開の判定。resume=照合済みで続きから、hold=理由つき保留（再確認が必要）、discard=派生だけ破棄。
VERDICTS = ("resume", "hold", "discard")

# 再実行してはいけない停止前の派生。認可後の必要差分だけが既存の巡回へ戻る。
NEVER_REEXECUTE = ("search_results", "pending_suggestions", "notifications", "external_reservations")


def compare(restored, current):
    """復元された状態と現在の状態を側面ごとに照合する。

    どちらも ``{aspect: value}`` の形で、値は事業所ID・職種の組・入居期間・部屋リンク世代・
    原典版・公開版の識別・同意世代・スコープの識別。欠けた側面は照合できない（未知は一致にしない）。
    返り値は ``{aspect: "match"|"mismatch"|"unknown"}``。
    """
    out = {}
    for aspect in ASPECTS:
        before, after = (side.get(aspect) if isinstance(side, dict) else None for side in (restored, current))
        if before is None or after is None:
            out[aspect] = "unknown"
        else:
            out[aspect] = "match" if before == after else "mismatch"
    return out


def revalidate(restored, current, *, scope_lost=False):
    """初回参照の判定。確定記録と監査履歴は対象外で、この判定は派生の再開だけを決める。

    - いずれかの側面が mismatch なら discard: 停止前の派生は再開せず、原本の確認へ戻す。
    - mismatch はなく unknown があるか scope_lost なら hold: 理由つき保留で再確認を求める。
    - すべて match なら resume: 同じ患者・職種・原典・同意で最新の保存済み工程から再開できる。
    返り値は ``{"verdict", "reasons", "aspects"}``。reasons は側面名の列。
    """
    aspects = compare(restored, current)
    mismatched = [aspect for aspect, verdict in aspects.items() if verdict == "mismatch"]
    unknown = [aspect for aspect, verdict in aspects.items() if verdict == "unknown"]
    if mismatched:
        return {"verdict": "discard", "reasons": sorted(mismatched), "aspects": aspects}
    if unknown or scope_lost:
        reasons = sorted(unknown) + (["scope"] if scope_lost and "scope" not in unknown else [])
        return {"verdict": "hold", "reasons": sorted(set(reasons)), "aspects": aspects}
    return {"verdict": "resume", "reasons": [], "aspects": aspects}


def reexecution_allowed(kind, verdict):
    """停止前の派生を再実行してよいか。どの判定でも search/候補/通知/外部予約は再実行しない。

    再開できるのは認可後の必要差分だけで、それは既存の巡回が拾う。この関数が真を返すのは
    巡回への差分の戻し（resume 時の derived_diff）だけ。"""
    if kind in NEVER_REEXECUTE:
        return False
    return verdict == "resume" and kind == "derived_diff"


def consent_still_valid(restored, current):
    """同意の世代が進んでいなければ真。退避時より新しい同意・撤回では復元版の利用を続けない。"""
    before = restored.get("consent") if isinstance(restored, dict) else None
    after = current.get("consent") if isinstance(current, dict) else None
    if type(before) is not int or type(after) is not int:
        return False  # 照合できない同意は有効とみなさない
    return before == after
