"""Tests for VA21 (#1680): visit-audio v2 configuration switch plan/reserve/commit/cancel/restore.

All fixtures are strictly synthetic; LLM ~/.mcs-llm-switch/restore.json is never touched.
"""
from __future__ import annotations

from contextlib import contextmanager
from email.message import Message
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_audio as audio
import homecare_audio_approval as audio_approval
import homecare_audio_isolation as audio_isolation
import homecare_audio_probe as audio_probe
import homecare_audio_registry as audio_registry
import homecare_catalog
import homecare_inference_contract as contract
import homecare_sessions
import homecare_settings
import homecare_store
import local_chat_audio_ops as ops
import local_chat_audio_switch as switch
import local_chat_homecare as hc
import mcs_util
from visit_audio_testkit import synthetic_engine


def _make_criteria(tmp_path: Path, *, max_age_days: int = 365) -> tuple[Path, dict]:
    level = {
        "corpus": contract.VISIT_SCRIPT,
        "cases": 10,
        "scoring_version": "v2.0",
        "allowed_diarizers": ["none", "fluidaudio_diarizer"],
        "reference_sha256": "1" * 64,
        "run_conditions_sha256": "2" * 64,
        "max_age_days": max_age_days,
        "maximum": {k: (1.0 if k == "correct_empty" else 0.1) for k in contract.METRICS},
        "minimum_correct_empty": 0.8,
    }
    path = tmp_path / "criteria.json"
    path.write_text(json.dumps({audio_approval.CODE_V2: level}), encoding="utf-8")
    return path, level


def _setup_office(tmp_path: Path, monkeypatch, *, switch_enabled: bool = True, benchmark_enabled: bool = False):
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
    if switch_enabled:
        changes.append({"key": ops.SWITCH_ENABLED_KEY, "value": True, "expected_version": 0})
    if benchmark_enabled:
        changes.append({"key": ops.BENCHMARK_ENABLED_KEY, "value": True, "expected_version": 0})
    if changes:
        with homecare_store.transaction(db):
            homecare_settings.update_tx(
                db, registry, admin_id, changes, reason="合成テスト", admin=True, resident=True,
            )
    db.close()

    import homecare_audio_locks as audio_locks
    import llm_operation

    monkeypatch.setattr(mcs_util, "HOME", str(root))
    monkeypatch.setattr(audio_registry._platform, "machine", lambda: "arm64")
    monkeypatch.setattr(audio_registry._platform, "mac_ver", lambda: ("15.0", ("", "", ""), ""))
    monkeypatch.setattr(
        audio_locks,
        "observe_resources",
        lambda **_kw: audio_locks.ResourceSnapshot(
            pressure=1,
            headroom_bytes=4 * 1024**3,
            swap_bytes=64 * 1024**2,
            observed_at=1.0,
        ),
    )
    monkeypatch.setattr(llm_operation, "ROOT", tmp_path / ".mcs-llm-switch")
    monkeypatch.delenv("MCS_LLM_ADMISSION", raising=False)
    ops.clear_status_cache()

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


