"""訪問録音 v2 のローカル事前配置・容量確認・中断再開・GC 保護・秘密非露出を検査する。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import homecare_audio_approval as approval
import homecare_audio_registry as registry
import homecare_audio_staging as staging
from visit_audio_testkit import synthetic_engine
import homecare_inference_contract as contract
from mcs_util import payload_hash


def _make_bundle(
    source_dir: Path,
    *,
    version: str = "1.0.0",
    source_origin: str = "local_prebuilt",
    quantization: str = "q4",
    diarizer_method: str = "none",
    license_acknowledged: bool = True,
    weights_data: bytes = b"synthetic-weights-payload",
    dict_data: bytes = b"synthetic-dictionary-payload",
    diar_data: bytes = b"synthetic-diarizer-payload",
    include_meta: bool = True,
    meta_version: str | None = None,
    extra_file: tuple[str, bytes] | None = None,
    compile_cache_bytes: int = 1024,
    test_audio_bytes: int = 512,
    safety_margin_bytes: int = 1024,
) -> dict:
    source_dir.mkdir(parents=True, exist_ok=True)
    artifacts = [synthetic_engine(source_dir)]

    def put(rel: str, data: bytes, role: str, executable: bool = False):
        fp = source_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(data)
        artifacts.append({
            "role": role,
            "relpath": rel,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "executable": executable,
        })

    put("asr/weights.bin", weights_data, "asr_weights")
    put("aligner/weights.bin", b"synthetic-align-weights", "aligner_weights")
    put("aligner/dict.txt", dict_data, "aligner_dictionary")
    if diarizer_method != "none":
        put("diarizer/model.bin", diar_data, "diarizer_weights")
    if include_meta:
        (source_dir / "bundle_meta.json").write_text(
            json.dumps({"version": meta_version or version, "source_origin": source_origin}),
            encoding="utf-8",
        )
    if extra_file is not None:
        ef = source_dir / extra_file[0]
        ef.parent.mkdir(parents=True, exist_ok=True)
        ef.write_bytes(extra_file[1])

    spec = {
        "source_origin": source_origin,
        "version": version,
        "min_macos_major": 14,
        "supported_cpu": ["arm64"],
        "display_name": f"合成候補-{quantization}",
        "asr": {
            "method": "mlx_whisper",
            "runtime_version": "1.0.0",
            "quantization": quantization,
            "segmentation": {"window_sec": 30},
            "thresholds": {"no_speech": 0.6},
        },
        "aligner": {
            "method": "mlx_aligner",
            "runtime_version": "1.0.0",
            "dictionary": "ja-v1",
            "thresholds": {"min_conf": 0.5},
        },
        "diarizer": (
            {"method": "none"}
            if diarizer_method == "none"
            else {"method": diarizer_method, "runtime_version": "3.1.0", "thresholds": {"max_speakers": 4}}
        ),
        "merge_rule": {
            "rule": "asr_only" if diarizer_method == "none" else "overlap_weighted", "version": "1.0", "params": {},
        },
        "device_policy": "metal",
        "artifacts": artifacts,
        "license_terms": {
            "required": diarizer_method == "pyannote_local",
            "acknowledged": license_acknowledged,
            "terms_id": "terms-v1",
        },
        "compile_cache_bytes": compile_cache_bytes,
        "test_audio_bytes": test_audio_bytes,
        "safety_margin_bytes": safety_margin_bytes,
    }
    return spec


def _ample_disk(_path):
    return SimpleNamespace(free=100 * 1024 * 1024)


def test_initial_stage_and_restage_preserve_old_generation_and_never_enable_settings(tmp_path):
    root = tmp_path / "site"
    src = tmp_path / "prefetch"
    spec = _make_bundle(src)

    assert staging.AUTO_ENABLE_SETTINGS is False
    verified = staging.verify_bundle(src, spec, macos_version="15.0", arch="arm64")
    assert verified.status == staging.STATUS_VERIFIED

    first = staging.stage_bundle(root, src, spec, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=1000)
    assert first.status == staging.STATUS_STAGED
    assert first.generation_id.startswith("g-")
    assert first.auto_enable_settings is False
    # 既存 LLM の名前空間ではなく v2 専用名前空間に配置される。
    gen1_dir = root / staging.GENERATIONS_DIR_REL / first.generation_id
    assert gen1_dir.is_dir()
    assert (gen1_dir / "asr/weights.bin").stat().st_mode & 0o777 == 0o400
    # 設定ファイル・DB は一切作らない。
    assert not (root / "config.json").exists()
    assert not (root / "homecare.db").exists()

    inspected = registry.inspect(root, macos_version="15.0", arch="arm64")
    assert len(inspected.candidates) == 1
    assert inspected.candidates[0].status == registry.STATUS_AVAILABLE
    assert inspected.candidates[0].config_digest == first.config_digest

    # 再配置しても既存の世代ディレクトリを上書きせず、新世代を作る。
    second = staging.stage_bundle(
        root, src, spec, stage_id="stg-restage", macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=2000
    )
    assert second.status == staging.STATUS_STAGED
    assert second.generation_id != first.generation_id
    assert gen1_dir.is_dir()
    assert (root / staging.GENERATIONS_DIR_REL / second.generation_id).is_dir()
    # 台帳に重複 ID を作らず 1 件のまま新世代を指す。
    inspected2 = registry.inspect(root, macos_version="15.0", arch="arm64")
    assert len(inspected2.candidates) == 1
    assert inspected2.candidates[0].status == registry.STATUS_AVAILABLE
    assert inspected2.candidates[0].generation_id == second.generation_id


def test_disk_space_partial_file_version_mismatch_unknown_artifact_and_license_refusal(tmp_path):
    root = tmp_path / "site"

    # 容量不足。
    src_space = tmp_path / "src-space"
    spec_space = _make_bundle(src_space, compile_cache_bytes=5000, test_audio_bytes=2000, safety_margin_bytes=3000)
    low = staging.stage_bundle(
        root,
        src_space,
        spec_space,
        macos_version="15.0",
        arch="arm64",
        disk_usage_fn=lambda _: SimpleNamespace(free=1000),
    )
    assert low.status == staging.STATUS_UNAVAILABLE
    assert low.reason == "insufficient_disk_space"
    assert not (root / staging.REGISTRY_FILE_REL).exists()

    # 部分ファイル（途中で切れたファイル）。
    src_partial = tmp_path / "src-partial"
    spec_partial = _make_bundle(src_partial)
    (src_partial / "asr/weights.bin").write_bytes(b"short")
    partial = staging.stage_bundle(
        root, src_partial, spec_partial, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk
    )
    assert partial.status == staging.STATUS_INCOMPLETE
    assert partial.reason == "artifact_size_mismatch"

    # 版不一致。
    src_ver = tmp_path / "src-ver"
    spec_ver = _make_bundle(src_ver, version="2.0.0", meta_version="1.9.0")
    ver_bad = staging.stage_bundle(
        root, src_ver, spec_ver, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk
    )
    assert ver_bad.status == staging.STATUS_UNAVAILABLE
    assert ver_bad.reason == "version_mismatch"

    # 未知の実行物・ファイル混入。
    src_unk = tmp_path / "src-unk"
    spec_unk = _make_bundle(src_unk, extra_file=("extra_tool.sh", b"#!/bin/sh\necho bad\n"))
    unk = staging.stage_bundle(
        root, src_unk, spec_unk, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk
    )
    assert unk.status == staging.STATUS_UNAVAILABLE
    assert unk.reason == "unknown_artifact"

    # 利用条件未確認（pyannote_local）。
    src_terms = tmp_path / "src-terms"
    spec_terms = _make_bundle(src_terms, diarizer_method="pyannote_local", license_acknowledged=False)
    terms_bad = staging.stage_bundle(
        root, src_terms, spec_terms, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk
    )
    assert terms_bad.status == staging.STATUS_UNAVAILABLE
    assert terms_bad.reason == "license_terms_unacknowledged"

    # 非対応 OS / CPU。
    os_bad = staging.verify_bundle(src_space, spec_space, macos_version="13.5", arch="arm64")
    assert os_bad.status == staging.STATUS_UNAVAILABLE and os_bad.reason == "unsupported_os_or_cpu"

    # 不完全な試行の後でも台帳へ一切公開されていない。
    assert registry.inspect(root, macos_version="15.0", arch="arm64").candidates == ()


def test_stop_before_register_concurrent_inspect_and_safe_resume_or_needs_check(tmp_path):
    root = tmp_path / "site"
    src_a = tmp_path / "src-a"
    spec_a = _make_bundle(src_a, quantization="q4")
    res_a = staging.stage_bundle(root, src_a, spec_a, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=100)
    assert res_a.status == staging.STATUS_STAGED

    src_b = tmp_path / "src-b"
    spec_b = _make_bundle(src_b, quantization="fp16", weights_data=b"synthetic-weights-fp16")
    seen_during_stage = []

    def stop_before_register(sid):
        # 登録直前の同時再検査では既存の正常候補 A だけが見え、未完 B は露出しない。
        mid = registry.inspect(root, macos_version="15.0", arch="arm64")
        seen_during_stage.append([c.config_digest for c in mid.candidates])
        raise RuntimeError("simulated stop before register")

    with pytest.raises(RuntimeError):
        staging.stage_bundle(
            root,
            src_b,
            spec_b,
            stage_id="stg-b",
            macos_version="15.0",
            arch="arm64",
            disk_usage_fn=_ample_disk,
            before_register_hook=stop_before_register,
        )

    assert seen_during_stage == [[res_a.config_digest]]
    # 停止後も既存候補 A は無傷。
    after_stop = registry.inspect(root, macos_version="15.0", arch="arm64")
    assert [c.config_digest for c in after_stop.candidates] == [res_a.config_digest]

    # 検証可能段階（verified）から安全に再開できる。
    resumed = staging.stage_bundle(
        root,
        src_b,
        spec_b,
        stage_id="stg-b",
        resume=True,
        macos_version="15.0",
        arch="arm64",
        disk_usage_fn=_ample_disk,
        now=200,
    )
    assert resumed.status == staging.STATUS_STAGED
    assert resumed.resumed_from == "verified"
    final_reg = registry.inspect(root, macos_version="15.0", arch="arm64")
    assert {c.config_digest for c in final_reg.candidates} == {res_a.config_digest, resumed.config_digest}

    # 状態ファイルが破損・改ざんされた再開は needs_check（要確認）で停止する。
    bad_stage = root / staging.STAGING_DIR_REL / "stg-corrupt"
    bad_stage.mkdir(parents=True)
    bad_stage.chmod(0o700)
    (bad_stage / "state.json").write_text(json.dumps({"phase": "copied", "proof": "0" * 64}), encoding="utf-8")
    (bad_stage / "state.json").chmod(0o600)
    needs = staging.stage_bundle(
        root,
        src_b,
        spec_b,
        stage_id="stg-corrupt",
        resume=True,
        macos_version="15.0",
        arch="arm64",
        disk_usage_fn=_ample_disk,
    )
    assert needs.status == staging.STATUS_NEEDS_CHECK
    assert needs.reason == "state_tampered"


def test_gc_dry_run_protects_referenced_rollback_reserved_and_approved_generations(tmp_path):
    root = tmp_path / "site"
    src = tmp_path / "src"
    spec = _make_bundle(src)
    staged = staging.stage_bundle(root, src, spec, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=1000)
    assert staged.status == staging.STATUS_STAGED

    # 承認受領記録も作成しておく。
    level = {
        "corpus": contract.VISIT_SCRIPT,
        "cases": 80,
        "maximum": dict.fromkeys(contract.METRICS, 0.05),
        "scoring_version": "v2.0",
    }
    criteria = tmp_path / "criteria.json"
    criteria.write_text(json.dumps({approval.CODE_V2: level}), encoding="utf-8")
    criteria.chmod(0o600)
    rep = approval.build_v2_report(
        config_digest=staged.config_digest,
        diarizer_mode="none",
        corpus=contract.VISIT_SCRIPT,
        criteria_level=level,
        cases=80,
        metrics=dict.fromkeys(contract.METRICS, 0.01),
        seconds=1.0,
        audio_pcm_sha256=payload_hash("pcm"),
        reference_sha256=payload_hash("ref"),
        scoring_version="v2.0",
        run_conditions_sha256=payload_hash("cond"),
        output_sha256=payload_hash("out"),
        approval="manual",
    )
    approval.accept_v2_approval(
        root, rep, confirm_human=True, reason="承認", criteria_path=criteria, activate=True, now=1001,
        macos_version="15.0", arch="arm64",
    )

    gens = root / staging.GENERATIONS_DIR_REL
    for extra_name in ("g-rollback-001", "g-reserved-001", "g-orphan-001"):
        d = gens / extra_name
        d.mkdir(parents=True)
        d.chmod(0o700)
        (d / "blob.bin").write_bytes(b"1234567890")

    gc = staging.gc_dry_run(
        root,
        rollback_generations=("g-rollback-001",),
        reserved_generations=("g-reserved-001",),
    )
    assert gc["dry_run"] is True
    assert gc["deleted"] == []
    protected_ids = {row["generation_id"]: row["reasons"] for row in gc["protected"]}
    assert staged.generation_id in protected_ids
    assert "approved_or_receipted" in protected_ids[staged.generation_id]
    assert "rollback_target" in protected_ids["g-rollback-001"]
    assert "reserved" in protected_ids["g-reserved-001"]
    assert [row["generation_id"] for row in gc["reclaimable"]] == ["g-orphan-001"]
    # 無断削除されていないこと。
    assert (gens / "g-orphan-001").is_dir()


def test_sanitization_and_cli_subcommands_hide_paths_and_tokens(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(staging._platform, "machine", lambda: "arm64")
    monkeypatch.setattr(staging._platform, "mac_ver", lambda: ("15.0", ("", "", ""), ""))
    leaked = staging.sanitize_public({
        "msg": f"failed at {tmp_path}/secret with HF_TOKEN=hf_ABCDEFGHIJKLMN Bearer secrettoken123",
    })
    dumped = json.dumps(leaked, ensure_ascii=False)
    assert str(tmp_path) not in dumped
    assert "hf_ABCDEFGHIJKLMN" not in dumped
    assert "secrettoken123" not in dumped

    root = tmp_path / "cli-site"
    src = tmp_path / "cli-src"
    spec = _make_bundle(src)
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

    assert staging.main(["--root", str(root), "verify", "--source", str(src), "--spec", str(spec_path)]) == 0
    out_verify = capsys.readouterr().out
    assert str(tmp_path) not in out_verify
    assert json.loads(out_verify)["status"] == staging.STATUS_VERIFIED

    assert staging.main(["--root", str(root), "stage", "--source", str(src), "--spec", str(spec_path)]) == 0
    out_stage = capsys.readouterr().out
    assert str(tmp_path) not in out_stage
    assert json.loads(out_stage)["status"] == staging.STATUS_STAGED

    assert staging.main(["--root", str(root), "status"]) == 0
    out_status = capsys.readouterr().out
    assert str(tmp_path) not in out_status
    assert json.loads(out_status)["auto_enable_settings"] is False

    assert staging.main(["--root", str(root), "gc-dry-run"]) == 0
    out_gc = capsys.readouterr().out
    assert str(tmp_path) not in out_gc
    assert json.loads(out_gc)["dry_run"] is True


def test_space_already_used_by_saved_generations_is_not_required_again(tmp_path):
    needed = staging.estimate_required_bytes(extracted_bytes=100, retained_generations_bytes=0)
    with_saved = staging.estimate_required_bytes(extracted_bytes=100, retained_generations_bytes=10**12)
    assert with_saved["total_required_bytes"] == needed["total_required_bytes"]
    assert with_saved["retained_generations_bytes"] == 10**12

    root, src = tmp_path / "site", tmp_path / "prefetch"
    spec = _make_bundle(src, weights_data=b"w" * 8192)
    free = sum(a["size"] for a in spec["artifacts"]) + 1024 + 512 + 1024
    for index, stage_id in enumerate(("stg-first", "stg-second")):
        result = staging.stage_bundle(
            root, src, spec, stage_id=stage_id, macos_version="15.0", arch="arm64",
            disk_usage_fn=lambda _p: SimpleNamespace(free=free), now=1000 + index,
        )
        assert (result.status, result.reason) == (staging.STATUS_STAGED, "")


def test_a_failure_after_the_registry_was_replaced_keeps_the_generation_it_points_to(tmp_path, monkeypatch):
    root, src = tmp_path / "site", tmp_path / "prefetch"
    spec = _make_bundle(src)
    original = staging.safe_io.atomic_write

    def _replace_then_fail(path, *args, **kwargs):
        original(path, *args, **kwargs)
        if Path(path).name == Path(staging.REGISTRY_FILE_REL).name:
            raise OSError("synthetic fsync failure")

    with monkeypatch.context() as patched:
        patched.setattr(staging.safe_io, "atomic_write", _replace_then_fail)
        with pytest.raises(OSError, match="synthetic fsync failure"):
            staging.stage_bundle(
                root, src, spec, macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=1000)

    listed = registry.inspect(root, macos_version="15.0", arch="arm64").candidates
    assert [c.status for c in listed] == [registry.STATUS_AVAILABLE]
    assert (root / staging.GENERATIONS_DIR_REL / listed[0].generation_id / "asr/weights.bin").is_file()
    again = staging.stage_bundle(
        root, src, spec, stage_id="stg-again", macos_version="15.0", arch="arm64", disk_usage_fn=_ample_disk, now=2000)
    assert again.status == staging.STATUS_STAGED
