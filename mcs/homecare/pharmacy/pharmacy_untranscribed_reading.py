"""紙の特殊日程の未転記を、前回比較から独立して鍵つきで読む（#2038）。

患者・処方版・原本版・元行（原本の行識別）・指示版をキーに、行ごとに
確定／該当指示の未転記／対応不明／資料未取得／原本対象外を分ける。
行番号・薬品名だけでは紐付けない: 原本の採否記録（trace）の行識別を優先し、
対応が一意でない行は未転記と断定せず対応不明にする。

読取だけで、登録・調剤の変更・確定・監査・出力の自動実行はしない。
原本から日程や用法を新しく生成しない。未転記をゼロ・休薬・変更なしに変換しない。
"""
import pharmacy_paper_lifecycle as paper
import pharmacy_expected as expected

# 行ごとの状態。確かな時だけ元ページへ移動できるよう、原本の行識別を添える。
ROW_STATES = ("confirmed", "untranscribed", "correspondence_unknown", "material_missing", "out_of_scope")

STATE_JA = {
    "confirmed": "転記済み",
    "untranscribed": "該当指示の未転記",
    "correspondence_unknown": "原本との対応不明",
    "material_missing": "資料未取得",
    "out_of_scope": "原本の対象外",
}


def _paper_key(origin):
    """原本版の識別。版が読めなければ None で、鍵の一部を欠いたまま断定しない。"""
    if not isinstance(origin, dict):
        return None
    return origin.get("version") or origin.get("paper_version") or origin.get("source_version")


def reading(rx):
    """処方1件の未転記読取。返り値は処方の鍵と行ごとの状態と理由。

    - 原本がなければ material_missing（原本の記録自体がない）か out_of_scope（紙を対象としない処方）を返す。
      紙を対象とするかは処方の記録が示す範囲だけで判断し、推測で原本対象外にはしない。
    - 対応が取れない行は correspondence_unknown。未転記と断定しない。
    - 初回の処方（前回がない）でも前回データを作らず同じ読取を返す。
    """
    key = {
        "patient_id": rx.get("patient_id") if isinstance(rx, dict) else None,
        "prescription_id": rx.get("prescription_id") if isinstance(rx, dict) else None,
        "version": rx.get("version") if isinstance(rx, dict) else None,
        "paper_version": _paper_key(rx.get("paper_origin")) if isinstance(rx, dict) else None,
    }
    base = {"key": key, "rows": []}
    if not isinstance(rx, dict) or not rx.get("lines"):
        return {**base, "material_state": "material_missing", "reason": "no_lines"}
    origin = rx.get("paper_origin")
    if not origin:
        # 原本の記録がない。紙を対象としない処方（原本対象外）なのか未取得なのかは、記録の有無でしか分けない。
        state = "out_of_scope" if rx.get("paperless") else "material_missing"
        return {**base, "material_state": state, "reason": "no_paper_origin"}
    if not origin.get("lines"):
        return {**base, "material_state": "material_missing", "reason": "empty_paper_lines"}
    try:
        targets = paper._paper_targets(origin, rx["lines"])
    except (ValueError, TypeError, KeyError, AttributeError):
        # 対応表そのものが読めない。全体を対応不明とし、個別の行を未転記とは決めない。
        rows = [{"position": pos, "origin_key": None, "state": "correspondence_unknown",
                 "reason": "trace_unreadable"} for pos in range(1, len(rx["lines"]) + 1)]
        return {**base, "material_state": "ok", "rows": rows}
    rows = []
    for pos, line in enumerate(rx["lines"], 1):
        target = targets[pos - 1] if pos - 1 < len(targets) else None
        origin_key = target.get("origin_key") if isinstance(target, dict) else None
        entry = {"position": pos, "origin_key": origin_key}
        if not target:
            # 行番号や薬名の一致だけで紐付けない。対応が取れない行は未転記と断定しない。
            rows.append({**entry, "state": "correspondence_unknown", "reason": "no_unique_target"})
            continue
        slots = expected.resolve_line_timings(line)
        rules = [rule for _, _, items in expected.timing_schedules(rx, pos, slots) for rule in items]
        ends = tuple(dict.fromkeys(filter(None, [line.get("ended_on"),
                                                 *(rule.get("ends_on") for rule in rules if not rule.get("timings"))])))
        if paper.has_untranscribed_special_schedule(target, line, rules, slots=slots, ends=ends):
            rows.append({**entry, "state": "untranscribed", "reason": "special_schedule_untranscribed"})
        else:
            rows.append({**entry, "state": "confirmed", "reason": "transcribed_or_no_special"})
    return {**base, "material_state": "ok", "rows": rows}


def positions(rx):
    """既存の利用（#1933）向けに、未転記の行位置だけを返す薄い射影。対応不明は含めない。"""
    result = reading(rx)
    return [row["position"] for row in result["rows"] if row["state"] == "untranscribed"]