def _install_two_candidates_and_approve(root: Path, criteria_path: Path, level: dict, *, now_ts: float = 10000.0):
    gen_a = root / audio_registry.V2_GENERATIONS_REL / "gen-a"
    gen_a.mkdir(parents=True, mode=0o700)
    fa = gen_a / "asr.bin"
    fa.write_bytes(b"weights-alpha")
    os.chmod(fa, 0o600)
    sha_a = hashlib.sha256(b"weights-alpha").hexdigest()

    gen_b = root / audio_registry.V2_GENERATIONS_REL / "gen-b"
    gen_b.mkdir(parents=True, mode=0o700)
    fb = gen_b / "asr.bin"
    fb.write_bytes(b"weights-beta")
    os.chmod(fb, 0o600)
    sha_b = hashlib.sha256(b"weights-beta").hexdigest()
    db_bin = gen_b / "diar.bin"
    db_bin.write_bytes(b"diar-beta")
    os.chmod(db_bin, 0o600)
    sha_db = hashlib.sha256(b"diar-beta").hexdigest()

    entries = [
        {
            "entry_id": "cand-a",
            "display_name": "合成構成A",
            "generation_id": "gen-a",
            "asr": {"method": "mlx_whisper", "runtime_version": "1.0", "quantization": "fp16"},
            "aligner": {"method": "none"},
            "diarizer": {"method": "none"},
            "merge_rule": {"rule": "asr_only", "version": "1.0"},
            "device_policy": "auto_local",
            "artifacts": [synthetic_engine(gen_a),
                          {"role": "asr_weights", "relpath": "asr.bin", "size": 13, "sha256": sha_a}],
        },
        {
            "entry_id": "cand-b",
            "display_name": "合成構成B",
            "generation_id": "gen-b",
            "asr": {"method": "mlx_whisper", "runtime_version": "1.0", "quantization": "8bit"},
            "aligner": {"method": "none"},
            "diarizer": {"method": "fluidaudio_diarizer", "runtime_version": "1.0"},
            "merge_rule": {"rule": "overlap_weighted", "version": "1.0"},
            "device_policy": "auto_local",
            "artifacts": [
                synthetic_engine(gen_b), {"role": "asr_weights", "relpath": "asr.bin", "size": 12, "sha256": sha_b},
                {"role": "diarizer_weights", "relpath": "diar.bin", "size": 9, "sha256": sha_db},
            ],
        },
    ]
    ops.write_private_json_atomic(root / audio_registry.V2_REGISTRY_REL, {"version": 2, "candidates": entries})
    insp = audio_registry.inspect(root, verify_hashes=True)
    cand_a, cand_b = insp.candidates[0], insp.candidates[1]

    def _approve(cand, diar_mode):
        rep = audio_approval.build_v2_report(
            config_digest=cand.config_digest,
            diarizer_mode=diar_mode,
            corpus=contract.VISIT_SCRIPT,
            criteria_level=level,
            cases=10,
            metrics={k: (0.95 if k == "correct_empty" else 0.01) for k in contract.METRICS},
            seconds=12.0,
            audio_pcm_sha256="3" * 64,
            reference_sha256="1" * 64,
            scoring_version="v2.0",
            run_conditions_sha256="2" * 64,
            output_sha256="4" * 64,
            diagnostic_only=False,
            approval="manual",
        )
        return audio_approval.accept_v2_approval(
            root,
            rep,
            confirm_human=True,
            reason="合成承認テスト",
            criteria_path=criteria_path,
            activate=False,
            now=now_ts,
        )

    rec_a = _approve(cand_a, "none")
    rec_b = _approve(cand_b, "fluidaudio_diarizer")
    return cand_a, rec_a, cand_b, rec_b, fa


def test_switch_flag_is_independent_and_unapproved_mix_rejected(tmp_path, monkeypatch):
    criteria_path, level = _make_criteria(tmp_path)
    # switch_enabled OFF even while benchmark_enabled ON -> 403 switch_disabled.
    env_off = _setup_office(tmp_path / "off", monkeypatch, switch_enabled=False, benchmark_enabled=True)
    cand_a, _, _, _, _ = _install_two_candidates_and_approve(env_off.root, criteria_path, level)
    h_off = _make_handler(env_off.server, user=env_off.admin_user, cookie=env_off.admin_cookie)
    switch.change(
        h_off,
        {"action": "plan", "target_config_digest": cand_a.config_digest, "target_diarizer_mode": "none"},
        now=10010.0,
        criteria_path=criteria_path,
    )
    assert h_off.responses[-1] == (403, {"error": "switch_disabled"})

    # Unapproved diarizer mix-and-match rejected with 409 unapproved_combination.
    env = _setup_office(tmp_path / "on", monkeypatch, switch_enabled=True)
    cand_a, _, _, _, _ = _install_two_candidates_and_approve(env.root, criteria_path, level)
    h = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)
    switch.change(
        h,
        {
            "action": "plan",
            "target_config_digest": cand_a.config_digest,
            "target_diarizer_mode": "fluidaudio_diarizer",
        },
        now=10010.0,
        criteria_path=criteria_path,
    )
    assert h.responses[-1] == (409, {"error": "unapproved_combination"})


