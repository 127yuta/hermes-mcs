"""取込の健全さの規則（#689）。台帳を読むだけで書かない。

- 止まっている: ジョブが回っていない／回っているがファイルが来ない／設定で止めているを分けて出す
- 件数が急に減った: 直近の営業日を過去数週の同じ曜日と比べる。休みの日と連休は比べる対象から外し、
  使い始め（比べる元が少ない間）は出さない
- 解析できない記録が増えた: 「取り込めない」の割合がしきい値を超えた。理由の符号ごとの件数を添える
- 待ちがたまっている: 結び待ち・確かめ待ち・前の記録を待つ訂正が決めた日数を超える件数
- 取込を有効にしていない環境ではお知らせを1つも出さない
- お知らせの行は件数と時刻だけ。ファイルの名前・患者の名前・薬の名前は出さない
- 「届いていない」との区別のために「どの時刻までの分を受け終えたか」を返す。
  記録が無いことを処方が出ていないことの根拠にしない"""
from __future__ import annotations

from datetime import timedelta

DEFAULTS = {"stalled_hours": 26, "compare_weeks": 4, "volume_drop_ratio": 0.3,
            "unparseable_ratio": 0.2, "backlog_days": 5, "warmup_weeks": 2}


def health(intakes, today, config=None, holidays=(), vacations=()):
    """intakes: [{name, enabled, last_success_at (date or None), job_heartbeats (dateの集合),
    daily_counts: {date: count}, unparseable: {code: count}, total_records, waiting: [{"days": n}]}]。
    config: しきい値。返り値は取込ごとの状態の一覧。"""
    cfg = {**DEFAULTS, **(config or {})}
    out = []
    for intake in intakes:
        if not intake.get("enabled", True):
            out.append({"name": intake["name"], "notices": [], "disabled": True,
                        "note": "設定で止めています"})
            continue
        notices = []
        last = intake.get("last_success_at")
        beats = intake.get("job_heartbeats", set())
        if last is not None and (today - last).days * 24 >= cfg["stalled_hours"]:
            if today in beats or (today - timedelta(days=1)) in beats:
                notices.append({"kind": "no_files", "severity": "heavy",
                                "wording": "ジョブは回っていますがファイルが来ていません"})
            else:
                notices.append({"kind": "job_stopped", "severity": "heavy",
                                "wording": "取込のジョブが回っていません"})
        elif last is None:
            notices.append({"kind": "job_stopped", "severity": "heavy",
                            "wording": "取込のジョブが回っていません"})

        counts = intake.get("daily_counts", {})
        skip = set(holidays) | set(vacations)
        recent_days = [d for d in counts if d not in skip and 0 <= (today - d).days <= 7]
        warmup = len({(today - d).days // 7 for d in counts}) < cfg["warmup_weeks"]
        dropped = False
        for d in recent_days:
            past = [counts[d - timedelta(weeks=w)] for w in range(1, cfg["compare_weeks"] + 1)
                    if (d - timedelta(weeks=w)) in counts and (d - timedelta(weeks=w)) not in skip]
            if past and sum(past) / len(past) > 0 and counts[d] < (sum(past) / len(past)) * cfg["volume_drop_ratio"]:
                dropped = True  # 同じ曜日と比べて急に減った営業日がある
                break
        if dropped and not warmup:
            notices.append({"kind": "volume_drop", "severity": "light",
                            "wording": "件数が急に減っています"})

        total = intake.get("total_records") or 0
        unparsed = sum((intake.get("unparseable") or {}).values())
        if total > 0 and unparsed / total >= cfg["unparseable_ratio"]:
            notices.append({"kind": "unparseable_rise", "severity": "light",
                            "wording": "解析できない記録が増えています。形式の版が変わった疑いがあります",
                            "by_code": dict(intake.get("unparseable") or {})})

        long_waiting = sum(1 for w in intake.get("waiting", []) if w.get("days", 0) >= cfg["backlog_days"])
        if long_waiting:
            notices.append({"kind": "backlog", "severity": "light",
                            "wording": "確かめを待つものがたまっています", "count": long_waiting})
        out.append({"name": intake["name"], "notices": notices, "disabled": False})
    return {"intakes": out,
            "note": "件数と時刻だけを出します。記録が無いことを、処方が出ていないことの根拠にしません"}


def received_until(db, source):
    """どの時刻までの分を受け終えたか。#627/#637 が「届いていない」と「確かめられない」を分けるために使う。"""
    row = db.execute("SELECT max(received_at) FROM import_batches WHERE source=? AND state='parsed'",
                     (source,)).fetchone()
    return {"source": source, "received_until": row[0],
            "note": "取込が止まっている間は「届いていない」ではなく「確かめられない」と出してください"}


def wording_is_clean(notice):
    """お知らせの行にファイルの名前・患者の名前・薬の名前が入らないことの検査。"""
    text = str(notice)
    return not any(x in text for x in (".csv", ".dat", ".xml", "様", "錠"))
