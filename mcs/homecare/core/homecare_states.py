"""在宅ケアの記録の状態と、許す遷移の一覧（#934）。

状態を変える処理はここに尋ねる。何を理由にどのエラーを返すかは、各処理が決める。
"""

TRANSITIONS = {
    "suggestion": {"pending": frozenset({"adopted", "rejected"}), "adopted": frozenset(), "rejected": frozenset()},
    # 状態の列は持たず、voided_at が空なら effective。取消は戻せる。
    "prescription": {"effective": frozenset({"voided"}), "voided": frozenset({"effective"})},
}


def allows(entity, current, target) -> bool:
    """``current`` から ``target`` へ変えてよいか。知らない状態からはどこへも変えない。"""
    return target in TRANSITIONS[entity].get(current, ())