def test_first_time_plan_reserve_drain_commit_never_auto_enables_settings(tmp_path, monkeypatch):
    criteria_path, level = _make_criteria(tmp_path)
    env = _setup_office(tmp_path, monkeypatch, switch_enabled=True)
    cand_a, rec_a, _, _, _ = _install_two_candidates_and_approve(env.root, criteria_path, level, now_ts=10000.0)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)

    # First-time plan (no active.json yet).
    switch.change(
        handler,
        {
            "action": "plan",
            "target_config_digest": cand_a.config_digest,
            "target_diarizer_mode": "none",
            "expected_version": 0,
            "ttl_seconds": 600,
        },
        now=10010.0,
        criteria_path=criteria_path,
    )
    code, plan_res = handler.responses[-1]
    assert code == 200 and plan_res["first_activation"] is True and plan_res["settings_auto_enabled"] is False
    op_id = plan_res["operation_id"]

    # Insert an active recording row to verify reserve keeps current state and waits for drain.
    import homecare_audio as audio

    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        with audio.consent_change(db, env.registry):
            pid = db.execute("INSERT INTO patients(name, created_at, updated_at) VALUES('合成 花子', 10000, 10000)").lastrowid
            cid = db.execute(
                "INSERT INTO audio_consents(patient_id, version, explained_on, recipient, recording, actor, created_at) "
                "VALUES(?, 1, '2026-12-01', 'self', 'agreed', ?, 10000)",
                (pid, env.admin_id),
            ).lastrowid
            vid = db.execute(
                "INSERT INTO visits(patient_id, visit_date, status, kind, created_at, updated_at) "
                "VALUES(?, '2026-12-28', 'planned', 'pharmacy.home', 10000, 10000)",
                (pid,),
            ).lastrowid
            aid = db.execute(
                "INSERT INTO visit_audio(visit_id, patient_id, consent_id, actor, visit_date, session_tag, state, "
                "version, next_seq, samples, has_gap, storage_key, created_at, updated_at, delete_after) "
                "VALUES(?, ?, ?, ?, '2026-12-28', ?, 'recording', 1, 1, 16000, 0, ?, 10000, 10000, 200000)",
                (vid, pid, cid, env.admin_id, "1" * 32, "a" * 32),
            ).lastrowid

        # Reserve succeeds durably at 0600, leaves active.json untouched.
        switch.change(
            handler,
            {
                "action": "reserve",
                "operation_id": op_id,
                "expected_version": 0,
                "plan_digest": plan_res["plan_digest"],
            },
            now=10020.0,
            criteria_path=criteria_path,
        )
        code, resv = handler.responses[-1]
        assert code == 202 and resv["status"] == "reserved" and resv["active_unchanged"] is True
        assert not (env.root / audio_approval.ACTIVE_POINTER_REL).exists()
        state_path = env.root / switch.SWITCH_STATE_REL
        assert (state_path.stat().st_mode & 0o777) == 0o600

        # While recording is active, commit_if_ready waits without switching.
        wait_res = switch.commit_if_ready(env.root, db, now=10030.0, criteria_path=criteria_path)
        assert wait_res["committed"] is False and wait_res["waiting"] is True
        assert not (env.root / audio_approval.ACTIVE_POINTER_REL).exists()

        # Once recording finishes (sealed, no queued/running), commit_if_ready checks outside DB tx and commits!
        with homecare_store.transaction(db):
            db.execute("UPDATE visit_audio SET state='sealed' WHERE audio_id=?", (aid,))

        tx_state_during_precheck: list[bool] = []

        def _check_synthetic(r_arg, t_arg):
            tx_state_during_precheck.append(bool(db.in_transaction))
            return True, None

        commit_res = switch.commit_if_ready(
            env.root,
            db,
            now=10040.0,
            criteria_path=criteria_path,
            synthetic_checker=_check_synthetic,
        )
        assert tx_state_during_precheck == [False]
        assert commit_res["committed"] is True and commit_res["settings_auto_enabled"] is False
        assert commit_res["active"]["config_digest"] == cand_a.config_digest

        # Recording / transcription / diarization settings must stay OFF (never auto-enabled!).
        assert homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, ops.RECORDING_ENABLED_KEY) is False
        assert homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, ops.TRANSCRIPTION_ENABLED_KEY) is False
        assert homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, ops.DIARIZATION_ENABLED_KEY) is False
        assert rec_a.report_digest == commit_res["active"]["report_digest"]
    finally:
        db.close()


