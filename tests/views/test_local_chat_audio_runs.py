"""Tests for VA19 (#1678): visit-audio benchmark runs API (inspect/plan/start/cancel/status).

All fixtures are strictly synthetic; compare_audio_backends.py subprocesses are stubbed.
"""
from __future__ import annotations

import ast
from email.message import Message
import fcntl
import hashlib
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

import homecare_audio_approval as audio_approval
import homecare_audio_registry as audio_registry
import homecare_catalog
import homecare_sessions
import homecare_settings
import homecare_store
import local_chat_audio_ops as ops
import local_chat_audio_runs as runs
import local_chat_homecare as hc
import mcs_util
from visit_audio_testkit import synthetic_engine


def _setup_office(tmp_path: Path, monkeypatch, *, benchmark_enabled: bool = True, switch_enabled: bool = False):
    root = tmp_path / "office"
    data = root / "data"
    snaps = data / "snapshots"
    snaps.mkdir(parents=True, mode=0o700)
    snapshot = snaps / "ledger-snapshot.db"
    snapshot.write_bytes(b"")
    homecare = homecare_store.default_path(root)
    registry = homecare_catalog.registry(("pharmacy",))
    db = homecare_store.connect(homecare, registry.modules)
    tok = homecare_sessions.issue_enrollment(db, first_admin=True)
    admin_cookie, admin_staff = homecare_sessions.redeem(
        db, tok, "admin@example.invalid", registry=registry, name="合成 管理者",
    )
    admin_id = int(admin_staff["staff_id"])
    changes = []
    if benchmark_enabled:
        changes.append({"key": ops.BENCHMARK_ENABLED_KEY, "value": True, "expected_version": 0})
    if switch_enabled:
        changes.append({"key": ops.SWITCH_ENABLED_KEY, "value": True, "expected_version": 0})
    if changes:
        with homecare_store.transaction(db):
            homecare_settings.update_tx(
                db, registry, admin_id, changes, reason="合成テスト", admin=True, resident=True,
            )
    db.close()

    monkeypatch.setattr(mcs_util, "HOME", str(root))
    monkeypatch.setattr(audio_registry._platform, "machine", lambda: "arm64")
    monkeypatch.setattr(audio_registry._platform, "mac_ver", lambda: ("15.0", ("", "", ""), ""))
    ops.clear_status_cache()
    runs._ACTIVE_CHILDREN.clear()

    server = SimpleNamespace(
        homecare=homecare,
        homecare_registry=registry,
        snapshot=snapshot,
        access_log_dir=data,
        tailnet_host="synthetic.example.ts.net",
        allowed=None,
        read_only=False,
        demo=False,
        csrf="synthetic-csrf",
    )
    return SimpleNamespace(
        root=root,
        homecare=homecare,
        registry=registry,
        server=server,
        admin_id=admin_id,
        admin_cookie=admin_cookie,
        admin_user={"staff_id": admin_id, "name": "合成 管理者", "admin": True},
    )


def _make_handler(server, *, user, cookie, csrf_ok=True):
    headers = Message()
    if cookie:
        headers["Cookie"] = f"{hc.SESSION_COOKIE}={cookie}"
    responses: list[tuple[int, dict]] = []
    return SimpleNamespace(
        server=server,
        user=user,
        login="admin@example.invalid",
        headers=headers,
        _cookie_header=lambda: headers.get("Cookie"),
        _csrf_ok=lambda content_type="application/json": csrf_ok,
        _csrf_matches=lambda: csrf_ok,
        _json=lambda code, payload, **_kw: responses.append((code, payload)),
        _error=lambda code, err_code: responses.append((code, {"error": err_code})),
        _audit=lambda op, kind, **fields: True,
        responses=responses,
    )


