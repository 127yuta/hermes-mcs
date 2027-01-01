"""音声 v2 構成台帳の指紋化・不透明 ID・部分不備の隔離・v1 互換性を検査する。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

import pytest

import homecare_audio_registry as reg
from visit_audio_testkit import synthetic_engine


def _write_file(path: Path, data: bytes, mode: int = 0o400) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_bytes(data)
    path.chmod(mode)
    return {
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _make_entry(
    root: Path,
    *,
    entry_id: str = "entry-1",
    generation_id: str = "g-001",
    display_name: str = "合成ASR標準",
    acquired_at: int = 1700000000,
    quantization: str = "q4",
    asr_method: str = "mlx_whisper",
    aligner_method: str = "mlx_aligner",
    diarizer_method: str = "none",
    merge_rule: str | None = None,
    merge_params: dict | None = None,
    device_policy: str = "metal",
    weights_bytes: bytes = b"synth-asr-weights-q4",
    dict_bytes: bytes = b"synth-align-dict-v1",
    diar_bytes: bytes | None = None,
    license_terms: dict | None = None,
    extra: dict | None = None,
) -> dict:
    gen_dir = root / reg.V2_GENERATIONS_REL / generation_id
    gen_dir.mkdir(parents=True, exist_ok=True)
    gen_dir.chmod(0o700)
    artifacts = [synthetic_engine(gen_dir)]
    w = _write_file(gen_dir / "asr/weights.bin", weights_bytes)
    artifacts.append({"role": "asr_weights", "relpath": "asr/weights.bin", **w})
    if aligner_method != "none":
        aw = _write_file(gen_dir / "aligner/weights.bin", b"synth-align-weights")
        artifacts.append({"role": "aligner_weights", "relpath": "aligner/weights.bin", **aw})
        d = _write_file(gen_dir / "aligner/dict.txt", dict_bytes)
        artifacts.append({"role": "aligner_dictionary", "relpath": "aligner/dict.txt", **d})
    if diarizer_method != "none":
        db = _write_file(gen_dir / "diarizer/model.bin", diar_bytes if diar_bytes is not None else b"synth-diar")
        artifacts.append({"role": "diarizer_weights", "relpath": "diarizer/model.bin", **db})
    entry = {
        "entry_id": entry_id,
        "display_name": display_name,
        "acquired_at": acquired_at,
        "generation_id": generation_id,
        "asr": {
            "method": asr_method,
            "runtime_version": "1.0.0",
            "quantization": quantization,
            "segmentation": {"window_sec": 30},
            "thresholds": {"no_speech": 0.6},
        },
        "aligner": (
            {"method": "none"}
            if aligner_method == "none"
            else {
                "method": aligner_method,
                "runtime_version": "1.0.0",
                "dictionary": "ja-medical-v1",
                "thresholds": {"min_conf": 0.5},
            }
        ),
        "diarizer": (
            {"method": "none"}
            if diarizer_method == "none"
            else {
                "method": diarizer_method,
                "runtime_version": "3.1.0",
                "thresholds": {"min_speakers": 1, "max_speakers": 4},
            }
        ),
        "merge_rule": {
            "rule": merge_rule or ("asr_only" if diarizer_method == "none" else "overlap_weighted"),
            "version": "1.0",
            "params": merge_params or {},
        },
        "device_policy": device_policy,
        "artifacts": artifacts,
    }
    if license_terms is not None:
        entry["license_terms"] = license_terms
    if extra:
        entry.update(extra)
    return entry


def _write_registry(root: Path, candidates: list[dict]) -> Path:
    path = root / reg.V2_REGISTRY_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_text(json.dumps({"version": 2, "candidates": candidates}, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)
    return path


def test_v1_manifest_read_and_validation(tmp_path):
    assert reg.load_v1_manifest(tmp_path) is None
    folder = tmp_path / "data/homecare_transcription"
    folder.mkdir(parents=True)
    mpath = folder / "manifest.json"
    valid = {"engine": "a" * 64, "model": "b" * 64}
    mpath.write_text(json.dumps(valid), encoding="utf-8")
    mpath.chmod(0o600)
    assert reg.load_v1_manifest(tmp_path) == valid

    # 権限が緩い場合・キー不正は拒否。
    mpath.chmod(0o644)
    with pytest.raises(ValueError, match="bad_manifest"):
        reg.load_v1_manifest(tmp_path)
    mpath.chmod(0o600)
    mpath.write_text(json.dumps({"engine": "a" * 64, "model": "b" * 64, "extra": "c" * 64}), encoding="utf-8")
    with pytest.raises(ValueError, match="bad_manifest"):
        reg.load_v1_manifest(tmp_path)


def test_fingerprint_distinguishes_quantization_and_excludes_display_name_and_time(tmp_path):
    e_q4_a = _make_entry(tmp_path, entry_id="e1", generation_id="g-q4-a", display_name="同一モデル名", acquired_at=100, quantization="q4")
    e_q4_b = _make_entry(tmp_path, entry_id="e2", generation_id="g-q4-b", display_name="別表示名", acquired_at=99999, quantization="q4")
    e_fp16 = _make_entry(tmp_path, entry_id="e3", generation_id="g-fp16", display_name="同一モデル名", acquired_at=100, quantization="fp16")

    def digest_of(entry):
        asr, _ = reg._normalize_asr(entry["asr"])
        al, _ = reg._normalize_aligner(entry["aligner"])
        di, _ = reg._normalize_diarizer(entry["diarizer"])
        mr, _ = reg._normalize_merge_rule(entry["merge_rule"])
        arts, _ = reg._normalize_artifacts(entry["artifacts"])
        return reg.compute_config_digest(
            asr=asr, aligner=al, diarizer=di, merge_rule=mr, device_policy=entry["device_policy"], artifacts=arts
        )

    d_q4_a = digest_of(e_q4_a)
    d_q4_b = digest_of(e_q4_b)
    d_fp16 = digest_of(e_fp16)

    assert d_q4_a == d_q4_b
    assert d_q4_a != d_fp16
    assert re.fullmatch(r"a-[0-9a-f]{20}", reg.opaque_candidate_id(d_q4_a))
    assert reg.opaque_candidate_id(d_q4_a) != reg.opaque_candidate_id(d_fp16)

    # 構成・表示名・実行中実体が明確に区別されること。
    _write_registry(tmp_path, [e_q4_a, e_fp16])
    res = reg.inspect(tmp_path, running_digest=d_fp16, macos_version="15.0", arch="arm64")
    assert len(res.candidates) == 2
    assert all(c.status == reg.STATUS_AVAILABLE for c in res.candidates)
    assert res.by_digest(d_q4_a).matches_running is False
    assert res.by_digest(d_fp16).matches_running is True
    public_text = json.dumps(res.public(), ensure_ascii=False)
    assert str(tmp_path) not in public_text


@pytest.mark.parametrize(("method", "expected", "mismatch"), [
    ("qwen3_asr_1_7b_mlx_fp16", "fp16", "q4"),
    ("qwen3_asr_1_7b_mlx_8bit", "int8_mlx", "fp16"),
    ("qwen3_asr_0_6b_mlx", "fp16", "int8_mlx"),
])
def test_fixed_asr_candidates_require_the_adapters_quantization(tmp_path, method, expected, mismatch):
    entry = _make_entry(tmp_path, asr_method=method, quantization=expected,
                        weights_bytes=f"synth-asr-weights-{expected}".encode())
    wrong = {**entry, "entry_id": "wrong", "asr": {**entry["asr"], "quantization": mismatch}}
    _write_registry(tmp_path, [entry, wrong])
    good, bad = reg.inspect(tmp_path, macos_version="15.0", arch="arm64").candidates
    assert good.status == reg.STATUS_AVAILABLE
    assert bad.status == reg.STATUS_UNAVAILABLE and bad.reasons == ("invalid_quantization",)


@pytest.mark.parametrize(("step", "duration", "profile"), [
    (0.2, 1.0, "fluidaudio_standard"),
    (0.1, 0.0, "fluidaudio_short_turn"),
    (0.1, 0.5, None),
])
def test_fluid_audio_requires_offline_and_preserved_overlap(step, duration, profile):
    thresholds = {"step_ratio": step, "min_duration_s": duration}
    raw = {"method": "fluidaudio_diarizer", "runtime_version": "1.0", "thresholds": thresholds}
    for options in ({}, {"mode": "offline", "preserve_overlap": True}):
        normalized, error = reg._normalize_diarizer({**raw, "thresholds": {**thresholds, **options}})
        assert not error
        assert reg.diarizer_profile(normalized) == profile
        assert reg.diarizer_profile(normalized, allow_custom=True) == (profile or "fluidaudio_diarizer")
    for invalid in ({"mode": "streaming"}, {"preserve_overlap": False}, {"preserve_overlap": 1}):
        for bad in ({**raw, **invalid}, {**raw, "thresholds": {**thresholds, **invalid}}):
            assert reg._normalize_diarizer(bad) == (None, "invalid_diarizer_thresholds")
            assert reg.diarizer_profile(bad) is None
            assert reg.diarizer_profile(bad, allow_custom=True) is None


@pytest.mark.parametrize("role", [None, "asr_engine", "aligner_engine", "python_runtime"])
def test_a_weight_or_another_stages_executable_cannot_start_a_missing_engine(tmp_path, role):
    entry = _make_entry(tmp_path, diarizer_method="fluidaudio_diarizer")
    folder = tmp_path / reg.V2_GENERATIONS_REL / entry["generation_id"]
    entry["artifacts"] = [a for a in entry["artifacts"] if a["role"] != "engine"]
    if role:
        entry["artifacts"].append(synthetic_engine(folder, role))
    _write_registry(tmp_path, [entry])
    candidate, = reg.inspect(tmp_path, macos_version="15.0", arch="arm64").candidates
    assert candidate.status == reg.STATUS_UNAVAILABLE and "missing_required_artifact" in candidate.reasons


def test_each_stage_uses_its_own_engine_including_the_separate_probe(tmp_path):
    entry = _make_entry(tmp_path, diarizer_method="fluidaudio_diarizer")
    folder = tmp_path / reg.V2_GENERATIONS_REL / entry["generation_id"]
    entry["artifacts"] = [a for a in entry["artifacts"] if a["role"] != "engine"]
    roles = {"diarize": "diarizer_engine", "align": "aligner_engine", "asr": "asr_engine", "probe": "probe_engine"}
    entry["artifacts"].extend(synthetic_engine(folder, role) for role in roles.values())
    _write_registry(tmp_path, [entry])
    candidate, = reg.inspect(tmp_path, macos_version="15.0", arch="arm64").candidates
    assert candidate.status == reg.STATUS_AVAILABLE
    for stage, role in roles.items():
        assert reg.stage_engine(candidate.artifacts, stage).role == role
    engines = tuple(a for a in candidate.artifacts if a.role != "probe_engine")
    assert reg.stage_engine(engines, "probe").role == "asr_engine"
    assert reg.stage_engine(engines + engines, "asr") is None


def test_fault_isolation_for_dict_swap_missing_weight_unknown_method_dup_id_and_forbidden(tmp_path):
    good = _make_entry(tmp_path, entry_id="good", generation_id="g-good", quantization="q4")
    dict_swapped = _make_entry(tmp_path, entry_id="swapped", generation_id="g-swap", quantization="q5")
    # 登録後に辞書ファイルだけ差し替える。
    swapped_dict = tmp_path / reg.V2_GENERATIONS_REL / "g-swap/aligner/dict.txt"
    swapped_dict.chmod(0o600)
    swapped_dict.write_bytes(b"tampered-aligner-dict")
    swapped_dict.chmod(0o400)

    missing_weight = _make_entry(tmp_path, entry_id="missing", generation_id="g-miss", quantization="q8")
    (tmp_path / reg.V2_GENERATIONS_REL / "g-miss/asr/weights.bin").unlink()

    unknown_method = _make_entry(tmp_path, entry_id="unknown", generation_id="g-unk", quantization="q4")
    unknown_method["asr"]["method"] = "mystery_asr"

    cmd_forbidden = _make_entry(tmp_path, entry_id="cmd", generation_id="g-cmd", quantization="q4", extra={"command": "sh -c id"})
    url_forbidden = _make_entry(tmp_path, entry_id="url", generation_id="g-url", quantization="q4", extra={"display_name": "https://example.invalid/m"})

    dup1 = _make_entry(tmp_path, entry_id="dup", generation_id="g-dup1", quantization="fp16", weights_bytes=b"dup-w")
    dup2 = _make_entry(tmp_path, entry_id="dup", generation_id="g-dup2", quantization="fp16", weights_bytes=b"dup-w")

    _write_registry(tmp_path, [good, dict_swapped, missing_weight, unknown_method, cmd_forbidden, url_forbidden, dup1, dup2])
    res = reg.inspect(tmp_path, macos_version="15.0", arch="arm64")

    assert not res.registry_broken
    assert len(res.candidates) == 8
    # 正常候補だけはそのまま available を維持し、他候補の不備で画面を止めない。
    assert res.candidates[0].status == reg.STATUS_AVAILABLE
    assert res.candidates[1].status == reg.STATUS_UNAVAILABLE and "artifact_hash_mismatch" in res.candidates[1].reasons
    assert res.candidates[2].status == reg.STATUS_UNAVAILABLE and "artifact_missing" in res.candidates[2].reasons
    assert res.candidates[3].status == reg.STATUS_UNAVAILABLE and "unknown_asr_method" in res.candidates[3].reasons
    assert res.candidates[4].status == reg.STATUS_UNAVAILABLE and "forbidden_field" in res.candidates[4].reasons
    assert res.candidates[5].status == reg.STATUS_UNAVAILABLE and "url_forbidden" in res.candidates[5].reasons
    assert res.candidates[6].status == reg.STATUS_UNAVAILABLE and "duplicate_candidate_id" in res.candidates[6].reasons
    assert res.candidates[7].status == reg.STATUS_UNAVAILABLE and "duplicate_candidate_id" in res.candidates[7].reasons


@pytest.mark.parametrize("role", ["asr_weights", "aligner_weights", "aligner_dictionary", "diarizer_weights"])
def test_executable_cannot_stand_in_for_model_data(tmp_path, role):
    entry = _make_entry(tmp_path, diarizer_method="fluidaudio_diarizer")
    artifact = next(item for item in entry["artifacts"] if item["role"] == role)
    artifact["executable"] = True
    (tmp_path / reg.V2_GENERATIONS_REL / entry["generation_id"] / artifact["relpath"]).chmod(0o500)
    _write_registry(tmp_path, [entry])

    candidate = reg.inspect(tmp_path, macos_version="15.0", arch="arm64").candidates[0]
    assert candidate.status == reg.STATUS_UNAVAILABLE
    assert candidate.reasons == ("missing_required_artifact",)


@pytest.mark.parametrize("role", ["asr_weights", "aligner_weights", "aligner_dictionary", "diarizer_weights"])
def test_executable_with_data_role_is_rejected_even_with_valid_model_data(tmp_path, role):
    entry = _make_entry(tmp_path, diarizer_method="fluidaudio_diarizer")
    gen_dir = tmp_path / reg.V2_GENERATIONS_REL / entry["generation_id"]
    other = _write_file(gen_dir / "extra.bin", b"synthetic", mode=0o500)
    entry["artifacts"].append({"role": role, "relpath": "extra.bin", "executable": True, **other})
    _write_registry(tmp_path, [entry])

    candidate = reg.inspect(tmp_path, macos_version="15.0", arch="arm64").candidates[0]
    assert candidate.status == reg.STATUS_UNAVAILABLE
    assert candidate.reasons == ("invalid_artifacts",)


def test_selected_inspection_only_reads_its_files_and_detects_duplicate_registry_ids(tmp_path, monkeypatch):
    entry = _make_entry(tmp_path, entry_id="selected", generation_id="g-picked")
    other = _make_entry(tmp_path, entry_id="other", generation_id="g-other", weights_bytes=b"other-synthetic-weights")
    _write_registry(tmp_path, [entry, other])
    platform = {"macos_version": "15.0", "arch": "arm64"}
    selected, alternative = reg.inspect(tmp_path, **platform).candidates
    assert selected.status == alternative.status == reg.STATUS_AVAILABLE
    hashed = []
    original = reg._stream_sha256_nofollow

    def track_hash(path):
        hashed.append(path.relative_to(tmp_path / reg.V2_GENERATIONS_REL).parts[0])
        return original(path)

    monkeypatch.setattr(reg, "_stream_sha256_nofollow", track_hash)
    result = reg.inspect(tmp_path, only_digest=selected.config_digest, **platform)
    assert result.candidates == (selected,)
    assert hashed == ["g-picked"] * len(selected.artifacts)
    _write_registry(tmp_path, [entry, {**other, "entry_id": "selected"}])
    duplicate, = reg.inspect(tmp_path, only_digest=selected.config_digest, **platform).candidates
    assert duplicate.status == reg.STATUS_UNAVAILABLE and "duplicate_entry_id" in duplicate.reasons
    _write_registry(tmp_path, [entry, {**entry, "entry_id": "other"}])
    duplicated = reg.inspect(tmp_path, only_digest=selected.config_digest, **platform)
    assert len(duplicated.candidates) == 2
    assert all(c.status == reg.STATUS_UNAVAILABLE and "duplicate_candidate_id" in c.reasons for c in duplicated.candidates)


def test_post_inspection_entity_change_is_detected(tmp_path):
    entry = _make_entry(tmp_path, entry_id="live", generation_id="g-live", quantization="q4")
    _write_registry(tmp_path, [entry])
    first = reg.inspect(tmp_path, macos_version="15.0", arch="arm64")
    cand = first.candidates[0]
    assert cand.status == reg.STATUS_AVAILABLE
    assert reg.verify_runtime_entity(tmp_path, cand.config_digest, macos_version="15.0", arch="arm64") == (True, "")

    # 照合後に実体ファイルを差し替えると利用不可になる。
    target = tmp_path / reg.V2_GENERATIONS_REL / "g-live/asr/weights.bin"
    target.chmod(0o600)
    target.write_bytes(b"replaced-after-inspect")
    target.chmod(0o400)
    ok, reason = reg.verify_runtime_entity(tmp_path, cand.config_digest, macos_version="15.0", arch="arm64")
    assert ok is False
    assert reason in ("artifact_hash_mismatch", "artifact_size_mismatch")


def test_discover_does_not_launch_models_and_missing_or_corrupt_registry_is_safe(tmp_path, monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected model launch"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected subprocess"))

    # 未配置でも例外にせず安全に空結果を返す。
    empty = reg.discover(tmp_path, macos_version="15.0", arch="arm64")
    assert not empty.registry_present and not empty.registry_broken and empty.candidates == ()

    # v1 manifest があれば並行して読める。
    v1_path = tmp_path / reg.V1_MANIFEST_REL
    v1_path.parent.mkdir(parents=True, exist_ok=True)
    v1_path.write_text(json.dumps({"engine": "1" * 64, "model": "2" * 64}), encoding="utf-8")
    v1_path.chmod(0o600)

    # v2 registry が壊れていてもクラッシュせず registry_broken を返す。
    v2_path = tmp_path / reg.V2_REGISTRY_REL
    v2_path.parent.mkdir(parents=True, exist_ok=True)
    v2_path.write_text("{broken json", encoding="utf-8")
    v2_path.chmod(0o600)
    broken = reg.inspect(tmp_path, macos_version="15.0", arch="arm64")
    assert broken.v1_present and broken.v1_valid
    assert broken.registry_present and broken.registry_broken and broken.reason == "registry_corrupt"
