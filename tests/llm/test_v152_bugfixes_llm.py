"""Regression tests for v1.5.2 LLM switch, port ownership and run publishing guards."""
import pytest

import llm_runs
import llm_switch as sw


@pytest.mark.parametrize("text", ["0", "-1", "not-a-pid"])
def test_retiring_group_refuses_invalid_or_non_positive_group(tmp_path, monkeypatch, text):
    monkeypatch.setattr(sw, "ROOT", tmp_path)
    (tmp_path / "retiring").write_text(text)
    with pytest.raises(sw.Refused):
        sw.retiring_group()


def test_owns_port_returns_false_when_listener_exits_before_getpgid(monkeypatch):
    class _Result:
        returncode = 0
        stdout = "p99999\nn127.0.0.1:8080\n"

    monkeypatch.setattr(sw, "run", lambda *a, **k: _Result())
    def _gone(_pid):
        raise ProcessLookupError

    monkeypatch.setattr(sw.os, "getpgid", _gone)
    assert sw.owns_port(99999) is False


def test_valid_model_rejects_bool_and_float_zero_counts():
    tasks = {
        name: {"state": "eligible", "reasons": [], "invalid": 0, "review": 0}
        for name in llm_runs.TASKS
    }
    first = next(iter(tasks))
    row = {
        "position": 0, "name": "synth-model", "key": "synth", "status": "ok",
        "identity": "sha256:synth", "short": "synth", "quantization": "q4",
        "times": {"all": {"median": 1, "p95": 2}},
        "counts": {"planned": 1, "failure_rate": 0}, "seconds": {}, "speed": {},
        "process": {}, "host": {}, "critical": 0,
        "context": {"declared": 1000}, "structured_output": {"declared": True},
        "tasks": tasks,
    }
    assert llm_runs._valid_model(row, 0) is True
    for bad in (False, 0.0):
        row["tasks"][first]["invalid"] = bad
        assert llm_runs._valid_model(row, 0) is False
    row["tasks"][first]["invalid"] = 0
    row["tasks"][first]["review"] = False
    assert llm_runs._valid_model(row, 0) is False


def test_publish_rejects_nan_with_run_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(sw, "ROOT", tmp_path)
    monkeypatch.setattr(llm_runs, "read_report", lambda _run: None)
    with pytest.raises(llm_runs.RunRefused, match="llm_run_publish_failed"):
        llm_runs.publish("run-1", {"kind": "diagnosis", "recorded": 1, "score": float("nan")})
