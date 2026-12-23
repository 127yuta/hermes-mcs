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


def _shaped(route="semantic.summary", *, finish="stop", cap=2048, predicted_n=100, fmt="schema",
            prompt_chars=300, prompt_n=50, cache_n=100, ts=100.0, **extra):
    return json.dumps({"event": "local_llm_call", "ts": ts, "route": route, "seconds": 1.0,
                       "status": 200, "prompt_n": prompt_n, "cache_n": cache_n,
                       "predicted_n": predicted_n, "prompt_ms": 1.0, "predicted_ms": 2.0,
                       "finish_reason": finish, "cap": cap, "fmt": fmt, "schema": "mcs_extract",
                       "prompt_chars": prompt_chars, "slot": 1, **extra},
                      separators=(",", ":"), sort_keys=True).encode()


def test_request_shape_rates_formats_caps_and_repetition():
    lines = [_shaped(finish="length", predicted_n=2048, repeat_ratio=0.9, slot_ctx=16384, ts=1.0),
             _shaped(predicted_n=10, fmt="object", cap=4096, slot_ctx=8192, ts=3.0),
             _shaped(fmt="plain", cap=None, prompt_chars=None, slot_ctx=16384, ts=2.0),
             _shaped(finish="length", predicted_n=2048, repeat_ratio=0.1, ts=4.0)]
    report = llm_call_report.summarize(lines)
    summary = report["local_llm_call"]["semantic.summary"]
    assert summary["length_rate"] == 0.5 and summary["length_share_of_finished"] == 0.5
    assert summary["cap_hit_rate"] == round(2 / 3, 4) and summary["cap_hit_calls"] == 3
    assert summary["predicted_n"]["max"] == 2048
    # 900 characters over (50 + 100) * 3 prompt tokens
    assert summary["chars_per_token"] == 2.0 and summary["chars_per_token_calls"] == 3
    assert summary["formats"] == {"schema": 2, "object": 1, "plain": 1, "other": 0, "none": 0}
    assert summary["caps"] == {"2048": 2, "4096": 1}
    assert summary["repeat_ratio"]["n"] == 2 and summary["repeat_ratio"]["max"] == 0.9
    # the slot length of the newest record that carried one, and every value seen
    assert report["slot_ctx"] == {"last": 8192, "values": {"8192": 1, "16384": 2}}


@pytest.mark.parametrize("field,value", [
    ("cap", True), ("cap", 0), ("cap", "2048"), ("fmt", MARK), ("prompt_chars", -1),
    ("prompt_chars", 1.5), ("repeat_ratio", 2.0), ("repeat_ratio", MARK), ("slot_ctx", MARK),
])
def test_malformed_shape_fields_are_unobserved_and_never_copied(field, value):
    report = llm_call_report.summarize([_shaped(**{field: value})])
    summary = report["local_llm_call"]["semantic.summary"]
    assert summary["calls"] == 1
    assert MARK not in json.dumps(report, ensure_ascii=False)
    if field == "cap":
        assert summary["caps"] == {} and summary["cap_hit_calls"] == 0
    if field == "fmt":
        assert summary["formats"]["none"] == 1
    if field == "prompt_chars":
        assert summary["chars_per_token_calls"] == 0
    if field == "repeat_ratio":
        assert summary["repeat_ratio"]["n"] == 0
    if field == "slot_ctx":
        assert report["slot_ctx"] == {"last": None, "values": {}}


def test_records_without_the_request_shape_still_report():
    summary = llm_call_report.summarize([_call("extract", 1.0, 1.0)])["local_llm_call"]["extract"]
    assert summary["length_rate"] == 0.0 and summary["cap_hit_rate"] is None
    assert summary["formats"]["none"] == 1 and summary["caps"] == {}


def _write_log(path, lines, mtime=None):
    path.write_bytes(b"".join(line + b"\n" for line in lines))
    if mtime is not None:
        import os
        os.utime(path, (mtime, mtime))


def test_recent_call_lines_reads_live_log_then_recent_copies_once(tmp_path):
    import os
    import time
    now = time.time()
    backups = tmp_path / "mcs-log-backups"
    backups.mkdir()
    newest, older = _shaped(ts=now - 10), _shaped(ts=now - 5000)
    # two records with the same bytes are two calls
    _write_log(tmp_path / "mcs.log", [b'{"done": 1}', newest, b"plain text", newest])
    _write_log(backups / ("a" * 32 + ".bin"), [older], mtime=now - 100)
    _write_log(backups / ("b" * 32 + ".bin"), [_shaped(ts=now - 999999)], mtime=now - 200000)
    # the live file seen again under a copy's name (a rotation rename) is read once
    os.link(tmp_path / "mcs.log", backups / ("c" * 32 + ".bin"))
    (backups / "note.txt").write_text("x")
    lines, info = llm_call_report.recent_call_lines(str(tmp_path), now - 86400)
    assert lines == [newest, newest, older]
    assert info["files"] == 2 and info["complete"] is True and info["log"] == "present"
    assert info["bytes_read"] == sum(os.path.getsize(p) for p in (tmp_path / "mcs.log",
                                                                  backups / ("a" * 32 + ".bin")))