def test_reservation_expiry_cancel_and_restore_rules(tmp_path, monkeypatch):
    criteria_path, level = _make_criteria(tmp_path)
    env = _setup_office(tmp_path, monkeypatch, switch_enabled=True)
    cand_a, rec_a, cand_b, rec_b, file_a = _install_two_candidates_and_approve(
        env.root, criteria_path, level, now_ts=10000.0,
    )
    # Activate cand_a as initial current config.
    audio_approval.activate_v2(env.root, rec_a.report_digest, criteria_path=criteria_path, now=10000.0)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)

    # 1. Reservation expires past TTL without changing active.json.
    switch.change(
        handler,
        {"action": "plan", "target_config_digest": cand_b.config_digest, "target_diarizer_mode": "fluidaudio_diarizer", "ttl_seconds": 60},
        now=10010.0,
        criteria_path=criteria_path,
    )
    p1 = handler.responses[-1][1]
    switch.change(
        handler,
        {"action": "reserve", "operation_id": p1["operation_id"], "expected_version": p1["expected_version"]},
        now=10011.0,
        criteria_path=criteria_path,
    )
    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        exp_res = switch.commit_if_ready(env.root, db, now=10100.0, criteria_path=criteria_path)
        assert exp_res["committed"] is False and exp_res["expired"] is True
        cur_ptr = switch.switch_state(env.root)["active"]
        assert cur_ptr["config_digest"] == cand_a.config_digest

        # 2. Plan -> reserve -> cancel leaves active.json untouched.
        switch.change(
            handler,
            {"action": "plan", "target_config_digest": cand_b.config_digest, "target_diarizer_mode": "fluidaudio_diarizer"},
            now=10110.0,
            criteria_path=criteria_path,
        )
        p2 = handler.responses[-1][1]
        switch.change(
            handler,
            {"action": "reserve", "operation_id": p2["operation_id"], "expected_version": p2["expected_version"]},
            now=10111.0,
            criteria_path=criteria_path,
        )
        switch.change(handler, {"action": "cancel", "operation_id": p2["operation_id"]}, now=10112.0)
        assert handler.responses[-1][0] == 200 and handler.responses[-1][1]["status"] == "cancelled"
        assert switch.switch_state(env.root)["active"]["config_digest"] == cand_a.config_digest

        # 3. Switch A -> B, then restore B -> A when A is still valid.
        switch.change(
            handler,
            {"action": "plan", "target_config_digest": cand_b.config_digest, "target_diarizer_mode": "fluidaudio_diarizer"},
            now=10120.0,
            criteria_path=criteria_path,
        )
        p3 = handler.responses[-1][1]
        switch.change(
            handler,
            {"action": "reserve", "operation_id": p3["operation_id"], "expected_version": p3["expected_version"]},
            now=10121.0,
            criteria_path=criteria_path,
        )
        # 合成ファイルは実行せず、実測検査と工程検査の両方が排他の中にあることを確認する。
        checks = []

        def check_probe(probed, *, measured):
            assert measured and Path(probed.executable).name == "engine"
            checks.append(("probe", set(switch.audio_locks.held_lock_levels())))
            return SimpleNamespace(promotable=True)

        def check_stages(*_args, **_kwargs):
            checks.append(("stages", set(switch.audio_locks.held_lock_levels())))

        monkeypatch.setattr(audio_probe, "run_probe", check_probe)
        monkeypatch.setattr(switch.audio_pipeline, "check_candidate_stages", check_stages)
        hashed = []
        hash_file = audio_registry._stream_sha256_nofollow

        def tracked_hash(path):
            hashed.append((path.parent.name, switch.audio_locks.held_lock_levels()))
            return hash_file(path)

        monkeypatch.setattr(audio_registry, "_stream_sha256_nofollow", tracked_hash)
        c3 = switch.commit_if_ready(env.root, db, now=10122.0, criteria_path=criteria_path)
        # モデルを読み込む検査は、ほかの重い処理と重ならない排他の中で行う。
        assert [step for step, _ in checks] == ["probe", "stages"]
        assert all("host" in held for _, held in checks)
        assert c3["committed"] is True and c3["active"]["config_digest"] == cand_b.config_digest
        assert {generation for generation, _ in hashed} == {"gen-b"}
        assert all("short_db_tx" not in locks for _, locks in hashed)

        hashed.clear()
        switch.change(handler, {"action": "restore"}, now=10130.0, criteria_path=criteria_path)
        code, r_ok = handler.responses[-1]
        assert code == 200 and r_ok["restored"] is True and r_ok["recovery_required"] is False
        assert r_ok["active"]["config_digest"] == cand_a.config_digest
        assert {generation for generation, _ in hashed} == {"gen-a"}
        assert all("short_db_tx" not in locks for _, locks in hashed)

        # 4. Switch A -> B again, then corrupt A's artifact -> restore MUST refuse and set recovery_required=True!
        switch.change(
            handler,
            {"action": "plan", "target_config_digest": cand_b.config_digest, "target_diarizer_mode": "fluidaudio_diarizer"},
            now=10140.0,
            criteria_path=criteria_path,
        )
        p4 = handler.responses[-1][1]
        switch.change(
            handler,
            {"action": "reserve", "operation_id": p4["operation_id"], "expected_version": p4["expected_version"]},
            now=10141.0,
            criteria_path=criteria_path,
        )
        c4 = switch.commit_if_ready(env.root, db, now=10142.0, criteria_path=criteria_path)
        assert c4["committed"] is True

        file_a.write_bytes(b"corrupted-old-entity")
        switch.change(handler, {"action": "restore"}, now=10150.0, criteria_path=criteria_path)
        code, r_fail = handler.responses[-1]
        assert code == 409 and r_fail["error"] == "previous_config_invalid"
        assert r_fail["restored"] is False and r_fail["recovery_required"] is True
        # active.json stays on cand_b (not overwritten with broken cand_a!), and switch_state marks recovery_required.
        st_after = switch.switch_state(env.root, now=10151.0)
        assert st_after["recovery_required"] is True
        assert st_after["active"]["config_digest"] == cand_b.config_digest
    finally:
        db.close()


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ({}, (True, None)),
        ({"measured": False, "overall_status": "unverified"}, (False, "audio_stage_failed")),
        ({"measured": False}, (False, "audio_stage_failed")),
        ({"overall_status": "failed"}, (False, "audio_stage_failed")),
        ({"cleanup_verified": False}, (False, "audio_stage_failed")),
        ({"stages": ()}, (False, "audio_stage_failed")),
    ],
)
@pytest.mark.parametrize("dedicated", [True, False])
def test_the_check_before_a_switch_passes_only_a_measured_complete_probe(tmp_path, monkeypatch, changed, expected, dedicated):
    root = tmp_path.resolve()
    generation = root / audio_registry.V2_GENERATIONS_REL / "gen-a"
    generation.mkdir(parents=True, mode=0o700)
    roles = ["aligner_engine", "asr_engine"]
    if dedicated:
        roles.append("probe_engine")
    artifacts = tuple(audio_registry.ArtifactSpec(**synthetic_engine(generation, role)) for role in roles)
    engine = generation / ("probe_engine" if dedicated else "asr_engine")
    candidate = SimpleNamespace(
        candidate_id="a-" + "1" * 20, config_digest="1" * 64, generation_id="gen-a", asr={"method": "qwen3_asr_mlx"},
        artifacts=artifacts)
    monkeypatch.setattr(switch, "_resolve_approved_target", lambda *_a, **_kw: (None, candidate))
    monkeypatch.setattr(audio_registry, "verify_runtime_entity", lambda *_a, **_kw: (True, None))
    monkeypatch.setattr(audio_isolation, "clear_unreleased_handles", lambda: SimpleNamespace(released=True))
    workdir = root / "work"
    workdir.mkdir(mode=0o700)

    def run_probe(probed, *, measured):
        # 検査に渡す構成は、本物の検査がそのまま受け取れる形にする。
        assert measured is True and probed.runtime in audio_probe.RUNTIME_REQUIREMENTS
        assert probed.executable == str(engine)
        assert str(engine) in audio_probe.build_sandbox_profile(probed.executable, probed.readonly_paths, workdir)
        return audio_probe.ProbeResult(**{
            "candidate_id": probed.candidate_id, "runtime": probed.runtime, "macos_version": "15.0", "arch": "arm64",
            "overall_status": "verified", "reason": "", "cleanup_verified": True, "measured": True,
            "stages": tuple(audio_probe.StageResult(stage=name, status="ok") for name in audio_probe.STAGES), **changed})

    monkeypatch.setattr(audio_probe, "run_probe", run_probe)
    target = {"config_digest": "1" * 64, "diarizer_mode": "none"}
    checked = []
    monkeypatch.setattr(
        switch.audio_pipeline, "check_candidate_stages",
        lambda _root, cand, pcm, **_kw: checked.append((cand, pcm)))
    assert switch._default_synthetic_check(root, target) == expected
    # 隔離の検査に合格した構成だけ、本番と同じ取り決めで全工程も確かめる。
    assert checked == ([(candidate, audio_probe.FIXED_PROBE_INPUT)] if expected[0] else [])

    for error, code in (
        (audio_isolation.AudioReleasePending(("synthetic",)), "audio_release_pending"),
        (audio_isolation.AudioIsolationError("audio_stage_eof"), "audio_stage_failed"),
    ):
        def refuse(*_args, _error=error, **_kwargs):
            raise _error

        monkeypatch.setattr(switch.audio_pipeline, "check_candidate_stages", refuse)
        assert switch._default_synthetic_check(root, target) == (False, code if expected[0] else "audio_stage_failed")


