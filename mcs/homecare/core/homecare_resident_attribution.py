"""入居者の参照の帰属の決め方（#538 の v1.6.0 スコープ、#540 の連携の受入）。

部屋のIDだけで患者を1人に決めない。帰属は投稿の時点の入居で決め、現在の所属から過去の投稿の
対象者を引き直さない。決められない参照は保留し、どの入居者の事実にもしない。
- 確定した参照だけが要約・患者コンテキストに渡る。確定の範囲外の文章はどちらの要約にも渡さない
- 同姓の2人が順に入居した部屋で、前の人の投稿が後から届いても、新しい入居者の事実にしない
- 照合は人の確認で確定するまで候補。氏名の一致だけで自動には結ばない"""
from __future__ import annotations

RESOLVED = "resolved"      # 人の確認で確定し、入居の期間とも合う
PENDING = "pending"        # 未解決・保留。誰の事実にもしない
AMBIGUOUS = "ambiguous"    # 同じ名前の入居者がいて決められない
OUT_OF_PERIOD = "out_of_period"  # 投稿の時点の入居に合わない


def _in_period(residency, day):
    started = residency.get("started_on")
    ended = residency.get("ended_on")
    if started and day < started:
        return False
    if ended and day > ended:
        return False
    return True


def attribute(references, residencies, confirmations, post_day):
    """references: [{ref_id, name_text, span}] 投稿に書かれた入居者らしい参照。
    residencies: [{patient_id, name, started_on, ended_on}] その部屋の入居の履歴（投稿時点で決める）。
    confirmations: {ref_id: patient_id} 人が確認で確定した参照。
    post_day: 投稿日（届いた日ではない）。
    返り値は参照ごとの帰属。確定以外は要約に渡さない。"""
    out = []
    for ref in references:
        confirmed = confirmations.get(ref["ref_id"])
        matches = [r for r in residencies if r.get("name") and ref.get("name_text")
                   and _fold(r["name"]) == _fold(ref["name_text"])]
        if confirmed is not None:
            residency = next((r for r in residencies if r["patient_id"] == confirmed), None)
            if residency is not None and post_day and not _in_period(residency, post_day):
                out.append({**ref, "status": OUT_OF_PERIOD, "patient_id": None,
                            "note": "投稿の時点の入居に合いません。現在の所属から引き直しません。"})
            elif residency is not None:
                out.append({**ref, "status": RESOLVED, "patient_id": confirmed})
            else:
                out.append({**ref, "status": PENDING, "patient_id": None})
        elif len(matches) > 1:
            out.append({**ref, "status": AMBIGUOUS, "patient_id": None,
                        "candidates": [r["patient_id"] for r in matches],
                        "note": "同じ名前の入居者がいます。人の確認まで誰の事実にもしません。"})
        elif len(matches) == 1 and post_day and not _in_period(matches[0], post_day):
            out.append({**ref, "status": PENDING, "patient_id": None,
                        "note": "名前は合いますが投稿の時点の入居に合いません。保留にします。"})
        elif len(matches) == 1:
            out.append({**ref, "status": PENDING, "patient_id": None,
                        "candidates": [matches[0]["patient_id"]],
                        "note": "氏名の一致は候補です。人の確認で確定するまで事実にしません。"})
        else:
            out.append({**ref, "status": PENDING, "patient_id": None,
                        "note": "入居者が決められません。保留にします。"})
    return out


def summary_spans(attributed):
    """要約・患者コンテキストに渡してよい範囲: resolved の参照の範囲だけ。
    確定の範囲外の文章はどちらの要約にも渡さない。"""
    return {a["patient_id"]: [tuple(a["span"])] for a in attributed
            if a["status"] == RESOLVED and a.get("span")}


def _fold(name):
    import unicodedata
    return "".join(unicodedata.normalize("NFKC", str(name)).split())
