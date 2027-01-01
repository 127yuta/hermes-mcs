"""滞在時間の実績の読取り（#671）。

onsite_at と visit_finished_at の差を、同一患者・種類ごとに中央値・ばらつき・件数・除外数で返す。
除外は黙って捨てず理由つきで数える: 時刻なし、負、8時間を超えるもの（押し忘れの疑い——実際に
8時間いたかは分からないので中央値には入れない）。同行は別集計。予定時刻を実績に混ぜない。
職員別のランキング・GPS の追跡・予定の自動変更はしない。記録が足りなければ推定は見送る。"""
from __future__ import annotations

MAX_PLAUSIBLE_MINUTES = 8 * 60


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n % 2:
        return ordered[n // 2]
    return (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def durations(db, *, since=None, until=None):
    """完了した訪問の滞在時間の読取り。対象期間と除外の内訳を必ず返す。

    since/until は visit_finished_at の epoch 秒の範囲（未来の実績を学習に混ぜないための境界）。"""
    rows = db.execute(
        "SELECT e.episode_id, e.patient_id, e.onsite_at, e.visit_finished_at, e.accompanying, v.kind"
        " FROM pharmacy_visit_episodes e JOIN visits v ON v.visit_id = e.visit_id"
        " WHERE e.phase = 'visit_finished'").fetchall()
    excluded = {"missing_times": 0, "negative": 0, "over_8h": 0, "out_of_period": 0}
    groups = {}
    for row in rows:
        if row["onsite_at"] is None or row["visit_finished_at"] is None:
            excluded["missing_times"] += 1
            continue
        if since is not None and row["visit_finished_at"] < since:
            excluded["out_of_period"] += 1
            continue
        if until is not None and row["visit_finished_at"] >= until:
            excluded["out_of_period"] += 1
            continue
        minutes = (row["visit_finished_at"] - row["onsite_at"]) / 60
        if minutes < 0:
            excluded["negative"] += 1
            continue
        if minutes > MAX_PLAUSIBLE_MINUTES:
            excluded["over_8h"] += 1  # 押し忘れの疑い。実時間かは分からないので中央値に入れない
            continue
        key = (row["patient_id"], row["kind"], "yes" if row["accompanying"] == "yes" else "no")
        groups.setdefault(key, []).append(minutes)
    items = []
    for (patient_id, kind, accompanying), minutes in sorted(groups.items()):
        items.append({"patient_id": patient_id, "kind": kind, "accompanying": accompanying,
                      "count": len(minutes), "median_minutes": round(_median(minutes), 1),
                      "min_minutes": round(min(minutes), 1), "max_minutes": round(max(minutes), 1)})
    return {"items": items, "excluded": excluded, "excluded_total": sum(excluded.values()),
            "note": "実績の読取りです。推定の出所と除外数を確かめてから使います。"
                    "予定や処方を自動で変更しません。同行は別の集計です。",
            "insufficient": [item for item in items if item["count"] < 3],
            "insufficient_note": "件数が3件未満の組は標本が足りません。見込みには使わず手動の設定に従ってください。"}
