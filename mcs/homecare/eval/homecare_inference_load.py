"""承認された昼夜の時間帯に合成負荷をかけ、待ち時間と新着への影響を集計する。"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import select
import signal
from statistics import median
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import _mcs_path  # noqa: F401

import homecare_inference_bench as bench
from mcs_util import HOME, canonical, payload_hash
import safe_io
from site_time import JST


def _valid(n):
    return type(n) in (float, int) and math.isfinite(n) and n >= 0


def summarize(period, waits, states, observations, baseline, stop):
    ordered = sorted(waits)
    return dict(period=period, calls=len(states), observed=len(waits), stop=stop,
                median_s=median(waits) if waits else None,
                p95_s=ordered[math.ceil(len(waits) * .95) - 1] if waits else None,
                busy_ratio=states.count("busy") / len(states) if states else None,
                baseline_delay_s=baseline[0], baseline_background=baseline[1],
                delay_increase_s=[lag - baseline[0] for lag, _ in observations],
                background_drop=[baseline[1] - count for _, count in observations])


def measure(baseline, observe, send, *, confirm, reason, now, sleep, stopped):
    """At most one attempt per ten-minute observation. Never queue another behind a delayed tick."""
    bench.human(confirm, reason)
    start = now()
    period = bench.window(start)
    bench.require(period and all(_valid(n) for n in baseline))
    end = start.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    waits, states, observations = [], [], []
    stop = "window"
    while not stopped():
        try:
            lag, count = observe()
        except (EOFError, ValueError):
            stop = "missing"
            break
        if not _valid(lag) or not _valid(count):
            stop = "missing"
            break
        observations.append((lag, count))
        if lag > baseline[0]:
            stop = "delayed"
            break
        current = now()
        if stopped() or current < start or (end - current).total_seconds() <= bench.contract.LIMIT + 30:
            break
        state, wait = send(len(states))
        states.append(state)
        if _valid(wait):
            waits.append(wait)
        if state not in ("done", "busy", "invalid") or not _valid(wait):
            stop = "unavailable"
            break
        due = min(current + timedelta(minutes=10), end)
        while not stopped() and (remaining := (due - now()).total_seconds()) > 0:
            sleep(min(remaining, 1))
        if len(states) >= 6 or now() >= end:
            break
    return summarize(period, waits, states, observations, baseline, "cancelled" if stopped() else stop)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--purpose", default="sample.sort")
    parser.add_argument("--confirm-human", action="store_true")
    parser.add_argument("--reason", required=True)
    parser.add_argument("--baseline-delay", required=True, type=float)
    parser.add_argument("--baseline-background", required=True, type=int)
    args = parser.parse_args()
    bench.human(args.confirm_human, args.reason)
    baseline = (args.baseline_delay, args.baseline_background)
    start = datetime.now(JST)
    bench.require(bench.window(start) and all(_valid(n) for n in baseline))
    purpose, rows, digest, _ = bench.load(args.purpose)
    endpoint = bench.target()
    folder = Path(HOME) / "data/homecare_inference/load"
    safe_io.make_private_dirs(folder)
    receipt = dict(at=int(start.timestamp()), reason=payload_hash(args.reason), corpus=digest,
                   contract=purpose.digest(), model=payload_hash(endpoint[1]), period=bench.window(start))
    key = payload_hash(receipt)
    safe_io.publish_new_bytes(folder / (key + ".receipt.json"), canonical(receipt))
    cancelled = False

    def stop(*_):
        nonlocal cancelled
        cancelled = True

    def observe():
        print("新着の開始までの秒数と直近10分の背景処理件数を空白で区切って入力（空行で終了）> ", end="", flush=True)
        while not select.select([sys.stdin], [], [], 1)[0]:
            if cancelled or bench.window(datetime.now(JST)) != receipt["period"]:
                raise EOFError
        line = sys.stdin.readline()
        lag, count = line.split()
        return float(lag), int(count)

    def send(i):
        waits = []
        index = i % len(rows)
        state, _ = bench.invoke(args.purpose, index, purpose, rows[index], digest, endpoint,
                                confirm=args.confirm_human, reason=args.reason, waits=waits)
        return state, waits[0] if waits else None

    # Ctrl-C prevents the next attempt without terminating an in-flight HTTP child.
    signal.signal(signal.SIGINT, stop)
    result = measure(baseline, observe, send, confirm=args.confirm_human, reason=args.reason,
                     now=lambda: datetime.now(JST), sleep=time.sleep, stopped=lambda: cancelled)
    safe_io.publish_new_bytes(folder / (key + ".json"), canonical(result))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("measurement_failed")
