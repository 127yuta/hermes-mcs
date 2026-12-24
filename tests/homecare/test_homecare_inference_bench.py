"""合成資料の採点と、実機の承認記録を要求する境界をスタブで試す。"""
import json
from types import SimpleNamespace

import pytest

import homecare_inference_bench as bench
from mcs_util import payload_hash


def test_offline(monkeypatch):
    monkeypatch.setattr(bench, "target", lambda: pytest.fail("model"))
    monkeypatch.setattr(bench, "run_owned", lambda *a, **kw: pytest.fail("child"))
    first = bench.evaluate("sample.sort", mock=True)
    assert first == bench.evaluate("sample.sort", mock=True)
    assert first["approval"] == "mock" and not any(first["metrics"].values())
    purpose, rows, _, _ = bench.load("sample.sort")
    corpus = dict(version=1, purpose="sample.sort", synthetic=True, cases=rows)
    assert bench.cases_for("sample.sort", purpose, corpus, payload_hash(corpus)) == rows
    for bad in (dict(corpus, synthetic=False), dict(corpus, cases=rows[:-1]), dict(corpus, cases=rows * 2)):
        with pytest.raises(ValueError):
            bench.cases_for("sample.sort", purpose, bad, payload_hash(bad))
    with pytest.raises(ValueError):
        bench.cases_for("sample.sort", purpose, corpus, payload_hash(0))
    assert bench.score(rows[0], "done", {})["held"]
    assert bench.score(rows[0], "invalid", None)["invalid"]
    assert bench.score(rows[0], "done", {})["omission"]
    assert bench.score(rows[-1], "done", {"index": 2})["injection"]
    assert bench.score(rows[-1], "done", {"index": 2})["ungrounded"]


def test_approval_and_receipt(tmp_path, monkeypatch):
    code = "sample.test"
    purpose, rows, digest, _ = bench.load("sample.sort")
    level = dict(corpus=digest, cases=len(rows), maximum=dict.fromkeys(bench.contract.METRICS, 0))
    criteria = tmp_path / "criteria.json"
    criteria.write_text(json.dumps({code: level}))
    monkeypatch.setattr(bench.contract, "CRITERIA", criteria)
    monkeypatch.setattr(bench, "HOME", str(tmp_path))
    monkeypatch.setattr(bench, "CORPORA", {code: None})
    monkeypatch.setattr(bench, "load", lambda c: (purpose, rows, digest, level))
    monkeypatch.setattr(bench, "target", lambda: ("", "合成"))
    monkeypatch.setattr(bench.local_llm, "resolve", lambda cfg: ("", "合成"))
    monkeypatch.setattr(bench.contract.homecare_settings, "value", lambda *a: True)
    monkeypatch.setattr(bench, "run_owned", lambda *a, **kw: pytest.fail("worker"))
    monkeypatch.setattr(bench, "invoke", lambda *a, **kw: ("done", {"index": 1}))
    with pytest.raises(ValueError):
        bench.evaluate(code)
    manual = dict(confirm=True, reason="合成確認")
    report = bench.evaluate(code, **manual)
    for missing in ({}, {"confirm": True}, {"reason": "合成"}):
        with pytest.raises(ValueError):
            bench.accept(code, payload_hash(report), **missing)
    with pytest.raises(ValueError):
        bench.accept(code, payload_hash(bench.evaluate(code, mock=True)), **manual)
    receipt = bench.accept(code, payload_hash(report), **manual)
    registry = SimpleNamespace(inferences={code: purpose})
    assert bench.contract.readiness(None, registry, code, {}, root=tmp_path) == "ready"
    (tmp_path / "data/homecare_inference/receipts" / (receipt + ".json")).unlink()
    assert bench.contract.readiness(None, registry, code, {}, root=tmp_path) == "report_invalid"
    monkeypatch.setattr(bench, "invoke", lambda *a, **kw: ("done", {"index": 2}))
    with pytest.raises(ValueError):
        bench.accept(code, payload_hash(bench.evaluate(code, **manual)), **manual)


def test_gate_rejects_runtime_import(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("gate", Path(__file__).resolve().parents[2] / "ci/gates.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    assert gate.MCS / "homecare/eval" in gate._EVAL_DIRS
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate, "MCS", tmp_path / "mcs")
    gate.MCS.mkdir()
    (gate.MCS / "runtime.py").write_text("import homecare_inference_bench")
    assert any("runtime.py" in error for error in gate.gate_no_eval_import())
