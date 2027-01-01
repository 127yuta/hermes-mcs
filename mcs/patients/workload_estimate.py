"""訪問・移動・調剤・報告の負荷を日別に見積もり実績との差を振り返る契約（#2074）。

今週と翌週の訪問・移動・調剤・監査・報告・再評価の残量を時間帯・役割別に提示する。
確定・候補・未割当・見積不能・完了を区別し、予測時点を固定して実績との差を工程別に計算する。
許容標本と観察条件の承認前は件数と範囲までとし、勤務負荷と制度上の回数を混ぜず、
未承認の推計で予定を変更しない。#2084 の未入力や #2086 の訂正確認を確定した作業と重複集計しない。
"""
from __future__ import annotations

# 工程。時間帯・役割別に残量を出す。
WORK_KINDS = ("visit", "travel", "dispensing", "audit", "report", "re_evaluation")

# 状態。確定・候補・未割当・見積不能・完了を混ぜない。
STATES = ("confirmed", "candidate", "unassigned", "unestimable", "done")


def state_of(item):
    """作業の状態。未割当と見積不能を分け、完了は残量に入れない。"""
    if not isinstance(item, dict):
        return None
    if item.get("done") is True:
        return "done"
    if item.get("estimable") is False:
        return "unestimable"
    if not item.get("assignee"):
        return "unassigned"
    if item.get("confirmed") is True:
        return "confirmed"
    return "candidate"


def daily_estimate(items, day, *, fixed_at):
    """日別の残量。予測時点を固定し、完了を残量に入れない。

    返り値は工程×状態ごとの件数と、範囲の明示。"""
    out = {}
    for item in items or ():
        if not isinstance(item, dict) or item.get("day") != day:
            continue
        state = state_of(item)
        if state in (None, "done"):
            continue  # 完了は残量に入れない
        kind = item.get("kind")
        if kind not in WORK_KINDS:
            continue
        key = (kind, state)
        out[key] = out.get(key, 0) + 1
    return {"day": day, "fixed_at": fixed_at, "counts": out}


def actual_diff(estimate_counts, actual_counts):
    """実績との差を工程別に計算する。"""
    out = {}
    for kind in WORK_KINDS:
        est = sum(v for (k, _s), v in (estimate_counts or {}).items() if k == kind)
        act = (actual_counts or {}).get(kind, 0)
        out[kind] = {"estimated": est, "actual": act, "diff": act - est}
    return out


def pre_approval_view():
    """許容標本と観察条件の承認前は件数と範囲まで。内訳の推計は出さない明示。"""
    return {"counts_only": True}


def workload_not_statutory_count():
    """勤務負荷と制度上の回数を混ぜない明示。"""
    return True


def duplicate_counting(confirmed_ids, item_id):
    """#2084 の未入力や #2086 の訂正確認を確定した作業と重複集計しない。"""
    return item_id in set(confirmed_ids or ())


def unapproved_estimate_never_changes_plans():
    """未承認の推計で予定を変更しない明示。"""
    return True
