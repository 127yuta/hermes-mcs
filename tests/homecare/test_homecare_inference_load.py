"""偽時計と数値だけのスタブで測定時間・中止・集計を確かめる。"""
from datetime import datetime, timedelta

import pytest

import homecare_inference_load as load
from site_time import JST


def run(hour, *, confirm=True, observations=((2, 10), (1, 8), (3, 7))):
    clock = [datetime(2026, 1, 1, hour, tzinfo=JST)]
    samples = iter(observations)
    def sleep(seconds):
        clock[0] += timedelta(seconds=seconds)
    def send(index):
        return [("done", 1), ("busy", 20)][index]
    return load.measure((2, 10), lambda: next(samples), send, confirm=confirm, reason="合成確認",
                        now=lambda: clock[0], sleep=sleep, stopped=lambda: False)


@pytest.mark.parametrize("hour,period", [(11, "day"), (21, "night")])
def test_measure(hour, period):
    result = run(hour)
    assert result["period"] == period and result["stop"] == "delayed"
    assert result["calls"] == 2 and result["busy_ratio"] == .5
    assert result["median_s"] == 10.5 and result["p95_s"] == 20
    assert result["background_drop"] == [0, 2, 3] and result["delay_increase_s"] == [0, -1, 1]


def test_refusals():
    for hour in (10, 12, 20, 22):
        with pytest.raises(ValueError):
            run(hour)
    with pytest.raises(ValueError):
        run(11, confirm=False)
    assert run(11, observations=[(10, 1)])["calls"] == 0
    assert run(21, observations=[(float("nan"), 1)])["stop"] == "missing"
