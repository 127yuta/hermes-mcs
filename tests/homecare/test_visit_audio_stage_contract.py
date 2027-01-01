"""評価・切替前の検査・本番が、承認済み構成の設定と分割条件で同じように工程を動かすことの試験（完全合成）。"""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import time

import pytest

import homecare_audio_approval as approval
import homecare_audio_asr as audio_asr
import homecare_audio_isolation as isolation
import homecare_audio_merge as audio_merge
import homecare_audio_pipeline as pipeline
import homecare_audio_registry as registry
import homecare_audio_series_bench as bench
import homecare_inference_contract as contract
from mcs_util import payload_hash

RATE = isolation.SAMPLE_RATE
# 受け取ったヘッダーを記録し、求められた語に、受け取った音声の中の位置で時刻を付ける子プロセス。
STUB = """
import json, sys
magic, head, pcm = sys.stdin.buffer.read().split(b"\\n", 2)
assert magic == b"MCSAUDIO3"
head = json.loads(head)
assert len(pcm) == head["total_samples"] * 2
with open(sys.argv[1], "a", encoding="utf-8") as log:
    log.write(json.dumps(head) + "\\n")
total = head["total_samples"]
if head["stage"] == "asr":
    rows = [{"n": 0, "start_sample": 0, "end_sample": total, "text": "合成"}]
elif head["stage"] == "diarize":
    rows = [{"speaker_label": "S1", "start_sample": 0, "end_sample": total}]
else:
    rows = []
    for index, token in enumerate(head["tokens"]):
        segment = head["segments"][token["segment_n"]]
        start = segment["start_sample"] + token["char_start"] * 100
        rows.append({"word_index": index, **token, "start_sample": start, "end_sample": start + 50,
                     "status": "aligned"})
print(json.dumps(rows))
"""


@pytest.fixture(autouse=True)
def _clean_unreleased():
    isolation.clear_unreleased_handles(force=True, group_alive=lambda _pgid: False)
    yield
    isolation.clear_unreleased_handles(force=True, group_alive=lambda _pgid: False)


def _configuration(*, method="whisper_cpp", segmentation=None, diarizer="none", rule="asr_only", params=None):
    """登録時と同じ正規化を通した構成の各項目。"""
    spec = audio_asr.ASR_CANDIDATE_SPECS.get(method)
    asr, asr_error = registry._normalize_asr({
        "method": method, "runtime_version": "1.0", "quantization": spec.quantization if spec else "q4",
        "segmentation": segmentation or {}, "thresholds": {"no_speech": 0.6}})
    aligner, _ = registry._normalize_aligner({
        "method": "mlx_aligner", "runtime_version": "1.0", "dictionary": "ja-v1", "thresholds": {"min_conf": 0.5}})
    diarizer_config, _ = registry._normalize_diarizer(
        {"method": "none"} if diarizer == "none" else {"method": diarizer, "runtime_version": "1.0"})
    merge_rule, merge_error = registry._normalize_merge_rule({"rule": rule, "version": "1.0", "params": params or {}})
    assert (asr_error, merge_error) == (None, None)
    return asr, aligner, diarizer_config, merge_rule


def _candidate(root: Path, *, dictionary_bytes: bytes = "合成\n".encode(), **kwargs) -> registry.AudioCandidate:
    asr, aligner, diarizer, merge_rule = _configuration(**kwargs)
    dictionary = root.resolve() / registry.V2_GENERATIONS_REL / "g-1" / "dict.txt"
    dictionary.parent.mkdir(parents=True, exist_ok=True)
    dictionary.write_bytes(dictionary_bytes)
    dictionary.chmod(0o600)
    data = dictionary.read_bytes()
    return registry.AudioCandidate(
        candidate_id="synthetic", config_digest="1" * 64, display_name="合成", generation_id="g-1",
        asr=asr, aligner=aligner, diarizer=diarizer, merge_rule=merge_rule, device_policy="metal",
        artifacts=(registry.ArtifactSpec(
            role="aligner_dictionary", relpath="dict.txt", size=len(data),
            sha256=hashlib.sha256(data).hexdigest(), executable=False),),
        status=registry.STATUS_AVAILABLE, reasons=(), compatibility={}, license_terms={}, required_bytes=0)


