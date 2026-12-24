"""処方入力の秒数と打鍵数をそれぞれ度数だけで持つ。"""
from __future__ import annotations

from homecare_records import require_actor

ORIGINS = {"blank": "空から", "previous": "前回Do", "list": "一覧から", "copy": "この処方から"}
MODES = {"": "", "same": "同じ内容", "days": "日数だけ違う", "edit": "変わった所を直す"}


def count_tx(db, sample):
    if not db.in_transaction:
        raise RuntimeError("entry counts outside transaction")
    if not isinstance(sample, dict) or sample.keys() != {"origin", "mode", "seconds", "keys"}:
        return
    origin, mode = sample["origin"], sample["mode"]
    if (not isinstance(origin, str) or origin not in ORIGINS or not isinstance(mode, str) or mode not in MODES
            or mode and origin not in ("previous", "list")
            or any(type(sample[k]) is not int or not 0 <= sample[k] <= maximum
                   for k, maximum in (("seconds", 86400), ("keys", 100000)))):
        return
    db.executemany("INSERT INTO pharmacy_rx_entry_stats(origin,mode,metric,amount,frequency) VALUES (?,?,?,?,1) "
                   "ON CONFLICT(origin,mode,metric,amount) DO UPDATE SET frequency=frequency+1",
                   [(origin, mode, metric, sample[metric]) for metric in ("seconds", "keys")])


def _median(bins, count):
    if count < 5:
        return None
    seen = 0
    lower = None
    for amount, frequency in bins:
        seen += frequency
        if lower is None and seen > (count - 1) // 2:
            lower = amount
        if seen > count // 2:
            return (lower + amount) / 2


def summary(db, actor, allowed):
    require_actor(db, actor, admin=True)
    if allowed is not None:
        raise ValueError("project_not_allowed")
    groups = {}
    for origin, mode, metric, amount, frequency in db.execute(
            "SELECT origin,mode,metric,amount,frequency FROM pharmacy_rx_entry_stats ORDER BY origin,mode,metric,amount"):
        bins = groups.setdefault((origin, mode), {"seconds": [], "keys": []})
        bins[metric].append((amount, frequency))
    items = []
    for (origin, mode), bins in groups.items():
        count = sum(n for _, n in bins["seconds"])
        items.append({"label": "・".join(filter(None, [ORIGINS[origin], MODES[mode]])), "count": count,
                      "seconds": _median(bins["seconds"], count), "keys": _median(bins["keys"], count)})
    return items
