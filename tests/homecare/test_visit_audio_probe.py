"""合成スタブで隔離プローブの拒否・段階別失敗・後始末・昇格禁止を検査する。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading

import pytest

import homecare_audio_probe as probe


def _make_candidate(tmp_path: Path, runtime: str = "mlx_whisper_align") -> tuple[probe.ProbeCandidate, Path]:
    base = tmp_path.resolve() / "bundle"
    base.mkdir(parents=True, exist_ok=True)
    base.chmod(0o700)
    exe = base / "runner"
    exe.write_bytes(b"#!/bin/sh\n")
    exe.chmod(0o700)
    model = base / "weights.bin"
    model.write_bytes(b"synthetic-weights")
    model.chmod(0o400)
    sandbox = tmp_path.resolve() / "sandbox-exec"
    sandbox.write_bytes(b"#!/bin/sh\n")
    sandbox.chmod(0o755)
    cand = probe.ProbeCandidate(
        candidate_id="cand-synth-01",
        runtime=runtime,
        executable=str(exe),
        readonly_paths=(str(model),),
        args=("--probe",),
    )
    return cand, sandbox


def _ok_payload(**overrides) -> dict:
    stages = {
        name: {"status": "ok", "reason": "", "elapsed_ms": 5}
        for name in probe.STAGES[:-1]
    }
    stages.update(overrides)
    return {"stages": stages, "returncode": 0}


def test_refuses_non_mac_and_missing_sandbox(tmp_path):
    cand, sandbox = _make_candidate(tmp_path)
    called = []

    def unexpected_runner(*args, **kwargs):
        called.append(True)
        return _ok_payload()

    non_mac = probe.run_probe(
        cand,
        platform="linux",
        sandbox_path=str(sandbox),
        macos_version="15.0",
        arch="arm64",
        runner=unexpected_runner,
        workdir_parent=tmp_path,
    )
    assert non_mac.overall_status == "rejected"
    assert non_mac.reason == "unsupported_platform"
    assert not non_mac.promotable
    assert not called

    no_sbx = probe.run_probe(
        cand,
        platform="darwin",
        sandbox_path=str(tmp_path / "missing-sandbox-exec"),
        macos_version="15.0",
        arch="arm64",
        runner=unexpected_runner,
        workdir_parent=tmp_path,
    )
    assert no_sbx.overall_status == "rejected"
    assert no_sbx.reason == "missing_sandbox"
    assert not no_sbx.promotable
    assert not called


def test_sandbox_profile_denies_network_and_keeps_models_readonly(tmp_path):
    cand, sandbox = _make_candidate(tmp_path)
    workdir = tmp_path.resolve() / "wd"
    workdir.mkdir()
    workdir.chmod(0o700)

    argv = probe.build_probe_command(cand, workdir, platform="darwin", sandbox_path=str(sandbox))
    assert argv[0] == str(sandbox)
    assert argv[1] == "-p"
    profile = argv[2]
    assert profile.startswith("(version 1)(deny default)(deny network*)")
    assert f'(allow file-write* (subpath "{workdir}"))' in profile
    assert f'(allow process-exec (literal "{cand.executable}"))' in profile
    # モデルファイルは file-read* のみで file-write* には絶対に含まれない。
    assert cand.readonly_paths[0] in profile
    write_part = profile.split("(allow file-write*", 1)[1].split(")", 2)[0]
    assert cand.readonly_paths[0] not in write_part

    # モデル領域の配下に作業領域を置く構成は拒否する。
    nested = Path(cand.executable).parent / "nested-wd"
    nested.mkdir()
    nested.chmod(0o700)
    with pytest.raises(ValueError):
        probe.build_sandbox_profile(cand.executable, (str(Path(cand.executable).parent),), nested)

    # symlink モデルは拒否する。
    link_model = tmp_path.resolve() / "link-model"
    os.symlink(cand.readonly_paths[0], link_model)
    with pytest.raises(ValueError, match="symlink_rejected"):
        probe.build_sandbox_profile(cand.executable, (str(link_model),), workdir)


@pytest.mark.parametrize(
    ("stage", "reason"),
    [
        ("deps", "missing_dependency"),
        ("compile", "compile_write_denied"),
        ("device", "device_unsupported"),
        ("workdir", "workdir_write_denied"),
    ],
)
def test_stub_stage_failures_never_mark_verified(tmp_path, stage, reason):
    cand, sandbox = _make_candidate(tmp_path)
    seen_workdirs = []

    def stub_runner(argv, *, probe_input, workdir, timeout_seconds, env):
        assert probe_input == probe.FIXED_PROBE_INPUT
        assert env["HF_HUB_OFFLINE"] == "1"
        assert env["TRANSFORMERS_OFFLINE"] == "1"
        assert (workdir.stat().st_mode & 0o777) == 0o700
        seen_workdirs.append(workdir)
        return _ok_payload(**{stage: {"status": "failed", "reason": reason, "elapsed_ms": 12}})

    res = probe.run_probe(
        cand,
        platform="darwin",
        sandbox_path=str(sandbox),
        macos_version="15.2",
        arch="arm64",
        runner=stub_runner,
        workdir_parent=tmp_path,
        measured=True,
    )
    assert res.overall_status == "failed"
    assert res.reason == reason
    assert res.stage_map()[stage].status == "failed"
    assert res.stage_map()[stage].reason == reason
    assert not res.promotable
    assert not probe.can_promote(res)
    assert len(seen_workdirs) == 1 and not seen_workdirs[0].exists()
    expected_compat = probe.STATUS_UNSUPPORTED if reason == "device_unsupported" else probe.STATUS_UNVERIFIED
    assert probe.compatibility_status(cand.runtime, "15.2", arch="arm64", probe_result=res) == expected_compat


def test_timeout_kills_process_group_and_cleans_workdir(tmp_path):
    cand, sandbox = _make_candidate(tmp_path)
    killed = []
    waited = []

    def killpg(pid, sig):
        if killed:
            raise ProcessLookupError
        killed.append((pid, sig))

    created_env = {}

    class HangingChild:
        pid = 4321
        returncode = None
        stdin = None
        stdout = None
        stderr = None

        def communicate(self, data, timeout=None):
            raise subprocess.TimeoutExpired(cmd=["stub"], timeout=timeout)

        def wait(self, timeout=None):
            waited.append(timeout)
            self.returncode = -9
            return -9

    def fake_popen(argv, **kwargs):
        assert kwargs["start_new_session"] is True
        assert kwargs["cwd"] == "/"
        created_env.update(kwargs["env"])
        return HangingChild()

    res = probe.run_probe(
        cand,
        platform="darwin",
        sandbox_path=str(sandbox),
        macos_version="15.0",
        arch="arm64",
        timeout_seconds=1.0,
        workdir_parent=tmp_path,
        popen_factory=fake_popen,
        killpg_fn=killpg,
        measured=True,
    )
    assert res.overall_status == "failed"
    assert res.reason == "timeout"
    assert res.cleanup_verified is True
    assert not res.promotable
    assert killed and killed[0][0] == 4321
    assert waited
    assert not Path(created_env["TMPDIR"]).exists()


def test_a_worker_left_by_a_finished_probe_is_terminated(tmp_path):
    cand, sandbox = _make_candidate(tmp_path)
    workers = []

    def popen(_argv, **kwargs):
        # 試験の後始末の制限により、終了できるのは試験の子孫だけなので、残る子は試験側から同じグループへ入れる。
        assert kwargs.pop("start_new_session") is True
        script = f"import sys; sys.stdin.buffer.read(); print({json.dumps(_ok_payload())!r})"
        leader = subprocess.Popen([sys.executable, "-c", script], process_group=0, **kwargs)
        worker = subprocess.Popen(["/bin/sleep", "60"], process_group=leader.pid, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        workers.append(worker)
        threading.Thread(target=worker.wait, daemon=True).start()
        return leader

    try:
        res = probe.run_probe(
            cand, platform="darwin", sandbox_path=str(sandbox), macos_version="15.0", arch="arm64",
            workdir_parent=tmp_path, popen_factory=popen, measured=True,
        )
        assert res.stage_map()["launch"].status == "ok"
        assert res.cleanup_verified is True
        assert workers[0].wait(timeout=5) == -signal.SIGKILL
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()


def test_a_group_that_stays_after_the_probe_exits_fails_the_cleanup(tmp_path, monkeypatch):
    cand, sandbox = _make_candidate(tmp_path)
    monkeypatch.setattr(probe, "KILL_WAIT_SECONDS", 0.0)
    signals = []

    class ExitedChild:
        pid = 9998
        returncode = 0
        stdin = stdout = stderr = None

        def communicate(self, data, timeout=None):
            return json.dumps(_ok_payload()).encode("utf-8"), b""

    res = probe.run_probe(
        cand, platform="darwin", sandbox_path=str(sandbox), macos_version="15.0", arch="arm64",
        workdir_parent=tmp_path, popen_factory=lambda *a, **kw: ExitedChild(),
        killpg_fn=lambda pid, sig: signals.append((pid, sig)), measured=True,
    )
    assert signals == [(9998, signal.SIGKILL), (9998, 0)]
    assert res.cleanup_verified is False
    assert (res.overall_status, res.stage_map()["cleanup"].reason) == ("failed", "cleanup_group_remained")
    assert not res.promotable


def test_cleanup_failure_marks_probe_failed_and_blocks_promotion(tmp_path):
    cand, sandbox = _make_candidate(tmp_path)

    class UnkillableChild:
        pid = 9999
        returncode = None
        stdin = None
        stdout = None
        stderr = None

        def communicate(self, data, timeout=None):
            return json.dumps(_ok_payload()).encode("utf-8"), b""

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd=["stub"], timeout=timeout)

    res = probe.run_probe(
        cand,
        platform="darwin",
        sandbox_path=str(sandbox),
        macos_version="15.0",
        arch="arm64",
        workdir_parent=tmp_path,
        popen_factory=lambda *a, **kw: UnkillableChild(),
        killpg_fn=lambda pid, sig: None,
        measured=True,
    )
    assert res.overall_status == "failed"
    assert res.cleanup_verified is False
    assert res.stage_map()["cleanup"].status == "failed"
    assert not res.promotable
    assert not probe.can_promote(res)


def test_unmeasured_stub_cannot_be_promoted_and_public_hides_paths(tmp_path):
    cand, sandbox = _make_candidate(tmp_path)

    unmeasured = probe.run_probe(
        cand,
        platform="darwin",
        sandbox_path=str(sandbox),
        macos_version="15.0",
        arch="arm64",
        runner=lambda *a, **kw: _ok_payload(),
        workdir_parent=tmp_path,
        measured=False,
    )
    assert unmeasured.overall_status == probe.STATUS_UNVERIFIED
    assert not unmeasured.promotable
    assert not probe.can_promote(unmeasured)
    assert probe.compatibility_status(cand.runtime, "15.0", arch="arm64", probe_result=unmeasured) == probe.STATUS_UNVERIFIED

    # 注入スタブでは measured=True を渡しても実測扱いに昇格しない（昇格は実機プローブ結果のみ）。
    stub_measured = probe.run_probe(
        cand,
        platform="darwin",
        sandbox_path=str(sandbox),
        macos_version="15.0",
        arch="arm64",
        runner=lambda *a, **kw: _ok_payload(),
        workdir_parent=tmp_path,
        measured=True,
    )
    assert stub_measured.overall_status == probe.STATUS_UNVERIFIED
    assert stub_measured.measured is False
    assert not probe.can_promote(stub_measured)
    assert probe.compatibility_status(cand.runtime, "15.0", arch="arm64", probe_result=stub_measured) == probe.STATUS_UNVERIFIED

    measured = probe.ProbeResult(
        candidate_id=cand.candidate_id,
        runtime=cand.runtime,
        macos_version="15.0",
        arch="arm64",
        overall_status=probe.STATUS_VERIFIED,
        reason="",
        stages=stub_measured.stages,
        cleanup_verified=True,
        measured=True,
    )
    assert measured.promotable is True
    assert probe.can_promote(measured) is True
    assert probe.compatibility_status(cand.runtime, "15.0", arch="arm64", probe_result=measured) == probe.STATUS_VERIFIED

    public_json = json.dumps(stub_measured.public(), ensure_ascii=False)
    assert str(tmp_path) not in public_json
    assert cand.executable not in public_json


def test_runtime_requirements_and_macos_matrix():
    assert set(probe.RUNTIME_REQUIREMENTS) == {"mlx_whisper_align", "pyannote_local", "fluidaudio_coreml"}
    assert "aligner_dictionary" in probe.RUNTIME_REQUIREMENTS["mlx_whisper_align"]["required_artifacts"]
    assert probe.RUNTIME_REQUIREMENTS["pyannote_local"]["license_precondition"] is True
    assert "coreml_preconverted_bundle" in probe.RUNTIME_REQUIREMENTS["fluidaudio_coreml"]["required_artifacts"]

    assert probe.compatibility_status("mlx_whisper_align", "13.6", arch="arm64") == probe.STATUS_UNSUPPORTED
    assert probe.compatibility_status("mlx_whisper_align", "15.1", arch="x86_64") == probe.STATUS_UNSUPPORTED
    assert probe.compatibility_status("mlx_whisper_align", "15.1", arch="arm64") == probe.STATUS_UNVERIFIED
    assert probe.compatibility_status("unknown_rt", "15.1", arch="arm64") == probe.STATUS_UNSUPPORTED

    matrix = probe.runtime_matrix_public()
    for name in probe.RUNTIME_REQUIREMENTS:
        assert matrix["runtimes"][name]["verification_steps"]
        assert matrix["runtimes"][name]["unverified_items"]
        assert matrix["runtimes"][name]["rollback_steps"]


@pytest.mark.parametrize("status", [[], {}, ["ok"], None, 1])
def test_a_stage_status_of_the_wrong_type_is_an_invalid_payload(status):
    assert probe._parse_stage_payload(json.dumps(_ok_payload()).encode("utf-8")) is not None
    payload = _ok_payload(**{probe.STAGES[0]: {"status": status, "elapsed_ms": 1}})
    assert probe._parse_stage_payload(json.dumps(payload).encode("utf-8")) is None
