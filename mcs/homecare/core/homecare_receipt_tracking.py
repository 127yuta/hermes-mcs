"""施設へ伝えた変更の行ごとの受領の追跡（#573）。

「到着した反応」「対象の内容の確認」「実施」を分ける。スタンプで未確認を消さない。
- 反応は行ごと（患者×対象の版）に結ぶ。同じ投稿で2人に言及し1人だけ回答しても、残り1人は未確認のまま
- 所属の未照合の反応は「返信あり・施設の確認は未確認」。別職種の反応で確認待ちを消さない
- 取消されたスタンプは反応に数えない。旧版への返信で新版の行を閉じない
- 内容の理解や実施は推定しない。電話の確認は既存の連絡記録から一度だけ記入する（このモジュールは結ばない）
このモジュールは推論を呼ばない。"""
from __future__ import annotations

STATUSES = ("unconfirmed", "reaction_unmatched", "confirmed")


def track(lines, reactions):
    """lines: [{line_id, patient_id, version}]（伝えた変更の行、対象の版つき）。
    reactions: [{line_id, patient_id, version, kind: stamp|reply|phone, reactor_affiliation:
    facility|other|unknown, cancelled: bool, target_version}]。
    返り値は行ごとの状態。同じ施設の別の行の反応で閉じない。"""
    out = []
    for line in lines:
        matched = []
        for reaction in reactions:
            if reaction.get("line_id") != line["line_id"] or reaction.get("patient_id") != line["patient_id"]:
                continue  # 同じ投稿の別の患者への反応ではこの行を閉じない
            if reaction.get("cancelled"):
                continue  # 取消されたスタンプは反応に数えない
            if reaction.get("target_version") != line["version"]:
                continue  # 旧版への返信で新版の行を閉じない
            matched.append(reaction)
        if not matched:
            status = "unconfirmed"
            note = "確認の記録はまだありません"
        elif any(r.get("reactor_affiliation") == "facility" for r in matched):
            status = "confirmed"
            note = "施設からの反応があります。内容の理解や実施はここでは推定しません"
        else:
            status = "reaction_unmatched"
            note = "返信あり・施設の確認は未確認"
        out.append({"line_id": line["line_id"], "patient_id": line["patient_id"],
                    "version": line["version"], "status": status, "note": note,
                    "wording": {"unconfirmed": "確認はまだありません",
                                "reaction_unmatched": "返信あり・施設の確認は未確認",
                                "confirmed": "施設からの反応があります"}[status]})
    return {"lines": out,
            "note": "「反応があった」「内容を確認した」「実施した」は別の事実です。"
                    "反応のある行でも内容の理解や実施は推定しません。情報不足の行を「未読」と断定しません。"}