def _install_registry(root: Path):
    gen1 = root / audio_registry.V2_GENERATIONS_REL / "gen-a"
    gen1.mkdir(parents=True, mode=0o700)
    f1 = gen1 / "asr.bin"
    f1.write_bytes(b"weights-a")
    os.chmod(f1, 0o600)
    sha1 = hashlib.sha256(b"weights-a").hexdigest()

    gen2 = root / audio_registry.V2_GENERATIONS_REL / "gen-b"
    gen2.mkdir(parents=True, mode=0o700)
    f2 = gen2 / "asr.bin"
    f2.write_bytes(b"weights-b")
    os.chmod(f2, 0o600)
    sha2 = hashlib.sha256(b"weights-b").hexdigest()

    entries = [
        {
            "entry_id": "cand-a",
            "display_name": "合成候補A",
            "generation_id": "gen-a",
            "asr": {"method": "mlx_whisper", "runtime_version": "1.0", "quantization": "fp16"},
            "aligner": {"method": "none"},
            "diarizer": {"method": "none"},
            "merge_rule": {"rule": "asr_only", "version": "1.0"},
            "device_policy": "auto_local",
            "artifacts": [synthetic_engine(gen1),
                          {"role": "asr_weights", "relpath": "asr.bin", "size": 9, "sha256": sha1}],
        },
        {
            "entry_id": "cand-b",
            "display_name": "合成候補B",
            "generation_id": "gen-b",
            "asr": {"method": "mlx_whisper", "runtime_version": "1.0", "quantization": "8bit"},
            "aligner": {"method": "none"},
            "diarizer": {"method": "none"},
            "merge_rule": {"rule": "asr_only", "version": "1.0"},
            "device_policy": "auto_local",
            "artifacts": [synthetic_engine(gen2),
                          {"role": "asr_weights", "relpath": "asr.bin", "size": 9, "sha256": sha2}],
        },
    ]
    ops.write_private_json_atomic(root / audio_registry.V2_REGISTRY_REL, {"version": 2, "candidates": entries})
    insp = audio_registry.inspect(root, verify_hashes=True)
    return insp.candidates, f1


def test_runs_module_has_zero_eval_imports():
    src = Path(runs.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    eval_dir = Path(runs.__file__).resolve().parents[2] / "homecare" / "eval"
    eval_mods = {p.stem for p in eval_dir.glob("*.py")}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in eval_mods
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in eval_mods


def test_plan_identifies_fluid_audio_by_its_registered_thresholds():
    for step, duration, profile, group in (
        (0.2, 1.0, "fluidaudio_standard", "diarization_fluidaudio_standard"),
        (0.1, 0.0, "fluidaudio_short_turn", "diarization_fluidaudio_short_turn"),
        (0.1, 0.5, "fluidaudio_diarizer", "diarization_fluidaudio_standard"),
    ):
        cand = SimpleNamespace(
            candidate_id="a-" + "1" * 20, display_name="合成", config_digest="1" * 64,
            asr={"method": "mlx_whisper"}, aligner={"method": "mlx_aligner"},
            diarizer={"method": "fluidaudio_diarizer", "thresholds": {"step_ratio": step, "min_duration_s": duration}},
        )
        for mode, expected_group in (("diarization_stage", group), ("end_to_end", "full_combination")):
            plan = runs._map_registry_candidate(cand, mode=mode)
            assert (plan["diarizer_profile"], plan["stage_group"]) == (profile, expected_group)
            assert (plan["asr_profile"], plan["aligner_profile"]) == ("mlx_whisper", "mlx_aligner")
            assert plan["config_digest"] == cand.config_digest


def test_runs_flag_isolation_and_forbidden_inputs(tmp_path, monkeypatch):
    env = _setup_office(tmp_path, monkeypatch, benchmark_enabled=False, switch_enabled=True)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)

    # benchmark_enabled OFF rejects inspect/plan/start even when switch_enabled is ON.
    runs.change(handler, {"action": "inspect"})
    assert handler.responses[-1] == (403, {"error": "benchmark_disabled"})

    # Enable benchmark flag and verify arbitrary audio paths are rejected.
    env2 = _setup_office(tmp_path / "en", monkeypatch, benchmark_enabled=True)
    h2 = _make_handler(env2.server, user=env2.admin_user, cookie=env2.admin_cookie)
    runs.change(h2, {"action": "plan", "candidates": ["a-" + "0" * 20], "audio_path": "/tmp/evil.wav"})
    assert h2.responses[-1] == (400, {"error": "bad_request"})