@pytest.fixture
def stage_log(tmp_path, monkeypatch):
    """実行物の代わりに合成の子プロセスを起動し、受け取ったヘッダーを返す。"""
    log = tmp_path / "headers.jsonl"
    monkeypatch.setattr(
        pipeline, "_generation_stage_command", lambda _root, _stage, _cand: [sys.executable, "-c", STUB, str(log)])
    return lambda: [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _run(root, stage, candidate, samples, **kwargs):
    return pipeline.run_candidate_stage(
        root, stage, candidate, total_samples=samples, budget=isolation.StageBudget.start(), temp_root=None,
        pcm_source=b"\x05\x00" * samples, **kwargs)


@pytest.mark.parametrize(("stage", "role"), [("asr", "asr"), ("align", "aligner"), ("diarize", "diarizer")])
def test_only_the_current_child_workdir_is_writable(tmp_path, monkeypatch, stage, role):
    candidate = _candidate(tmp_path, diarizer="fluidaudio_diarizer", rule="overlap_weighted")
    generation = pipeline._generation_dir(tmp_path, candidate)
    artifacts = list(candidate.artifacts)
    for prefix in ("asr", "aligner", "diarizer"):
        for suffix in ("engine", "weights"):
            path = generation / f"{prefix}_{suffix}"
            path.write_bytes(b"synthetic")
            executable = suffix == "engine"
            path.chmod(0o500 if executable else 0o400)
            artifacts.append(registry.ArtifactSpec(
                role=path.name, relpath=path.name, size=9, sha256=hashlib.sha256(b"synthetic").hexdigest(),
                executable=executable))
    candidate = replace(candidate, artifacts=tuple(artifacts))
    monkeypatch.setattr(registry, "verify_runtime_entity", lambda *_args: (True, ""))
    command = pipeline._generation_stage_command(
        tmp_path, stage, candidate, sandbox=sys.executable, platform_name="darwin")
    workdir = tmp_path.resolve() / "scratch"
    workdir.mkdir(mode=0o700)
    sandbox, flag, profile, engine, model, *args = command(workdir)
    dictionary = generation / "dict.txt"
    assert (sandbox, flag, args) == (sys.executable, "-p", isolation.stage_arguments(stage))
    assert engine == str(generation / f"{role}_engine") and model == str(generation / f"{role}_weights")
    assert profile.startswith("(version 1)(deny default)(deny network*)")
    assert profile.count("(allow file-write*") == 1 and f'(allow file-write* (subpath "{workdir}"))' in profile
    assert f'(allow process-exec (literal "{engine}"))' in profile
    assert f'(literal "{model}")' in profile and f'(literal "{dictionary}")' in profile
    assert f'(subpath "{generation}")' not in profile
    nested = generation / "scratch"
    nested.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="invalid_fields"):
        command(nested)
    # 入れ替わったディレクトリに読取範囲を広げない。
    dictionary.unlink()
    dictionary.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="invalid_fields"):
        command(workdir)


