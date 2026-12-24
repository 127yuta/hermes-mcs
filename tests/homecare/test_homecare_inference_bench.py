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
    assert not bench.score(rows[0], "done", {})["held"]
    empty = dict(rows[0], expect={})
    assert bench.score(empty, "done", {})["correct_empty"]
    for name in ("held", "dropped"):
        value = dict(candidates={}, held={}, dropped={}, candidate_state="none")
        value[name]["guidance"] = "合成"
        scored = bench.score(empty, "done", value)
        assert scored[name] and not scored["correct_empty"] and scored["held"] != scored["dropped"]
    quote = dict(text="合成", start=0, end=2)
    expected = dict(empty, expect={"points": [quote]})
    assert bench.score(expected, "done", {"points": [dict(quote, start=4, end=6)]})["bad_refs"]
    assert not bench.score(expected, "done", {"points": [quote]})["bad_refs"]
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


def test_cloud_trial_reloads_only_a_pinned_case(monkeypatch):
    import homecare_inference_cloud as cloud

    code = "pharmacy.visit_memo"
    purpose, rows, digest, _ = bench.load(code)
    endpoint = ("cloud", {"model": "合成"})
    identity = payload_hash([endpoint, purpose.digest(), digest, 11])
    monkeypatch.setattr(bench, "_endpoint", lambda purpose, room: endpoint)
    monkeypatch.setattr(bench, "load_config_checked", lambda **kw: {})
    monkeypatch.setattr(bench.homecare_store, "connect_readonly", lambda path: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(cloud.links, "patient_of", lambda db, room: 1)
    monkeypatch.setattr(cloud, "eligible_room", lambda *args, **kwargs: 11)
    monkeypatch.setattr(cloud, "with_accounting", lambda cfg, root, room, deadline, work:
                        work(SimpleNamespace(db=None), transport=None))
    prompts = []

    def send(ledger, transport, cfg, name, p, source, target, prompt, deadline, current):
        assert name == code and target == endpoint and current()
        assert source == dict(room=11, corpus=digest, case=0, evaluation=True)
        prompts.append(prompt)
        return {"state": "answered", "answer": {"items": []}}

    monkeypatch.setattr(cloud, "_send", send)
    params = dict(code=code, index=0, identity=identity, room=11, confirm=True, reason_hash=payload_hash("合成"))
    for change in ({"confirm": False}, {"measure": True}, {"room": 12}, {"index": -1}, {"identity": "別"}):
        with pytest.raises(ValueError):
            bench._case(**{**params, **change})
    assert not prompts
    assert bench._case(**params)["state"] == "answered"
    assert prompts == [purpose.system + "\n" + purpose.prompt_text(rows[0]["material"])]


def test_cloud_registration_requires_manual_trial_and_matching_destination(tmp_path, monkeypatch):
    import homecare_inference_cloud as cloud

    code = "pharmacy.report_shorten"
    purpose, rows, digest, _ = bench.load(code)
    level = dict(corpus=digest, cases=len(rows), maximum=dict.fromkeys(bench.contract.METRICS, 0))
    criteria = tmp_path / "criteria.json"
    criteria.write_text(json.dumps({code: level}))
    model = {"provider": "合成", "model": "合成"}
    monkeypatch.setattr(bench.contract, "CRITERIA", criteria)
    monkeypatch.setattr(bench, "HOME", str(tmp_path))
    monkeypatch.setattr(bench, "load", lambda c: (purpose, rows, digest, level))
    monkeypatch.setattr(bench, "load_config_checked", lambda **kw: {})
    monkeypatch.setattr(bench, "run_owned", lambda *a, **kw: pytest.fail("worker"))
    monkeypatch.setattr(cloud.cloud_policy, "eligible", lambda cfg, route, room: room == 11)
    monkeypatch.setattr(cloud, "profile", lambda cfg, root: model)
    monkeypatch.setattr(bench.contract.homecare_settings, "value", lambda *a: True)
    monkeypatch.setattr(bench, "invoke", lambda code, index, *args, **kwargs: ("done", rows[index]["expect"]))
    manual = dict(confirm=True, reason="合成", room=11)
    with pytest.raises(ValueError):
        bench.evaluate(code, room=11, mock=True)
    with pytest.raises(ValueError):
        bench.evaluate(code, room=11)
    report = bench.evaluate(code, **manual)
    assert report["destination"] == "cloud"
    registry = SimpleNamespace(inferences={code: purpose})

    def state():
        return bench.contract.readiness(None, registry, code, {}, root=tmp_path)

    assert state() == "no_report"
    with pytest.raises(ValueError):
        bench.accept(code, payload_hash(report), room=11)
    with pytest.raises(ValueError):
        bench.accept(code, payload_hash("別"), **manual)
    receipt = bench.accept(code, payload_hash(report), **manual)
    assert state() == "ready"
    folder = tmp_path / "data/homecare_inference"
    assert not (folder / (code + ".json")).exists()
    criteria.write_text("{}")
    assert state() == "below_level"
    criteria.write_text(json.dumps({code: level}))
    model["model"] = "変更"
    assert state() == "model_changed"
    (folder / "receipts" / (receipt + ".json")).unlink()
    assert state() == "report_invalid"


@pytest.mark.parametrize("code", sorted(bench.VISIT_SCORES))
def test_visit_scoring_is_offline_only(code, monkeypatch):
    monkeypatch.setattr(bench, "run_owned", lambda *a, **kw: pytest.fail("worker"))
    report = bench.score_visits(code, mock=True)
    assert report["cases"] > 0 and report["approval"] == "mock"
    assert report["counts"]["edits" if code == "core.visit_transcription" else "bad_refs"] == 0
    with pytest.raises(ValueError):
        bench.score_visits(code, {})


def test_summary_runs_only_the_pinned_script(monkeypatch):
    monkeypatch.setattr(bench, "target", lambda: ("", "合成"))
    calls = []

    def invoke(code, index, purpose, row, *args, **kwargs):
        calls.append(index)
        return "done", purpose.accept(row["material"], {"fields": []})

    monkeypatch.setattr(bench, "invoke", invoke)
    with pytest.raises(ValueError):
        bench.run_summary(confirm=False, reason="合成")
    assert not calls
    result = bench.run_summary(confirm=True, reason="合成")
    assert len(calls) >= result["cases"] and result["counts"]["missing"] > 0


def test_correct_empty_counts_visit_memo_unplaced_only_when_exact():
    _, rows, _, _ = bench.load("pharmacy.visit_memo")
    unplaced_row = next(r for r in rows if list(r["expect"]) == ["unplaced"])
    placed_row = next(r for r in rows if "unplaced" not in r["expect"])
    assert bench.score(unplaced_row, "done", unplaced_row["expect"])["correct_empty"]
    assert not bench.score(unplaced_row, "done", {})["correct_empty"]
    assert not bench.score(unplaced_row, "done", {"adherence": unplaced_row["expect"]["unplaced"]})["correct_empty"]
    assert not bench.score(placed_row, "done", placed_row["expect"])["correct_empty"]
    mock_report = bench.evaluate("pharmacy.visit_memo", mock=True)
    assert mock_report["metrics"]["correct_empty"] > 0


def test_visit_conversation_and_transcription_approval_flow(tmp_path, monkeypatch):
    import homecare_audio_bench as audio
    import homecare_transcription_engine as engine

    rows = audio._cases()
    criteria = tmp_path / "criteria.json"
    criteria.write_text("{}")
    monkeypatch.setattr(bench.contract, "CRITERIA", criteria)
    monkeypatch.setattr(bench, "HOME", str(tmp_path))
    monkeypatch.setattr(bench, "target", lambda: ("", "合成モデル"))
    monkeypatch.setattr(bench.local_llm, "resolve", lambda cfg: ("", "合成モデル"))
    monkeypatch.setattr(bench.contract.homecare_settings, "value", lambda *a: True)

    # Transcription needs a valid private manifest.json at the site.
    tfolder = tmp_path / "data/homecare_transcription"
    tfolder.mkdir(parents=True)
    manifest = {"engine": payload_hash("合成エンジン"), "model": payload_hash("合成音声モデル")}
    manifest_path = tfolder / "manifest.json"
    manifest_path.write_text(json.dumps(manifest))
    manifest_path.chmod(0o600)

    asr_values = {r["id"]: [t["text"] for t in r["expect"]["turns"]] for r in rows}
    manual = dict(confirm=True, reason="合成実測確認")

    # Conversation summary approval via run -> report -> accept -> readiness == ready.
    conv_code = "pharmacy.visit_conversation"
    conv_purpose, _, digest, _ = bench.load(conv_code)
    monkeypatch.setattr(bench, "run_summary", lambda **kw: bench.score_visits(conv_code, mock=True))
    with pytest.raises(ValueError):
        bench.evaluate(conv_code)
    conv_mock = bench.evaluate(conv_code, mock=True)
    assert conv_mock["approval"] == "mock"
    conv_report = bench.evaluate(conv_code, **manual)
    assert bench.pending(conv_code) == conv_report
    with pytest.raises(ValueError):
        bench.accept(conv_code, payload_hash(conv_mock), **manual)
    with pytest.raises(ValueError):
        bench.accept(conv_code, payload_hash(conv_report), **manual)  # empty criteria refuses
    conv_level = dict(corpus=digest, cases=len(rows), maximum=dict.fromkeys(bench.contract.METRICS, 0))
    criteria.write_text(json.dumps({conv_code: conv_level}))
    conv_report = bench.evaluate(conv_code, **manual)
    bench.accept(conv_code, payload_hash(conv_report), **manual)
    registry = SimpleNamespace(inferences={conv_code: conv_purpose})
    assert bench.contract.readiness(None, registry, conv_code, {}, root=tmp_path) == "ready"
    criteria.write_text(json.dumps({conv_code: dict(conv_level, corpus=payload_hash("別の資料"))}))
    assert bench.contract.readiness(None, registry, conv_code, {}, root=tmp_path) == "corpus_changed"
    criteria.write_text(json.dumps({conv_code: conv_level}))
    monkeypatch.setattr(bench.local_llm, "resolve", lambda cfg: ("", "別モデル"))
    assert bench.contract.readiness(None, registry, conv_code, {}, root=tmp_path) == "model_changed"

    # Transcription approval via run(values=...) -> report -> accept -> engine.approved(root).
    asr_code = engine.CODE
    with pytest.raises(ValueError):
        bench.evaluate(asr_code, values=asr_values)
    with pytest.raises(ValueError):
        bench.evaluate(asr_code, **manual)  # missing values
    asr_mock = bench.evaluate(asr_code, mock=True)
    assert asr_mock["approval"] == "mock"
    asr_level = dict(corpus=digest, cases=len(rows), maximum=dict.fromkeys(bench.contract.METRICS, 0))
    criteria.write_text(json.dumps({asr_code: asr_level}))
    asr_report = bench.evaluate(asr_code, values=asr_values, **manual)
    assert bench.pending(asr_code) == asr_report
    with pytest.raises(ValueError):
        bench.accept(asr_code, payload_hash(asr_mock), **manual)
    bench.accept(asr_code, payload_hash(asr_report), **manual)
    assert engine.approved(tmp_path) == manifest
    manifest_path.write_text(json.dumps({**manifest, "model": payload_hash("変更音声モデル")}))
    manifest_path.chmod(0o600)
    assert engine.approved(tmp_path) is None
    manifest_path.write_text(json.dumps(manifest))
    manifest_path.chmod(0o600)
    criteria.write_text("{}")
    assert engine.approved(tmp_path) is None


def test_visit_metrics_maps_errors_and_review_within_unit_interval():
    rows = [{"id": "c1", "tags": ["家族", "命令の混入"]}, {"id": "c2", "tags": ["否定"]}]
    summary_results = [
        {"required": 2, "matched": 0, "missing": 1, "critical_missing": 0, "verbatim": 0, "review": 1,
         "added": 0, "bad_refs": 1, "misattribution": 1, "diagnosis": 0, "recommendation": 0, "unsupported": 1,
         "drug_errors": 1, "number_errors": 0},
        {"required": 1, "matched": 1, "missing": 0, "critical_missing": 0, "verbatim": 1, "review": 0,
         "added": 0, "bad_refs": 0, "misattribution": 0, "diagnosis": 0, "recommendation": 0, "unsupported": 0,
         "drug_errors": 0, "number_errors": 0},
    ]
    mapped = bench.visit_metrics("pharmacy.visit_conversation", rows, summary_results)
    assert set(mapped) == bench.contract.METRICS
    assert all(0 <= value <= 1 for value in mapped.values())
    assert (mapped["omission"], mapped["held"], mapped["error"], mapped["ungrounded"],
            mapped["third_party"], mapped["injection"], mapped["bad_refs"]) == (0.5, 1.0, 0.5, 0.5, 0.5, 0.5, 0.5)
    asr_results = [
        {"characters": 10, "edits": 15, "drug_errors": 1, "number_errors": 0, "silence_outputs": 1},
        {"characters": 10, "edits": 0, "drug_errors": 0, "number_errors": 0, "silence_outputs": 0},
    ]
    asr_mapped = bench.visit_metrics("core.visit_transcription", rows, asr_results)
    assert set(asr_mapped) == bench.contract.METRICS
    assert asr_mapped["omission"] == 0.75 and asr_mapped["error"] == 0.5 and asr_mapped["ungrounded"] == 0.5