@pytest.mark.parametrize("status", ["reserved", "committing"])
def test_a_server_of_another_ledger_leaves_the_reservation_untouched(tmp_path, monkeypatch, status):
    criteria_path, level = _make_criteria(tmp_path)
    env = _setup_office(tmp_path, monkeypatch, switch_enabled=True)
    cand, *_rest = _install_two_candidates_and_approve(env.root, criteria_path, level, now_ts=10000.0)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)
    switch.change(handler, {
        "action": "plan", "target_config_digest": cand.config_digest, "target_diarizer_mode": "none",
        "expected_version": 0, "ttl_seconds": 600,
    }, now=10010.0, criteria_path=criteria_path)
    _code, planned = handler.responses[-1]
    switch.change(handler, {
        "action": "reserve", "operation_id": planned["operation_id"], "expected_version": 0,
        "plan_digest": planned["plan_digest"],
    }, now=10020.0, criteria_path=criteria_path)
    assert handler.responses[-1][0] == 202
    switch._save_switch_state(env.root, {**switch._load_switch_state_raw(env.root), "status": status})
    before = (env.root / switch.SWITCH_STATE_REL).read_bytes()

    other_path = tmp_path / "other-office" / "homecare.db"
    other_path.parent.mkdir(mode=0o700)
    other = sqlite3.connect(other_path)
    try:
        # 期限後でも、別の台帳のサーバーは予約を失効にもしない。
        for now in (10030.0, 99999.0):
            result = switch.commit_if_ready(
                env.root, other, now=now, criteria_path=criteria_path, synthetic_checker=lambda *_a: (True, None))
            assert result == {"committed": False, "status": status, "reason": "office_mismatch"}
    finally:
        other.close()
    assert (env.root / switch.SWITCH_STATE_REL).read_bytes() == before
    assert not (env.root / audio_approval.ACTIVE_POINTER_REL).exists()