def test_the_approved_settings_reach_every_stage(tmp_path, stage_log):
    candidate = _candidate(tmp_path, diarizer="fluidaudio_diarizer", rule="overlap_weighted")
    rows = _run(tmp_path, "asr", candidate, RATE).rows
    _run(tmp_path, "align", candidate, RATE, asr_rows=rows)
    _run(tmp_path, "diarize", candidate, RATE)
    headers = {head["stage"]: head for head in stage_log()}
    assert headers["asr"]["settings"] == {**candidate.asr, "device_policy": "metal", "language": "ja"}
    assert headers["align"]["settings"] == {**candidate.aligner, "device_policy": "metal", "language": "ja"}
    assert headers["diarize"]["settings"] == {**candidate.diarizer, "device_policy": "metal"}
    assert {head["protocol"] for head in headers.values()} == {3}
    assert headers["align"]["window"] == {
        "start_sample": 0, "max_samples": 300 * RATE, "pad_samples": RATE // 4}


@pytest.mark.parametrize("method", [
    audio_asr.BASELINE_CANDIDATE_ID, audio_asr.EIGHTBIT_CANDIDATE_ID, audio_asr.LIGHTWEIGHT_CANDIDATE_ID,
])
def test_the_registered_window_length_splits_the_recognition_input(tmp_path, stage_log, method):
    candidate = _candidate(tmp_path, method=method, segmentation={"window_sec": 4})
    budget = isolation.StageBudget.start()
    output = pipeline.run_candidate_stage(
        tmp_path, "asr", candidate, total_samples=10 * RATE, budget=budget, temp_root=None,
        pcm_source=b"\x05\x00" * (10 * RATE))
    assert budget.output_left == isolation.TOTAL_OUTPUT_LIMIT - output.output_bytes
    headers = stage_log()
    lengths = [head["total_samples"] for head in headers]
    assert len(lengths) >= 3 and max(lengths) <= 4 * RATE
    assert all(head["settings"]["quantization"] == audio_asr.ASR_CANDIDATE_SPECS[method].quantization for head in headers)
    assert output.rows[-1]["end_sample"] == 10 * RATE and output.output_bytes > 0
    # 使えない分割長は登録の前に断る。
    for bad in (0, 1, 301, True, "30", float("nan")):
        assert registry._normalize_asr({**candidate.asr, "segmentation": {"window_sec": bad}})[1] == "invalid_segmentation"


def test_a_long_recording_is_aligned_in_windows_and_returns_to_recording_positions(tmp_path, stage_log):
    samples = 400 * RATE
    rows = [
        {"n": n, "start_sample": start * RATE, "end_sample": (start + 10) * RATE, "text": "合成"}
        for n, start in enumerate((10, 100, 350))
    ]
    output = _run(tmp_path, "align", _candidate(tmp_path), samples, asr_rows=rows)
    windows = stage_log()
    assert len(windows) == 2
    assert all(head["total_samples"] <= 300 * RATE for head in windows)
    # 2 つ目の分割でも、子プロセスへは分割内の番号と位置で渡す。
    assert [segment["n"] for segment in windows[1]["segments"]] == [0]
    assert windows[1]["window"]["start_sample"] == 350 * RATE - RATE // 4
    assert windows[1]["segments"][0]["start_sample"] == RATE // 4
    assert [(row["segment_n"], row["start_sample"], row["status"]) for row in output.rows] == [
        (0, 10 * RATE, "aligned"), (1, 100 * RATE, "aligned"), (2, 350 * RATE, "aligned")]
    # 分割していない 5 分超の音声は、どこから呼んでも子プロセスへ渡さない。
    with pytest.raises(ValueError, match="invalid_fields"):
        isolation.run_stage(
            "align", b"\x05\x00" * (301 * RATE), 301 * RATE, ["unused"], deadline=time.monotonic() + 5,
            current=lambda: True, launch_guard=nullcontext, asr_rows=rows[:1])


def test_an_unusable_dictionary_stops_alignment(tmp_path, stage_log):
    candidate = _candidate(tmp_path)
    (tmp_path.resolve() / registry.V2_GENERATIONS_REL / "g-1" / "dict.txt").write_text("別の辞書\n", encoding="utf-8")
    rows = [{"n": 0, "start_sample": 0, "end_sample": RATE, "text": "合成"}]
    with pytest.raises(audio_asr.AudioAlignError) as stopped:
        _run(tmp_path, "align", candidate, RATE, asr_rows=rows)
    assert stopped.value.code == "align_dictionary_missing" and stage_log() == []


def test_the_check_before_a_switch_sends_the_same_settings(tmp_path, stage_log):
    candidate = _candidate(tmp_path, diarizer="fluidaudio_diarizer", rule="overlap_weighted",
                           dictionary_bytes="確\n認\n".encode())
    pipeline.check_candidate_stages(tmp_path, candidate, b"\x05\x00" * 4000, timeout_s=30.0)
    headers = stage_log()
    assert [head["stage"] for head in headers] == ["asr", "align", "diarize"]
    assert headers[1]["tokens"] == [
        {"segment_n": 0, "char_start": 0, "char_end": 1},
        {"segment_n": 0, "char_start": 1, "char_end": 2},
    ]
    for head in headers:
        assert head["settings"] == pipeline.stage_settings(head["stage"], candidate)


def _stub_silent_stages(monkeypatch, align_rows):
    stages = []

    def command(_root, stage, _candidate):
        stages.append(stage)
        rows = align_rows if stage == "align" else []
        return [sys.executable, "-c", "import sys; sys.stdin.buffer.read(); print(sys.argv[1])", json.dumps(rows)]

    monkeypatch.setattr(pipeline, "_generation_stage_command", command)
    return stages


def test_empty_alignment_is_allowed_only_for_the_synthetic_switch_probe(tmp_path, monkeypatch):
    stages = _stub_silent_stages(monkeypatch, [])
    candidate = _candidate(tmp_path, diarizer="fluidaudio_diarizer", rule="overlap_weighted")
    pipeline.check_candidate_stages(tmp_path, candidate, b"\x05\x00" * 4000, timeout_s=30.0)
    assert stages == ["asr", "align", "diarize"]

    rows = [{"n": 0, "start_sample": 0, "end_sample": 4000, "text": "確認"}]
    with pytest.raises(ValueError, match="invalid_fields"):
        _run(tmp_path, "align", candidate, 4000, asr_rows=rows)
    assert stages[-1] == "align"


def test_switch_probe_still_rejects_malformed_alignment_rows(tmp_path, monkeypatch):
    stages = _stub_silent_stages(monkeypatch, [{}])
    with pytest.raises(ValueError, match="invalid_fields"):
        pipeline.check_candidate_stages(tmp_path, _candidate(tmp_path), b"\x05\x00" * 4000, timeout_s=30.0)
    assert stages == ["asr", "align"]


def test_switch_rejects_an_undecodable_dictionary_even_when_its_hash_matches(tmp_path, stage_log):
    candidate = _candidate(tmp_path, dictionary_bytes=b"\xff\xfe")
    with pytest.raises(audio_asr.AudioAlignError) as stopped:
        pipeline.check_candidate_stages(tmp_path, candidate, b"\x05\x00" * 4000, timeout_s=30.0)
    assert stopped.value.code == "align_dictionary_missing"
    assert [head["stage"] for head in stage_log()] == ["asr"]


def test_failed_diarization_spends_output_before_fallback(tmp_path, stage_log, monkeypatch):
    size = isolation.STAGE_LIMITS["diarize"].output_limit_bytes
    budget = isolation.StageBudget.start(output_limit=size + 3)
    pcm = b"\x05\x00" * RATE
    candidate = _candidate(tmp_path, diarizer="fluidaudio_diarizer", rule="overlap_weighted")
    stub = f"import sys; sys.stdin.buffer.read(); sys.stdout.write('x' * {size})"
    with monkeypatch.context() as failed:
        failed.setattr(pipeline, "_generation_stage_command", lambda *_args: [sys.executable, "-c", stub])
        with pytest.raises(isolation.AudioIsolationError, match="audio_stage_eof"):
            pipeline.run_candidate_stage(
                tmp_path, "diarize", candidate, total_samples=RATE, budget=budget, temp_root=None, pcm_source=pcm)
    assert budget.output_left == 3
    # 失敗時の出力を戻すと、分離なしの構成でこの正常な応答を受け取れてしまう。
    with pytest.raises(isolation.AudioIsolationError, match="audio_output_limit_exceeded"):
        pipeline.run_candidate_stage(
            tmp_path, "asr", _candidate(tmp_path), total_samples=RATE, budget=budget, temp_root=None, pcm_source=pcm)
    assert [head["stage"] for head in stage_log()] == ["asr"]


def test_all_stages_share_one_deadline_and_one_output_limit(tmp_path, stage_log):
    budget = isolation.StageBudget.start()
    assert budget.output_left == 4 * 1024 * 1024
    for stage, used in (("diarize", 1024 * 1024), ("asr", 2 * 1024 * 1024)):
        budget.limits(stage)
        budget.spend(stage, used)
    # 時刻補正の単独の上限は 2 MiB だが、残りの 1 MiB までに切り詰める。
    assert budget.limits("align")[1] == 1024 * 1024
    with pytest.raises(isolation.AudioIsolationError) as over:
        budget.spend("align", 1024 * 1024 + 1)
    assert over.value.code == "audio_output_limit_exceeded"

    # 期限を過ぎた実行では、次の工程を起動しない。
    late = isolation.StageBudget(deadline=time.monotonic() - 1)
    with pytest.raises(isolation.AudioStageTimeout) as expired:
        pipeline.run_candidate_stage(
            tmp_path, "diarize", _candidate(tmp_path), total_samples=RATE, budget=late, temp_root=None,
            pcm_source=b"\x05\x00" * RATE)
    assert expired.value.code == "audio_deadline_exceeded" and stage_log() == []


def test_only_implemented_merge_rules_and_values_can_be_registered():
    def refused(**overrides):
        return registry._normalize_merge_rule({"rule": "overlap_weighted", "version": "1.0", **overrides})[1]

    assert refused(params={"min_overlap_ratio": 0.4}) is None
    for rule in ("turn_boundary_v1", "nearest_speaker", "word_diarization_sweep_v1"):
        assert refused(rule=rule) == "unknown_merge_rule"
    assert refused(version="2.0") == "invalid_merge_rule_version"
    for params in ({"gap_ms": 300}, {"min_overlap_ratio": 1.5}, {"min_coverage_ratio": -0.1},
                   {"min_dominance_margin": True}, {"min_overlap_ratio": "0.4"}):
        assert refused(params=params) == "invalid_merge_params"
    assert refused(rule="asr_only", params={"min_overlap_ratio": 0.4}) == "invalid_merge_params"


def test_a_configuration_must_be_complete_and_consistent():
    asr, aligner, diarizer, asr_only = _configuration(diarizer="fluidaudio_diarizer")
    weighted = _configuration(rule="overlap_weighted")[3]
    artifacts = tuple(
        registry.ArtifactSpec(role=role, relpath=role, size=1, sha256="1" * 64, executable=False)
        for role in ("asr_weights", "aligner_dictionary", "aligner_weights", "diarizer_weights"))
    artifacts += (registry.ArtifactSpec(role="engine", relpath="engine", size=1, sha256="2" * 64, executable=True),)
    assert registry._configuration_problem(asr, aligner, diarizer, weighted, artifacts) == ""
    without_weights = tuple(a for a in artifacts if a.role != "aligner_weights")
    assert registry._configuration_problem(
        asr, aligner, diarizer, weighted, without_weights) == "missing_required_artifact"
    # 話者分離を動かす構成を、話者を付けない規則では登録できない。
    assert registry._configuration_problem(asr, aligner, diarizer, asr_only, artifacts) == "merge_rule_mismatch"


def test_the_benchmark_and_the_job_merge_with_the_approved_values(tmp_path, stage_log, monkeypatch):
    used = []
    merge = audio_merge.merge_words_with_diarization

    def record(*args, config=None, **kwargs):
        used.append(config)
        return merge(*args, config=config, **kwargs)

    monkeypatch.setattr(audio_merge, "merge_words_with_diarization", record)
    candidate = _candidate(tmp_path, diarizer="fluidaudio_diarizer", rule="overlap_weighted",
                           params={"min_overlap_ratio": 0.4})
    monkeypatch.setattr(registry, "inspect", lambda *_a, **_kw: type("Inspection", (), {
        "registry_broken": False, "registry_present": True, "candidates": (candidate,)})())
    _baseline, measure = bench.build_default_runners(tmp_path)
    result = measure({
        "candidate": bench._normalize_candidate({
            "candidate_id": "synthetic", "mode": bench.MODE_END_TO_END, "config_digest": "1" * 64,
            "asr_profile": "whisper_cpp", "aligner_profile": "mlx_aligner",
            "diarizer_profile": "fluidaudio_diarizer"}),
        "mode": bench.MODE_END_TO_END, "pcm_bytes": b"\x05\x00" * RATE, "sample_rate": RATE, "work_dir": tmp_path})
    assert result["ok"] is True, result
    assert [head["stage"] for head in stage_log()] == ["asr", "align", "diarize"]

    pipeline._merge_stages(
        [{"n": 0, "start_sample": 0, "end_sample": RATE, "text": "合成"}], [],
        [{"speaker_label": "S1", "start_sample": 0, "end_sample": RATE}], RATE, candidate.merge_rule)
    assert used == [audio_merge.MergeConfig(min_overlap_ratio=0.4)] * 2


def test_an_approval_measured_with_the_previous_stage_contract_is_refused(monkeypatch):
    level = {"corpus": contract.VISIT_SCRIPT, "cases": 80, "maximum": dict.fromkeys(contract.METRICS, 0.05),
             "scoring_version": "v2.0"}
    report = approval.build_v2_report(
        config_digest="1" * 64, diarizer_mode="none", corpus=contract.VISIT_SCRIPT, criteria_level=level, cases=80,
        metrics=dict.fromkeys(contract.METRICS, 0.01), seconds=10.0, audio_pcm_sha256="2" * 64,
        reference_sha256="3" * 64, scoring_version="v2.0", run_conditions_sha256="4" * 64, output_sha256="5" * 64,
        diagnostic_only=False, approval="owner_manual")
    assert approval._check_report_against_level(report, level, "") == ("ready", "")
    previous = payload_hash({
        "version": 2, "contract": approval.CODE_V2, "pcm": "s16le/16000/1", "isolation": "deny-default-v2",
        "scoring_schema": "v2"})
    assert approval._check_report_against_level(
        {**report, "contract": previous}, level, "") == ("contract_changed", "contract_changed")
    # 同じ ProtocolV3 でも、子ごとの作業領域を渡していない時点の測定は使えない。
    with monkeypatch.context() as old:
        old.setattr(isolation, "payload_hash", lambda data: payload_hash({k: v for k, v in data.items() if k != "workdir"}))
        previous_v3 = approval.ProtocolV3.digest()
    assert approval._check_report_against_level(
        {**report, "contract": previous_v3}, level, "") == ("contract_changed", "contract_changed")


def test_the_runtime_version_is_part_of_the_recognition_digest():
    spec = next(iter(audio_asr.ASR_CANDIDATE_SPECS.values()))
    assert replace(spec, runtime_version="9.9.9").config_digest() != spec.config_digest()
