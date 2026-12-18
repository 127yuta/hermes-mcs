"""The last-day local-LLM block in health: counted from synthetic log lines, carried between
counts, validated by the watcher and shown only as reference lines beside another alert."""
import json
from pathlib import Path

import pytest

import health_alert_text
import health_report
import health_watch

MARK = "SYNTHETIC-SECRET-本文-0000"


def _block(**overrides):
    block = {"window_s": 86400, "counted_at": 900.0, "status": "recorded", "bytes_read": 10,
             "routes": {"semantic.summary": {"calls": 60, "length": 15, "length_rate": 0.25,
                                             "threshold": 0.196},
                        "extract": {"calls": 9, "length": 0, "length_rate": 0.0, "threshold": 0.033}},
             "length_rate_high": ["semantic.summary"], "slot_ctx": 8192,
             "slot_ctx_expected": 16384, "slot_ctx_mismatch": True, "source": "abc"}
    block.update(overrides)
    return block


def test_watcher_keeps_the_well_formed_block_beside_an_unchanged_verdict(tmp_path):
    path = Path(tmp_path) / "health.json"
    path.write_text(json.dumps({"overall": "ok", "at": 990, "state_reasons": [],
                                "llm_calls_24h": _block()}))
    report = health_watch.classify_health(str(path), now=1000.0, deadline_s=900)
    assert report["status"] == "ok"
    assert report["llm_calls"] == {"length_rate_high": {"semantic.summary": {"calls": 60, "length": 15}},
                                   "slot_ctx_mismatch": True, "slot_ctx": 8192,
                                   "slot_ctx_expected": 16384, "partial": False}


@pytest.mark.parametrize("block", [
    None, "recorded", _block(status="unknown"), _block(routes=[]), _block(length_rate_high="x"),
    _block(length_rate_high=[MARK]), _block(length_rate_high=["extract.missing"]),
    _block(routes={"semantic.summary": {"calls": 2, "length": 5}}),
    _block(routes={"semantic.summary": {"calls": True, "length": 0}}),
    _block(slot_ctx=MARK), _block(slot_ctx_mismatch="yes"), _block(slot_ctx_mismatch=False),
])
def test_watcher_drops_a_malformed_block(block):
    assert health_watch._llm_calls_block(block) is None


def test_watcher_keeps_an_unobserved_slot_length_unknown():
    block = health_watch._llm_calls_block(_block(length_rate_high=[], slot_ctx=None,
                                                 slot_ctx_mismatch=None, status="partial"))
    assert block == {"length_rate_high": {}, "slot_ctx_mismatch": None, "slot_ctx": None,
                     "slot_ctx_expected": None, "partial": True}


def test_alert_text_adds_reference_lines_only_to_an_alert():
    llm = health_watch._llm_calls_block(_block(status="partial"))
    base = {"status": "degraded", "alert": True, "disk_alert": False, "disk_low": False,
            "state_reasons": ["stage_errors"], "last_ok_at": 0, "health_at": 3600}
    lines = health_alert_text._alert_lines({**base, "llm_calls": llm})
    assert "参考: 過去24時間にLLMの出力が上限で止まった割合が高い処理（ログの一部だけを集計）: " \
           "semantic.summary 15/60回" in lines
    assert any(line.startswith("参考: LLMサーバのスロット長 8192 token") for line in lines)
    assert lines[-1] == "コード: degraded stage_errors"
    assert health_alert_text._alert_lines({**base, "llm_calls": None}) == \
        health_alert_text._alert_lines(base)
    quiet = {**base, "alert": False, "status": "ok", "state_reasons": [], "llm_calls": llm}
    assert health_alert_text._alert_lines(quiet) == []


def _log(data_dir, lines):
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "mcs.log").write_bytes(b"".join(line + b"\n" for line in lines))


def _length_stop(route, ts):
    return json.dumps({"event": "local_llm_call", "ts": ts, "route": route, "status": 200,
                       "finish_reason": "length", "predicted_n": 8, "cap": 8},
                      separators=(",", ":"), sort_keys=True).encode()


def test_health_counts_the_log_and_carries_the_count_for_the_same_ledger(tmp_path, monkeypatch):
    import time
    now = time.time()
    _log(tmp_path, [_length_stop("semantic.summary", now - 60) for _ in range(60)])
    previous = {}
    monkeypatch.setattr(health_report, "prev_health", lambda: previous)
    block = health_report.llm_calls_health(str(tmp_path), now, "ledger-a", 5.0)
    assert block["status"] == "recorded" and block["source"] == "ledger-a"
    assert block["length_rate_high"] == ["semantic.summary"]
    previous["llm_calls_24h"] = block
    (tmp_path / "mcs.log").write_bytes(b"")
    assert health_report.llm_calls_health(str(tmp_path), now + 60, "ledger-a", 5.0) is block
    fresh = health_report.llm_calls_health(str(tmp_path), now + 60, "ledger-b", 5.0)
    assert fresh["routes"] == {} and fresh["source"] == "ledger-b"
    later = health_report.llm_calls_health(str(tmp_path), now + health_report.LLM_CALLS_COUNT_S,
                                           "ledger-a", 5.0)
    assert later["routes"] == {}


def test_health_with_no_time_left_reports_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(health_report, "prev_health", lambda: {})
    block = health_report.llm_calls_health(str(tmp_path), 1000.0, "ledger-a", 0.0)
    assert block == {"status": "unknown", "reason": "observation_limit", "counted_at": 1000.0,
                     "source": "ledger-a"}