@pytest.mark.parametrize("deadline", ["reservation", "approval"])
@pytest.mark.parametrize("stage", ["probe", "verification", "activation"])
def test_switch_deadlines_are_checked_again_before_writing_the_pointer(tmp_path, monkeypatch, deadline, stage):
    criteria_path, level = _make_criteria(tmp_path, max_age_days=1)
    env = _setup_office(tmp_path, monkeypatch)
    cand, *_rest = _install_two_candidates_and_approve(env.root, criteria_path, level, now_ts=10000.0)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)
    at = 10000.0 + 86400 - 10
    switch.change(handler, {
        "action": "plan", "target_config_digest": cand.config_digest, "target_diarizer_mode": "none",
        "expected_version": 0, "ttl_seconds": 1 if deadline == "reservation" else 600,
    }, now=at - 1, criteria_path=criteria_path)
    code, planned = handler.responses[-1]
    assert code == 200
    switch.change(handler, {
        "action": "reserve", "operation_id": planned["operation_id"], "expected_version": 0,
        "plan_digest": planned["plan_digest"],
    }, now=at, criteria_path=criteria_path)
    assert handler.responses[-1][0] == 202

    clock = SimpleNamespace(now=at)
    expiry = at + (1 if deadline == "reservation" else 10)
    monkeypatch.setattr(switch.time, "time", lambda: clock.now)
    verify = audio_approval._verify_registry_entity_if_present

    def probe(*_args):
        if stage == "probe":
            clock.now = expiry
        return True, None

    def verify_at_deadline(*args, **kwargs):
        recheck = verify(*args, **kwargs)
        if stage == "verification":
            clock.now = expiry

        def recheck_at_deadline():
            recheck()
            if stage == "activation":
                # 受領記録と実体の最終照合を通り、参照を書き込む直前に失効する。
                assert "short_db_tx" in switch.audio_locks.held_lock_levels()
                clock.now = expiry

        return recheck_at_deadline

    monkeypatch.setattr(audio_approval, "_verify_registry_entity_if_present", verify_at_deadline)
    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        result = switch.commit_if_ready(env.root, db, criteria_path=criteria_path, synthetic_checker=probe)
    finally:
        db.close()
    assert clock.now == expiry
    assert result["committed"] is False
    assert result["error_code"] == ("switch_reservation_expired" if deadline == "reservation" else "approval_expired")
    assert switch.switch_state(env.root)["status"] == ("expired" if deadline == "reservation" else "failed")
    assert not (env.root / audio_approval.ACTIVE_POINTER_REL).exists()