def test_runs_inspect_plan_start_idempotent_concurrency_and_rechecks(tmp_path, monkeypatch):
    env = _setup_office(tmp_path, monkeypatch, benchmark_enabled=True)
    cands, f1 = _install_registry(env.root)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)

    # 1. inspect writes nothing and returns registry candidates.
    runs.change(handler, {"action": "inspect"}, now=2000.0)
    code, insp_body = handler.responses[-1]
    assert code == 200 and insp_body["diagnostic_only"] is True and insp_body["approval_eligible"] is False
    assert len(insp_body["registry"]["candidates"]) == 2
    assert not (env.root / runs.RUNS_DIR_REL).exists()

    # 2. plan fixes candidates, exclusions, plan_digest, and writes 0600 files.
    missing_cid = "a-" + "f" * 20
    runs.change(
        handler,
        {"action": "plan", "candidates": [cands[0].candidate_id, missing_cid], "warm_repeats": 2},
        now=2001.0,
    )
    code, plan_body = handler.responses[-1]
    assert code == 200
    run_id = plan_body["run_id"]
    plan_digest = plan_body["plan_digest"]
    assert len(plan_body["selected_candidates"]) == 1
    assert len(plan_body["excluded_candidates"]) == 1
    assert plan_body["excluded_candidates"][0]["excluded_reason"] == "candidate_not_found"
    assert plan_body["business_impact"]["max_concurrent_runs"] == 1
    assert plan_body["diagnostic_only"] is True and plan_body["approval_eligible"] is False

    # Verify plan.json permissions are 0600 and has no active.json side effect.
    plan_path = env.root / runs.RUNS_DIR_REL / run_id / runs.PLAN_FILENAME
    assert (plan_path.stat().st_mode & 0o777) == 0o600
    assert not (env.root / audio_approval.ACTIVE_POINTER_REL).exists()

    # 3. Wrong plan_digest is rejected.
    runs.change(handler, {"action": "start", "run_id": run_id, "plan_digest": "0" * 64}, now=2002.0)
    assert handler.responses[-1][0] == 409 and handler.responses[-1][1]["error"] == "stale_plan"

    # 4. Start launches subprocess once; resending same run_id + plan_digest is idempotent!
    launched: list[tuple[Path, str, Path]] = []

    class _FakeProc:
        def __init__(self, alive=True):
            self._alive = alive

        def poll(self):
            return None if self._alive else 0

    fake_proc = _FakeProc(alive=True)

    def _stub_launch(root_arg, rid_arg, ppath_arg):
        launched.append((root_arg, rid_arg, ppath_arg))
        return fake_proc

    runs.change(
        handler,
        {"action": "start", "run_id": run_id, "plan_digest": plan_digest},
        now=2003.0,
        launcher=_stub_launch,
    )
    assert handler.responses[-1][0] == 202 and handler.responses[-1][1]["idempotent"] is False
    assert len(launched) == 1 and launched[0][1] == run_id

    runs.change(
        handler,
        {"action": "start", "run_id": run_id, "plan_digest": plan_digest},
        now=2004.0,
        launcher=_stub_launch,
    )
    assert handler.responses[-1][0] == 202 and handler.responses[-1][1]["idempotent"] is True
    assert len(launched) == 1

    # 5. Another run_id while first is running is rejected (max 1 concurrent!).
    runs.change(handler, {"action": "plan", "candidates": [cands[1].candidate_id]}, now=2005.0)
    plan2 = handler.responses[-1][1]
    runs.change(
        handler,
        {"action": "start", "run_id": plan2["run_id"], "plan_digest": plan2["plan_digest"]},
        now=2006.0,
        launcher=_stub_launch,
    )
    assert handler.responses[-1][0] == 409 and handler.responses[-1][1]["error"] == "run_busy"

    # 6. Once first finishes, tampering with candidate artifact blocks starting second run!
    fake_proc._alive = False
    f1.write_bytes(b"tampered!!")
    runs.change(handler, {"action": "plan", "candidates": [cands[1].candidate_id]}, now=2007.0)
    plan3 = handler.responses[-1][1]
    # Change settings between plan and start -> settings_changed.
    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        with homecare_store.transaction(db):
            homecare_settings.update_tx(
                db, env.registry, env.admin_id,
                [{"key": ops.SWITCH_ENABLED_KEY, "value": True, "expected_version": 0}],
                reason="設定変更テスト", admin=True, resident=True,
            )
    finally:
        db.close()
    runs.change(
        handler,
        {"action": "start", "run_id": plan3["run_id"], "plan_digest": plan3["plan_digest"]},
        now=2008.0,
        launcher=_stub_launch,
    )
    assert handler.responses[-1][0] == 409 and handler.responses[-1][1]["error"] == "settings_changed"


def test_finished_child_is_reaped_without_another_request():
    reaped = threading.Event()
    runs._reap_in_background(SimpleNamespace(wait=reaped.set))
    assert reaped.wait(5)
    runs._reap_in_background(SimpleNamespace())  # wait を持たない代替は何もしない