def test_recent_call_lines_keeps_the_newest_bytes_under_the_bound(tmp_path):
    rows = [_shaped(ts=float(n)) for n in range(50)]
    _write_log(tmp_path / "mcs.log", rows)
    lines, info = llm_call_report.recent_call_lines(str(tmp_path), 0, max_bytes=len(rows[0]) * 5)
    assert info["complete"] is False
    assert lines and lines[-1] == rows[-1] and len(lines) < 5
    lines, info = llm_call_report.recent_call_lines(str(tmp_path / "absent"), 0)
    assert lines == [] and info["log"] == "missing"


def _calls(route, total, length, now):
    return ([_shaped(route, finish="length", ts=now - 60) for _ in range(length)]
            + [_shaped(route, ts=now - 60) for _ in range(total - length)])


def test_health_block_flags_high_length_share_and_slot_mismatch(tmp_path):
    import time
    now = time.time()
    lines = (_calls("semantic.summary", 60, 15, now)       # 25% > max(19.6%, 11.8%)
             + _calls("patient_context.scan", 40, 30, now)  # high but under 50 calls
             + _calls("extract", 100, 2, now)               # 2% under 3.3%
             + _calls("semantic.facts", 50, 5, now - 90000)  # outside the window
             + [_shaped("ocr", slot_ctx=8192, ts=now - 30)])
    _write_log(tmp_path / "mcs.log", lines)
    block = llm_call_report.health_block(str(tmp_path), now)
    assert block["status"] == "recorded"
    assert block["length_rate_high"] == ["semantic.summary"]
    assert block["routes"]["semantic.summary"] == {"calls": 60, "length": 15, "length_rate": 0.25,
                                                   "threshold": 0.196}
    assert "semantic.facts" not in block["routes"]
    assert block["slot_ctx"] == 8192 and block["slot_ctx_mismatch"] is True
    assert block["slot_ctx_expected"] == 16384


def test_health_block_keeps_only_request_counts_and_times_for_the_office(tmp_path):
    now = 1_800_000_000
    lines = [_call("extract", 1, 1, ts=now - seconds, status=status, error=error)
             for seconds, status, error in ((5, 200, None), (2, None, "not_sent"), (6, 500, None), (4, 302, None),
                                            (3, None, "transport"), (1, None, "unknown"), (90000, 200, None))]
    _write_log(tmp_path / "mcs.log", lines)
    block = llm_call_report.health_block(str(tmp_path), now)
    assert block["activity"] == {"responded": 1, "failed": 3, "not_sent": 1, "unknown": 1,
                                 "last_at": now - 1, "last_response_at": now - 5}


def test_health_block_without_a_log_is_unknown(tmp_path):
    block = llm_call_report.health_block(str(tmp_path), 1000.0)
    assert block["status"] == "unknown" and block["reason"] == "log_missing"
    assert block["length_rate_high"] == [] and block["slot_ctx_mismatch"] is None


def test_health_block_excludes_legacy_import_snapshots_but_counts_rotated_archives(tmp_path):
    import os
    import time
    import run_log
    now = time.time()
    os.chmod(tmp_path, 0o700)
    legacy = tmp_path / "run.log"
    imported = _shaped("extract", ts=now - 60)
    _write_log(legacy, [imported])
    os.chmod(legacy, 0o600)
    assert run_log.migrate(str(tmp_path), ["run.log"])["imported"] == ["run.log"]
    block = llm_call_report.health_block(str(tmp_path), now)
    assert block["routes"]["extract"]["calls"] == 1

    # Rotating moves mcs.log into mcs-log-backups; the rotated copy is counted once,
    # while the retained legacy import snapshot stays excluded.
    run_log.enable_rotation(str(tmp_path), legacy_writers_closed=True)
    assert run_log.rotate(str(tmp_path), max_bytes=1)["rotated"] is True
    run_log.append(str(tmp_path), _shaped("extract", ts=now - 30) + b"\n")
    block = llm_call_report.health_block(str(tmp_path), now)
    assert block["routes"]["extract"]["calls"] == 2


def test_recent_call_lines_keeps_an_aligned_first_record_and_skips_a_cut_one(tmp_path):
    row = _shaped(ts=10)
    _write_log(tmp_path / "mcs.log", [b"older", row, row])
    for delta, expected in ((-1, [row]), (0, [row, row]), (1, [row, row])):
        size = (len(row) + 1) * 2 + delta
        lines, info = llm_call_report.recent_call_lines(str(tmp_path), 0, max_bytes=size)
        assert lines == expected
        assert info["bytes_read"] == size and not info["complete"]


def test_recent_call_lines_stops_within_one_file(tmp_path, monkeypatch):
    row = _shaped(ts=10)
    _write_log(tmp_path / "mcs.log", [row, row])
    ticks = iter([1, 1, 2])
    monkeypatch.setattr(llm_call_report.time, "monotonic", lambda: next(ticks, 2))
    lines, info = llm_call_report.recent_call_lines(str(tmp_path), 0, deadline=2)
    assert lines == [row]
    assert info["bytes_read"] == len(row) + 1 and not info["complete"]
