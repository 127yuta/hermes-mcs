"""llm_call_report: numbers and fixed codes only, from synthetic log lines."""
import json

import pytest

import llm_call_report

MARK = "SYNTHETIC-SECRET-本文-0000"


def _call(route, prompt_ms, predicted_ms, *, prompt_n=10, cache_n=30, ts=100.0, **extra):
    return json.dumps({"event": "local_llm_call", "ts": ts, "route": route, "seconds": 1.5,
                       "status": 200, "prompt_n": prompt_n, "cache_n": cache_n,
                       "predicted_n": 5, "prompt_ms": prompt_ms, "predicted_ms": predicted_ms,
                       "finish_reason": "stop", **extra}).encode()


def test_routes_quantiles_cache_ratio_and_prompt_share():
    lines = [_call("extract", 100.0, 300.0), _call("extract", 200.0, 200.0),
             _call("extract", 300.0, 100.0, prompt_n=20, cache_n=0),
             _call("semantic.facts", 50.0, 50.0)]
    report = llm_call_report.summarize(lines)
    extract = report["local_llm_call"]["extract"]
    assert extract["calls"] == 3
    assert extract["prompt_ms"] == {"n": 3, "p50": 200.0, "p90": 300.0, "p99": 300.0, "max": 300.0}
    assert extract["prompt_ms_sum"] == 600.0 and extract["predicted_ms_sum"] == 600.0
    assert extract["prompt_share"] == 0.5 and extract["prompt_share_calls"] == 3
    # the shared _llm_call_stats ratio: 60 / (60 + 40)
    assert extract["prompt_n"] == 40 and extract["cache_n"] == 60
    assert extract["cache_hit_ratio"] == 0.6
    assert extract["finish_reason"]["stop"] == 3 and extract["status"]["2xx"] == 3
    assert report["local_llm_call"]["semantic.facts"]["calls"] == 1


def test_failed_calls_keep_codes_and_leave_timings_unobserved():
    lines = [json.dumps({"event": "local_llm_call", "ts": 1.0, "route": "ocr", "seconds": 0.1,
                         "status": None, "prompt_n": None, "cache_n": None, "predicted_n": None,
                         "prompt_ms": None, "predicted_ms": None, "finish_reason": None,
                         "error": "not_sent"})]
    ocr = llm_call_report.summarize(lines)["local_llm_call"]["ocr"]
    assert ocr["errors"]["not_sent"] == 1 and ocr["status"]["none"] == 1
    assert ocr["prompt_ms"] == {"n": 0, "p50": None, "p90": None, "p99": None, "max": None}
    assert ocr["cache_hit_ratio"] is None and ocr["prompt_share"] is None


def test_extract_pass_repairs_by_lane():
    issues = {"ev": 2, "items": 1, "reasons": 0, "labs": 0, "events": 0, "vitals": 0,
              "structure": 1, "completeness": 0, "thin": 0}
    passes = [{"done": 3, "lane": 2, "pids": [987654], "ts": 5.0,
               "llm_calls": {"calls": 6, "first_calls": 4, "repair_calls": 2, "repair_wins": 1,
                             "repair_issues": issues}},
              {"done": 1, "lane": 2, "pids": [987655], "ts": 6.0,
               "llm_calls": {"calls": 4, "first_calls": 4, "repair_calls": 0, "repair_wins": 0}}]
    report = llm_call_report.summarize([json.dumps(p, ensure_ascii=False).encode() for p in passes])
    lane = report["extract_passes"]["lane2"]
    assert lane["passes"] == 2 and lane["calls"] == 10
    assert lane["repair_rate"] == 0.25 and lane["repair_win_rate"] == 0.5
    assert lane["repair_issues"]["ev"] == 2 and lane["repair_issues"]["structure"] == 1
    assert "987654" not in json.dumps(report)