def test_runs_cancel_ownership_states_and_safe_history(tmp_path, monkeypatch):
    env = _setup_office(tmp_path, monkeypatch, benchmark_enabled=True)
    cands, _ = _install_registry(env.root)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)

    runs.change(handler, {"action": "plan", "candidates": [cands[0].candidate_id]}, now=3000.0)
    run_id = handler.responses[-1][1]["run_id"]
    run_dir = env.root / runs.RUNS_DIR_REL / run_id

    # Hold run.lock to simulate live runner process.
    lock_fd = os.open(run_dir / runs.LOCK_FILENAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    cancel_calls: list[str] = []

    def _stub_cancel(root_arg, rid_arg):
        cancel_calls.append(rid_arg)
        ops.write_private_json_atomic(run_dir / runs.CANCEL_FILENAME, {"run_id": rid_arg, "requested_at": 3001.0})
        return SimpleNamespace(returncode=0, stdout='{"ok": true}', stderr="")

    try:
        # First cancel -> accepted (202, alive=True).
        runs.change(handler, {"action": "cancel", "run_id": run_id}, now=3001.0, cancel_cli=_stub_cancel)
        code, c1 = handler.responses[-1]
        assert code == 202 and c1["cancel_state"] == "accepted" and c1["alive"] is True

        # Second cancel while still alive -> waiting_exit.
        runs.change(handler, {"action": "cancel", "run_id": run_id}, now=3002.0, cancel_cli=_stub_cancel)
        code, c2 = handler.responses[-1]
        assert code == 202 and c2["cancel_state"] == "waiting_exit"
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)

    # After lock released with work/ still present -> recovery_required.
    (run_dir / runs.WORK_DIRNAME).mkdir(mode=0o700)
    runs.change(handler, {"action": "cancel", "run_id": run_id}, now=3003.0, cancel_cli=_stub_cancel)
    code, c3 = handler.responses[-1]
    assert code == 200 and c3["cancel_state"] == "recovery_required" and c3["recovery_required"] is True

    # Once work/ cleaned -> release_verified.
    (run_dir / runs.WORK_DIRNAME).rmdir()
    runs.change(handler, {"action": "cancel", "run_id": run_id}, now=3004.0, cancel_cli=_stub_cancel)
    code, c4 = handler.responses[-1]
    assert code == 200 and c4["cancel_state"] == "release_verified" and c4["recovery_required"] is False

    # Foreign office run cannot be cancelled!
    foreign_dir = env.root / runs.RUNS_DIR_REL / "foreign-run-1"
    ops.write_private_json_atomic(
        foreign_dir / runs.META_FILENAME,
        {"schema_version": 1, "run_id": "foreign-run-1", "office_fingerprint": "0" * 64, "status": "started"},
    )
    before_calls = len(cancel_calls)
    runs.change(handler, {"action": "cancel", "run_id": "foreign-run-1"}, now=3005.0, cancel_cli=_stub_cancel)
    assert handler.responses[-1] == (403, {"error": "office_mismatch"})
    assert len(cancel_calls) == before_calls

    # GET api/ops/audio.runs hides foreign runs and never leaks work/paths/text.
    ops.write_private_json_atomic(
        run_dir / runs.STATE_FILENAME,
        {
            "schema_version": 1,
            "run_id": run_id,
            "phase": "finished",
            "outcome": "completed",
            "succeeded": True,
            "plan_digest": "a" * 64,
            "settings_digest": "b" * 64,
            "created_at": 3000.0,
            "updated_at": 3005.0,
            "finished_at": 3005.0,
            "recovery_verified": True,
            "recovery_required": False,
            "summary_saved": True,
            "work_dir": str(run_dir / "work"),
            "candidates": [],
        },
    )
    runs.status(handler, "", now=3006.0)
    code, status_body = handler.responses[-1]
    assert code == 200
    assert all(h["run_id"] != "foreign-run-1" for h in status_body["history"])
    serialized = json.dumps(status_body, ensure_ascii=False)
    assert str(env.root) not in serialized
    assert "work_dir" not in serialized


def test_runs_change_stops_before_acting_when_the_access_log_cannot_be_written(tmp_path, monkeypatch):
    env = _setup_office(tmp_path, monkeypatch, benchmark_enabled=True)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)
    handler._audit = lambda op, kind, **fields: False
    monkeypatch.setattr(runs, "_do_inspect", lambda *args: pytest.fail("acted without an access log"))

    runs.change(handler, {"action": "inspect"})

    assert handler.responses == [(503, {"error": "access_log_unavailable"})]