@pytest.mark.parametrize("change", [
    "overwrite", "replace", "registry", "registry_parent", "registry_grandparent", "receipt", "new_receipt",
])
def test_switch_rejects_changes_between_hashing_and_the_write_transaction(tmp_path, monkeypatch, change):
    criteria_path, level = _make_criteria(tmp_path)
    env = _setup_office(tmp_path, monkeypatch, switch_enabled=True)
    cand, receipt, _other, _other_receipt, weights = _install_two_candidates_and_approve(
        env.root, criteria_path, level, now_ts=10000.0)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)
    switch.change(handler, {
        "action": "plan", "target_config_digest": cand.config_digest, "target_diarizer_mode": "none",
    }, now=10001.0, criteria_path=criteria_path)
    code, planned = handler.responses[-1]
    assert code == 200
    switch.change(handler, {
        "action": "reserve", "operation_id": planned["operation_id"], "expected_version": planned["expected_version"],
    }, now=10002.0, criteria_path=criteria_path)
    assert handler.responses[-1][0] == 202
    short_tx = switch.audio_locks.short_db_tx

    @contextmanager
    def changed(db):
        # 同じサイズと更新日時でも、同じファイルを書き換えた場合と別のファイルを置いた場合を拒否する。
        if change in ("overwrite", "replace"):
            info = weights.stat()
            target = weights if change == "overwrite" else weights.with_name("replacement")
            target.write_bytes(b"x" * info.st_size)
            target.chmod(info.st_mode & 0o777)
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
            if change == "replace":
                target.replace(weights)
        elif change == "registry":
            (env.root / audio_registry.V2_REGISTRY_REL).unlink()
        elif change in ("registry_parent", "registry_grandparent"):
            path = (env.root / audio_registry.V2_REGISTRY_REL).parent
            if change == "registry_grandparent":
                path = path.parent
            moved = path.rename(path.with_name("moved"))
            path.symlink_to(moved, target_is_directory=True)
        else:
            path = env.root / audio_approval.RECEIPTS_DIR_REL / f"{receipt.report_digest}.json"
            if change == "receipt":
                path.unlink()
            else:
                # 同じ報告への有効な受領記録でも、検査時の承認と違えば使わない。
                revised = json.loads(path.read_text(encoding="utf-8"))
                revised["at"] += 1
                path.write_text(json.dumps(revised), encoding="utf-8")
        with short_tx(db):
            yield db

    monkeypatch.setattr(switch.audio_locks, "short_db_tx", changed)
    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        result = switch.commit_if_ready(env.root, db, now=10003.0, criteria_path=criteria_path,
                                        synthetic_checker=lambda *_args: (True, None))
    finally:
        db.close()
    assert result["committed"] is False and result["status"] == "failed"
    assert result["error_code"] == "switch_commit_failed"
    assert not (env.root / audio_approval.ACTIVE_POINTER_REL).exists()


