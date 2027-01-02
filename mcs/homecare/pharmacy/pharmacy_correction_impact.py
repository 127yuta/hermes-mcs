"""調剤の途中で処方が訂正されたときの影響の決め方（#437 の契約層）。

決めごと:
- 訂正は版が変わる。旧版で終えた工程（ready・監査の本人指定を含む）を新版へ
  引き継がない。
- 影響するのは訂正が及ぶ工程だけ。変わった内容に関わる工程だけを再確認し、
  関わらない工程はやり直させない。
- 監査（audit）より前に内容が変わったなら監査はやり直す。監査の5項目の結果を
  明示しない限り監査完了にしない（#2089 の空欄の本人指定はここで無効になる）。
- 無関係な別紙は再確認の対象にしない。
- 差戻しの再開位置は影響するいちばん早い工程。未完の箇所へ戻る。
- 抜薬（セット後の一部取消し）はセットのやり直しではなく抜薬の記録として扱う。
  ここでは影響の判定だけを返し、記録は既存の書込みに委ねる。
"""

STEP_ORDER = ("input", "packaging", "audit", "stapling", "set")

# どの内容の変化がどの工程に及ぶか。分包の内容が変われば一包化以降、
# 薬の追加・削除や数量は入力の確認からやり直す。
CONTENT_IMPACT = {
    "lines_changed": ("input", "packaging", "audit", "stapling", "set"),
    "lines_added": ("input", "packaging", "audit", "stapling", "set"),
    "lines_removed": ("input", "packaging", "audit", "stapling", "set"),
    "packaging_changed": ("packaging", "audit", "stapling", "set"),
    "days_changed": ("input", "packaging", "audit", "stapling", "set"),
    "patient_meta_only": (),  # 患者の連絡先だけ等は工程に及ばない
}


def impact(step_states, diff_kinds):
    """訂正の影響を決める。

    step_states: 工程 -> "done" / "in_progress" / "pending"
    diff_kinds: CONTENT_IMPACT の鍵の列（訂正の内容の種類）
    返り値: reconfirm（再確認する工程）、resume_at（再開位置）、
    invalidated（旧版の完了を無効にする工程）、untouched（触らない工程）。
    """
    affected = []
    for kind in diff_kinds:
        if kind not in CONTENT_IMPACT:
            raise ValueError("unknown_diff_kind")
        affected.extend(CONTENT_IMPACT[kind])
    affected_set = set(affected)
    reconfirm, invalidated, untouched = [], [], []
    for step in STEP_ORDER:
        state = step_states.get(step, "pending")
        if step in affected_set and state in ("done", "in_progress"):
            reconfirm.append(step)
            if state == "done":
                invalidated.append(step)
        else:
            untouched.append(step)
    resume = None
    for step in STEP_ORDER:
        if step in reconfirm:
            resume = step
            break
        if step_states.get(step, "pending") != "done":
            resume = resume or step
    return {"reconfirm": reconfirm, "resume_at": resume,
            "invalidated": invalidated, "untouched": untouched,
            "note": "旧版で終えた工程は新しい版へ引き継ぎません。"}


def audit_valid(step_states, diff_kinds, audit_results):
    """監査の完了が有効か。内容の訂正後は必ずやり直し。

    audit_results: 5項目の結果の列。1つでも欠けていれば監査は完了していない。
    処方差替え（diff_kinds が空でない）のあと旧版の監査は無効。
    """
    if diff_kinds:
        return False
    if step_states.get("audit") != "done":
        return False
    return bool(audit_results) and all(r is not None for r in audit_results)


def removal_kind(after_set):
    """セット後の抜薬はセットのやり直しではなく抜薬の記録。"""
    return "removal" if after_set else "rework"