def test_text_mixed_into_input_never_reaches_output(capsys, tmp_path):
    log = tmp_path / "mcs.log"
    lines = [
        _call(MARK, 1.0, 2.0),                              # unknown route
        _call("12345", 1.0, 2.0),                           # digits-only route
        _call("extract", 1.0, 2.0, prompt=MARK, body=MARK, error=MARK, finish_reason=MARK),
        MARK.encode(),                                      # non-JSON line
        json.dumps({"lane": 1, "pids": [MARK], "note": MARK,
                    "llm_calls": {"calls": 1, MARK: 3, "repair_issues": {MARK: 9, "ev": 1}}},
                   ensure_ascii=False).encode(),
        json.dumps({"lane": MARK, "llm_calls": {"calls": 1}}).encode(),
        b'{"event":"local_llm_call","route":"extract","prompt_ms":1' + b"0" * 400 + b"}",
        b'{"event":"local_llm_call","route":"extract","prompt_ms":' + b"9" * 5000 + b"}",
    ]
    log.write_bytes(b"\n".join(lines) + b"\n")
    for flag in ([], ["--json"]):
        assert llm_call_report.main([str(log), *flag]) == 0
        out = capsys.readouterr().out
        assert MARK not in out and "12345" not in out
    report = llm_call_report.summarize(lines)
    assert set(report["local_llm_call"]) == {"other", "extract"}
    assert report["local_llm_call"]["other"]["calls"] == 2
    assert report["local_llm_call"]["extract"]["errors"]["other"] == 1
    # the unrecognized finish reason and the timing-only record without one
    assert report["local_llm_call"]["extract"]["finish_reason"]["none"] == 2
    assert set(report["extract_passes"]) == {"lane1", "other"}
    assert report["input"]["unreadable"] == 2   # the non-JSON line and the over-long integer
    assert report["local_llm_call"]["extract"]["calls"] == 2
    assert report["local_llm_call"]["extract"]["prompt_ms"]["n"] == 1   # 1e400 is out of range


def test_reads_lines_written_by_the_wire_recorder(monkeypatch):
    import local_llm
    written = []
    monkeypatch.setattr(local_llm, "_emit_call_record",
                        lambda record: written.append(json.dumps(record, sort_keys=True)))
    raw = json.dumps({"choices": [{"finish_reason": "length", "message": {"content": MARK}}],
                      "timings": {"prompt_n": 30, "cache_n": 10, "predicted_n": 4,
                                  "prompt_ms": 40.0, "predicted_ms": 60.0}}).encode()
    with local_llm.call_route("extract.repair"):
        local_llm._record_wire_call(0.0, {"messages": [{"role": "user", "content": MARK}]},
                                    status=200, raw=raw)
    report = llm_call_report.summarize(written)
    repair = report["local_llm_call"]["extract.repair"]
    assert repair["calls"] == 1 and repair["finish_reason"]["length"] == 1
    assert repair["cache_hit_ratio"] == 0.25 and repair["prompt_share"] == 0.4
    assert MARK not in json.dumps(report)


def test_time_window_and_unreadable_file(capsys, tmp_path):
    lines = [_call("extract", 1.0, 1.0, ts=10.0), _call("extract", 1.0, 1.0, ts=20.0)]
    report = llm_call_report.summarize(lines, since=15.0)
    assert report["local_llm_call"]["extract"]["calls"] == 1
    assert llm_call_report.main([str(tmp_path / "missing.log")]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "log_unreadable"


def test_overflowing_sums_stay_null_and_json_is_strict(capsys, tmp_path):
    log = tmp_path / "mcs.log"
    log.write_bytes(_call("extract", 1e308, 1e308) + b"\n" + _call("extract", 1e308, 1e308) + b"\n")
    assert llm_call_report.main([str(log), "--json"]) == 0
    report = json.loads(capsys.readouterr().out,
                        parse_constant=lambda name: pytest.fail(f"non-JSON constant {name}"))
    extract = report["local_llm_call"]["extract"]
    assert extract["prompt_share"] is None and extract["prompt_ms_sum"] is None
    assert extract["prompt_ms"]["max"] == 1e308


def test_long_lines_are_read_in_bounded_chunks(monkeypatch, tmp_path):
    log = tmp_path / "mcs.log"
    good = _call("ocr", 1.0, 1.0)
    monkeypatch.setattr(llm_call_report, "MAX_LINE_BYTES", len(good) + 1)
    log.write_bytes(b"x" * 10_000 + b"\n" + good + b"\n" + b"y" * 10_000)
    chunks = list(llm_call_report._iter_files([str(log)]))
    assert max(map(len, chunks)) <= len(good) + 2
    report = llm_call_report.summarize(chunks)
    assert report["input"]["oversized"] == 2
    assert report["local_llm_call"]["ocr"]["calls"] == 1