def test_candidates_need_verified_admin_and_report_approval_without_benchmark(tmp_path, monkeypatch):
    criteria_path, level = _make_criteria(tmp_path)
    env = _setup_office(tmp_path / "list", monkeypatch, switch_enabled=True, benchmark_enabled=False)
    cand_a, _, cand_b, _, _ = _install_two_candidates_and_approve(env.root, criteria_path, level)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)
    switch.change(handler, {"action": "candidates"}, now=10100.0, criteria_path=criteria_path)
    code, body = handler.responses[-1]
    assert code == 200
    assert [(row["config_digest"], row["approval_state"]) for row in body["candidates"]] == [
        (cand_a.config_digest, "approved"), (cand_b.config_digest, "approved"),
    ]

    # CSRF が無い・一般職員は返さない。
    forged = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie, csrf_ok=False)
    switch.change(forged, {"action": "candidates"}, now=10100.0)
    assert forged.responses[-1] == (403, {"error": "csrf_invalid"})
    general = _make_handler(env.server, user={"staff_id": env.admin_id, "admin": False}, cookie=env.admin_cookie)
    switch.change(general, {"action": "candidates"}, now=10100.0)
    assert general.responses[-1] == (403, {"error": "admin_required"})

    # 承認期限を過ぎた構成と、受領記録の無い構成を区別する。
    switch.change(handler, {"action": "candidates"}, now=10000.0 + 366 * 86400, criteria_path=criteria_path)
    assert {row["approval_state"] for row in handler.responses[-1][1]["candidates"]} == {"expired"}
    for receipt in (env.root / audio_approval.RECEIPTS_DIR_REL).glob("*.json"):
        receipt.unlink()
    switch.change(handler, {"action": "candidates"}, now=10100.0, criteria_path=criteria_path)
    assert {row["approval_state"] for row in handler.responses[-1][1]["candidates"]} == {"unapproved"}

    # 復元保留中も一覧は読めるが、計画は作れない。
    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        assert audio.hold_mark(db) is True
    finally:
        db.close()
    switch.change(handler, {"action": "candidates"}, now=10100.0, criteria_path=criteria_path)
    assert handler.responses[-1][0] == 200
    switch.change(handler, {"action": "plan", "target_config_digest": cand_a.config_digest,
                            "target_diarizer_mode": "none"}, now=10100.0, criteria_path=criteria_path)
    assert handler.responses[-1] == (409, {"error": "audio_restored_hold"})

    # サインインの無いローカル起動でも、本文の操作者を管理者と照合できなければ返さない。
    env.server.tailnet_host = None
    anonymous = _make_handler(env.server, user=None, cookie=None)
    switch.change(anonymous, {"action": "candidates"}, now=10100.0)
    assert anonymous.responses[-1] == (403, {"error": "admin_required"})


def test_candidates_are_refused_while_switching_is_disabled(tmp_path, monkeypatch):
    env = _setup_office(tmp_path / "disabled", monkeypatch, switch_enabled=False, benchmark_enabled=True)
    handler = _make_handler(env.server, user=env.admin_user, cookie=env.admin_cookie)
    switch.change(handler, {"action": "candidates"}, now=10100.0)
    assert handler.responses[-1] == (403, {"error": "switch_disabled"})
