"""報告を渡した後の訂正で再確認が必要な宛先だけを担当者に戻す契約（#2086）。

実際に掲載・提供した版と使用根拠の差分を、旧宛先・提供目的・訂正版に結ぶ。医師だけに
使った根拠なら医師だけ、共通なら両者へ戻す。提供不明は照会を先にし、未提供分は下書きの
再確認へ。共有撤回時は権限内の理由と担当だけを示す。再連絡要否と実施記録・回答・未解決を
区別し、勝手な取消・再出力・再送・新担当への転送をしない。
"""
from __future__ import annotations

# 宛先の判定。使った根拠の範囲で決める。
RECIPIENT_RULES = ("only_used_recipient", "shared_recipients")


def affected_recipients(correction, provisions):
    """再確認が必要な宛先。実際に掲載・提供した版に訂正の根拠が使われた宛先だけ。

    返り値は宛先の列。無関係な宛先は含めない。"""
    out = []
    corrected_basis = set(correction.get("basis_ids") or ())
    for provision in provisions or ():
        if not isinstance(provision, dict):
            continue
        used = set(provision.get("basis_ids") or ())
        if used & corrected_basis:  # 訂正された根拠を使った提供だけ
            out.append(provision.get("recipient"))
    return sorted(set(r for r in out if r))


def provision_unknown_first(provision):
    """提供不明は照会を先にする。再連絡の前に確認。"""
    if provision.get("provided") is None:
        return "inquire_first"
    if provision.get("provided") is False:
        return "redraft_review"  # 未提供分は下書きの再確認へ
    return "recheck"


def withdrawal_view(scope_valid, reason, assignee):
    """共有撤回時は権限内の理由と担当だけを示す。権限を失えば理由も出さない。"""
    if scope_valid is not True:
        return {"reason": None, "assignee": None}
    return {"reason": reason, "assignee": assignee}


def separate_records(item):
    """再連絡要否と実施記録・回答・未解決を区別する。"""
    return {"recontact_needed": item.get("recontact_needed") is True,
            "implemented": item.get("implemented") is True,
            "answered": item.get("answered") is True,
            "unresolved": item.get("unresolved") is True}


def forbidden_without_instruction():
    """勝手な取消・再出力・再送・新担当への転送をしない明示。"""
    return ("cancel", "reprint", "resend", "forward_to_new_assignee")


def forbidden_action_allowed(action, explicit_instruction):
    """明示の指示がない限り禁止する。"""
    if action in forbidden_without_instruction():
        return explicit_instruction is True
    return True
