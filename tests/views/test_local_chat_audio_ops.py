"""Tests for VA16 (#1675): visit-audio ops authorization and aggregate status endpoint.

All fixtures are strictly synthetic (temporary DB and files, never live data).
"""
from __future__ import annotations

from email.message import Message
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import homecare_audio as audio
import homecare_audio_approval as audio_approval
import homecare_audio_locks as audio_locks
import homecare_audio_registry as audio_registry
import homecare_catalog
import homecare_sessions
import homecare_settings
import homecare_store
import local_chat_audio_ops as ops
import local_chat_homecare as hc
import mcs_util
from visit_audio_testkit import synthetic_engine


def _make_office(tmp_path: Path, monkeypatch, *, tailnet_host: str | None = "synthetic.example.ts.net",
                 clear_cache: bool = True):
    root = tmp_path / "office"
    data = root / "data"
    snaps = data / "snapshots"
    snaps.mkdir(parents=True, mode=0o700)
    snapshot = snaps / "ledger-snapshot.db"
    snapshot.write_bytes(b"")
    homecare = homecare_store.default_path(root)
    registry = homecare_catalog.registry(("pharmacy",))
    db = homecare_store.connect(homecare, registry.modules)
    admin_token = homecare_sessions.issue_enrollment(db, first_admin=True)
    admin_cookie, admin_staff = homecare_sessions.redeem(
        db, admin_token, "admin@example.invalid", registry=registry, name="合成 管理者",
    )
    with homecare_store.transaction(db):
        cur = db.execute(
            "INSERT INTO staff(name, admin, active, tailscale_login, created_at, updated_at) "
            "VALUES('合成 一般', 0, 1, 'staff@example.invalid', 1000, 1000)"
        )
        general_staff_id = int(cur.lastrowid)
        general_cookie = homecare_sessions.create_session(db, general_staff_id, "staff@example.invalid", now=1000)
    db.close()

    monkeypatch.setattr(mcs_util, "HOME", str(root))
    monkeypatch.setattr(audio_registry._platform, "machine", lambda: "arm64")
    monkeypatch.setattr(audio_registry._platform, "mac_ver", lambda: ("15.0", ("", "", ""), ""))
    if clear_cache:
        ops.clear_status_cache()

    server = SimpleNamespace(
        homecare=homecare,
        homecare_registry=registry,
        snapshot=snapshot,
        access_log_dir=data,
        tailnet_host=tailnet_host,
        allowed=None,
        read_only=False,
        demo=False,
        csrf="synthetic-csrf-key",
    )
    return SimpleNamespace(
        root=root,
        data=data,
        homecare=homecare,
        registry=registry,
        server=server,
        admin_id=int(admin_staff["staff_id"]),
        admin_cookie=admin_cookie,
        general_id=general_staff_id,
        general_cookie=general_cookie,
    )


def _make_handler(
    server,
    *,
    user=None,
    cookie: str | None = None,
    cookie_name: str = hc.SESSION_COOKIE,
    csrf_ok: bool = True,
    csrf_header: str | None = None,
    audit_ok: bool = True,
    login: str = "admin@example.invalid",
):
    headers = Message()
    if cookie is not None:
        headers["Cookie"] = f"{cookie_name}={cookie}"
    if csrf_header is not None:
        headers["X-MCS-CSRF"] = csrf_header
    responses: list[tuple[int, dict]] = []
    audits: list[tuple[str, str, dict]] = []

    def _json(code, payload, **_kw):
        responses.append((code, payload))

    def _error(code, err_code):
        responses.append((code, {"error": err_code}))

    def _audit(op, kind, **fields):
        audits.append((op, kind, fields))
        return audit_ok

    handler = SimpleNamespace(
        server=server,
        user=user,
        login=login,
        headers=headers,
        _cookie_header=lambda: headers.get("Cookie"),
        _csrf_ok=lambda content_type="application/json": csrf_ok,
        _csrf_matches=lambda: csrf_ok,
        _json=_json,
        _error=_error,
        _audit=_audit,
        responses=responses,
        audits=audits,
    )
    return handler


def _set_setting(env, key: str, value) -> None:
    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        with homecare_store.transaction(db):
            homecare_settings.update_tx(
                db,
                env.registry,
                env.admin_id,
                [{"key": key, "value": value, "expected_version": 0}],
                reason="合成テスト設定",
                admin=True,
                resident=True,
            )
    finally:
        db.close()


def _install_v2_candidate(root: Path, *, active: bool = True):
    gen_dir = root / audio_registry.V2_GENERATIONS_REL / "gen-test-1"
    gen_dir.mkdir(parents=True, mode=0o700)
    weights = gen_dir / "asr.bin"
    weights.write_bytes(b"synthetic-asr-weights")
    os.chmod(weights, 0o600)
    w_sha = hashlib.sha256(b"synthetic-asr-weights").hexdigest()
    entry = {
        "entry_id": "synth-none-1",
        "display_name": "合成候補A",
        "generation_id": "gen-test-1",
        "asr": {"method": "mlx_whisper", "runtime_version": "1.0", "quantization": "fp16"},
        "aligner": {"method": "none"},
        "diarizer": {"method": "none"},
        "merge_rule": {"rule": "asr_only", "version": "1.0"},
        "device_policy": "auto_local",
        "artifacts": [synthetic_engine(gen_dir),
                      {"role": "asr_weights", "relpath": "asr.bin", "size": 21, "sha256": w_sha}],
    }
    reg_path = root / audio_registry.V2_REGISTRY_REL
    ops.write_private_json_atomic(reg_path, {"version": 2, "candidates": [entry]})
    insp = audio_registry.inspect(root, verify_hashes=True)
    cand = insp.candidates[0]
    assert cand.status == audio_registry.STATUS_AVAILABLE
    if active:
        pointer = {
            "contract": audio_approval.CODE_V2,
            "config_digest": cand.config_digest,
            "diarizer_mode": "none",
            "report_digest": "a" * 64,
            "receipt_digest": "b" * 64,
            "activated_at": 1000,
        }
        ops.write_private_json_atomic(root / audio_approval.ACTIVE_POINTER_REL, pointer)
    return cand


def test_authorize_enforces_roles_sessions_scope_demo_office_and_csrf(tmp_path, monkeypatch):
    env = _make_office(tmp_path, monkeypatch)
    admin_user = {"staff_id": env.admin_id, "name": "合成 管理者", "admin": True}
    general_user = {"staff_id": env.general_id, "name": "合成 一般", "admin": False}

    # Resident admin GET succeeds.
    h_ok = _make_handler(env.server, user=admin_user, cookie=env.admin_cookie)
    res = ops.authorize(h_ok, "status", now=1010.0)
    assert res.ok is True and res.is_admin is True and res.actor_staff_id == env.admin_id

    # Resident general staff rejected.
    h_gen = _make_handler(env.server, user=general_user, cookie=env.general_cookie)
    res = ops.authorize(h_gen, "status", now=1010.0)
    assert res.ok is False and res.status == 403 and res.error_code == "admin_required"

    # Logged out (user=None) rejected.
    h_out = _make_handler(env.server, user=None)
    res = ops.authorize(h_out, "status", now=1010.0)
    assert res.ok is False and res.status == 403 and res.error_code == "session_required"

    # Update-only developer cookie without staff session rejected.
    h_dev = _make_handler(env.server, user=None, cookie="dev-tok", cookie_name=ops.DEVELOPER_COOKIE)
    res = ops.authorize(h_dev, "status", now=1010.0)
    assert res.ok is False and res.status == 403 and res.error_code == "update_only_forbidden"

    # Expired / revoked session cookie rejected even if in-memory user dict exists.
    h_stale = _make_handler(env.server, user=admin_user, cookie="unknown-stale-token")
    res = ops.authorize(h_stale, "status", now=1010.0)
    assert res.ok is False and res.status == 403 and res.error_code == "session_invalid"

    # Stale CSRF header on GET rejected.
    h_bad_get_csrf = _make_handler(env.server, user=admin_user, cookie=env.admin_cookie, csrf_ok=False, csrf_header="old")
    res = ops.authorize(h_bad_get_csrf, "status", now=1010.0)
    assert res.ok is False and res.status == 403 and res.error_code == "screen_changed"

    # Read-only, patient-scoped, demo, and other-office servers rejected.
    env.server.read_only = True
    assert ops.authorize(h_ok, "status", now=1010.0).error_code == "read_only"
    env.server.read_only = False

    env.server.allowed = frozenset({1})
    assert ops.authorize(h_ok, "status", now=1010.0).error_code == "scope_restricted"
    env.server.allowed = None

    env.server.demo = True
    assert ops.authorize(h_ok, "status", now=1010.0).error_code == "demo_forbidden"
    env.server.demo = False

    other_db = tmp_path / "other_office.db"
    other_db.write_bytes(b"")
    orig_hc = env.server.homecare
    env.server.homecare = other_db
    assert ops.authorize(h_ok, "status", now=1010.0).error_code == "office_mismatch"
    env.server.homecare = orig_hc

    # POST requires CSRF and per-action flags (default OFF).
    h_nocsrf = _make_handler(env.server, user=admin_user, cookie=env.admin_cookie, csrf_ok=False)
    assert ops.authorize(h_nocsrf, "runs_plan", now=1010.0).error_code == "csrf_invalid"
    assert ops.authorize(h_ok, "runs_plan", now=1010.0).error_code == "benchmark_disabled"
    assert ops.authorize(h_ok, "switch_plan", now=1010.0).error_code == "switch_disabled"
    # Cancel does not require benchmark_enabled / switch_enabled.
    assert ops.authorize(h_ok, "runs_cancel", now=1010.0).ok is True
    assert ops.authorize(h_ok, "switch_cancel", now=1010.0).ok is True


def test_authorize_local_post_requires_verified_admin_and_respects_restored_hold(tmp_path, monkeypatch):
    env = _make_office(tmp_path, monkeypatch, tailnet_host=None)
    _set_setting(env, ops.BENCHMARK_ENABLED_KEY, True)
    _set_setting(env, ops.SWITCH_ENABLED_KEY, True)

    # Local GET works without session user.
    h_local = _make_handler(env.server, user=None, csrf_ok=True)
    assert ops.authorize(h_local, "status").ok is True

    # Local POST refuses unresolved actor and general staff actor.
    assert ops.authorize(h_local, "runs_inspect", body={"action": "inspect"}).error_code == "admin_required"
    assert ops.authorize(
        h_local, "runs_inspect", body={"action": "inspect", "actor": env.general_id}
    ).error_code == "admin_required"

    # Local POST accepts verified DB admin via body actor or session user.
    res = ops.authorize(h_local, "runs_inspect", body={"action": "inspect", "actor": env.admin_id})
    assert res.ok is True and res.is_admin is True and res.actor_staff_id == env.admin_id

    # Update-only identity on local POST is rejected.
    h_upd = _make_handler(env.server, user={"staff_id": env.admin_id, "admin": True, "update_only": True})
    assert ops.authorize(h_upd, "runs_inspect", body={"action": "inspect"}).error_code == "update_only_forbidden"

    # Restored hold blocks benchmark start/plan and switch plan/reserve/restore, but not cancel.
    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        assert audio.hold_mark(db) is True
    finally:
        db.close()

    assert ops.authorize(
        h_local, "runs_start", body={"action": "start", "actor": env.admin_id}
    ).error_code == "audio_restored_hold"
    assert ops.authorize(
        h_local, "switch_reserve", body={"action": "reserve", "actor": env.admin_id}
    ).error_code == "audio_restored_hold"
    assert ops.authorize(
        h_local, "switch_restore", body={"action": "restore", "actor": env.admin_id}
    ).error_code == "audio_restored_hold"
    assert ops.authorize(
        h_local, "runs_cancel", body={"action": "cancel", "actor": env.admin_id}
    ).ok is True


def test_status_distinguishes_uninstalled_zero_unmeasured_stale_and_no_hash_scan(tmp_path, monkeypatch):
    env = _make_office(tmp_path, monkeypatch)
    admin_user = {"staff_id": env.admin_id, "name": "合成 管理者", "admin": True}
    handler = _make_handler(env.server, user=admin_user, cookie=env.admin_cookie)

    # Guard: GET must never invoke full hash verification.
    orig_inspect = audio_registry.inspect

    def _guarded_inspect(*args, **kwargs):
        assert kwargs.get("verify_hashes", True) is False
        return orig_inspect(*args, **kwargs)

    monkeypatch.setattr(audio_registry, "inspect", _guarded_inspect)

    # 1. Uninstalled + unmeasured resources (None must stay None, never 0).
    ops.status(
        handler,
        "",
        now=5000.0,
        resource_observer=lambda: audio_locks.ResourceSnapshot(None, None, None, 100.0),
    )
    code, body = handler.responses[-1]
    assert code == 200
    assert body["health"]["installation_state"] == "uninstalled"
    assert body["health"]["observation_state"] == "uninstalled"
    assert body["selected_config"]["state"] == "uninstalled"
    assert body["loaded_entity"]["state"] == "uninstalled"
    assert body["health"]["resources"]["state"] == "unmeasured"
    assert body["health"]["resources"]["pressure"] is None
    assert body["health"]["resources"]["headroom_bytes"] is None
    assert body["health"]["resources"]["swap_bytes"] is None
    assert body["queue"]["waiting_count"] == 0
    assert body["queue"]["oldest_waiting_age_seconds"] is None
    assert body["timestamps"]["last_response_at"] is None
    assert body["timestamps"]["last_success_at"] is None

    # 2. Installed + stale resource observation.
    monkeypatch.setattr(audio_registry, "inspect", orig_inspect)
    cand = _install_v2_candidate(env.root, active=True)
    monkeypatch.setattr(audio_registry, "inspect", _guarded_inspect)
    ops.clear_status_cache()
    ops.status(
        handler,
        "",
        now=5000.0,
        resource_observer=lambda: {
            "pressure": 1,
            "headroom_bytes": 4 * 1024**3,
            "swap_bytes": 0,
            "age_seconds": ops.RESOURCE_STALE_SECONDS + 10.0,
        },
    )
    code, body = handler.responses[-1]
    assert code == 200
    assert body["health"]["installation_state"] == "installed"
    assert body["health"]["observation_state"] == "stale"
    assert body["health"]["resources"]["state"] == "stale"
    assert body["selected_config"]["candidate_id"] == cand.candidate_id
    assert body["selected_config"]["config_digest"] == cand.config_digest
    # Ensure no absolute paths leak in the response.
    serialized = json.dumps(body, ensure_ascii=False)
    assert str(env.root) not in serialized
    assert str(tmp_path) not in serialized


def test_status_aggregates_separate_recordings_vs_attempts_and_isolate_cache(tmp_path, monkeypatch):
    env = _make_office(tmp_path, monkeypatch)
    _install_v2_candidate(env.root, active=True)
    now_ts = 1_700_000_000.0

    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        with homecare_store.transaction(db):
            pid = db.execute(
                "INSERT INTO patients(name, created_at, updated_at) VALUES('秘密 患者名', ?, ?)",
                (now_ts - 1000, now_ts - 1000),
            ).lastrowid
            cid = db.execute(
                "INSERT INTO audio_consents(patient_id, version, explained_on, recipient, recording, actor, created_at) "
                "VALUES(?, 1, '2026-12-01', 'self', 'agreed', ?, ?)",
                (pid, env.admin_id, now_ts - 1000),
            ).lastrowid
            vid = db.execute(
                "INSERT INTO visits(patient_id, visit_date, status, kind, created_at, updated_at) "
                "VALUES(?, '2026-12-28', 'planned', 'pharmacy.home', ?, ?)",
                (pid, now_ts - 1000, now_ts - 1000),
            ).lastrowid

            # Recording 1 (within 24h): retried 3 times, 2 failures, 4 deferrals, diarization failed, succeeded with gap.
            a1 = db.execute(
                "INSERT INTO visit_audio(visit_id, patient_id, consent_id, actor, visit_date, session_tag, state, "
                "version, next_seq, samples, has_gap, storage_key, created_at, updated_at, delete_after) "
                "VALUES(?, ?, ?, ?, '2026-12-28', ?, 'interrupted', 1, 5, 80000, 1, ?, ?, ?, ?)",
                (vid, pid, cid, env.admin_id, "1" * 32, "a" * 32, now_ts - 600, now_ts - 300, now_ts + 86400),
            ).lastrowid
            db.execute(
                "INSERT INTO visit_transcripts(audio_id, version, audio_version, model_digest, state, segment_count, "
                "created_at, updated_at) VALUES(?, 1, 1, ?, 'ready', 2, ?, ?)",
                (a1, "c" * 64, now_ts - 500, now_ts - 200),
            )
            db.execute(
                "INSERT INTO visit_transcript_segments(audio_id, n, start_sample, end_sample, text) "
                "VALUES(?, 0, 0, 16000, '秘密の会話本文')",
                (a1,),
            )
            db.execute(
                "INSERT INTO visit_transcript_jobs(audio_id, audio_version, recording_consent_id, config_digest, "
                "diarizer_mode, attempt, failure_count, defer_count, stage, diarization_state, has_gap, updated_at) "
                "VALUES(?, 1, ?, ?, 'none', 3, 2, 4, 'done', 'failed', 1, ?)",
                (a1, cid, "c" * 64, now_ts - 200),
            )
            # 話者分離の版が複数あっても、録音と試行は1件ずつ数える。
            for diar_version in (1, 2):
                db.execute(
                    "INSERT INTO visit_transcript_diarizations(audio_id, transcript_version, diarization_version, "
                    "config_digest, state, created_at, updated_at) VALUES(?, 1, ?, ?, 'failed', ?, ?)",
                    (a1, diar_version, "c" * 64, now_ts - 200, now_ts - 200),
                )

            # Recording 2 (3 days ago -> 7d only, not 24h): silent.
            a2 = db.execute(
                "INSERT INTO visit_audio(visit_id, patient_id, consent_id, actor, visit_date, session_tag, state, "
                "version, next_seq, samples, has_gap, storage_key, created_at, updated_at, delete_after) "
                "VALUES(?, ?, ?, ?, '2026-12-25', ?, 'sealed', 1, 2, 32000, 0, ?, ?, ?, ?)",
                (vid, pid, cid, env.admin_id, "2" * 32, "b" * 32, now_ts - 3 * 86400, now_ts - 3 * 86400, now_ts + 86400),
            ).lastrowid
            db.execute(
                "INSERT INTO visit_transcripts(audio_id, version, audio_version, model_digest, state, segment_count, "
                "created_at, updated_at) VALUES(?, 1, 1, ?, 'silent', 0, ?, ?)",
                (a2, "c" * 64, now_ts - 3 * 86400, now_ts - 3 * 86400),
            )
    finally:
        db.close()

    admin_user = {"staff_id": env.admin_id, "name": "合成 管理者", "admin": True}
    handler = _make_handler(env.server, user=admin_user, cookie=env.admin_cookie)
    ops.status(
        handler,
        "",
        now=now_ts,
        resource_observer=lambda: audio_locks.ResourceSnapshot(1, 4 * 1024**3, 0, 100.0),
    )
    code, body = handler.responses[-1]
    assert code == 200

    agg24 = body["aggregates"]["24h"]
    assert agg24["recordings"]["total"] == 1
    assert agg24["recordings"]["succeeded"] == 1
    assert agg24["recordings"]["with_gap"] == 1
    assert agg24["recordings"]["diarization_failed"] == 1
    assert agg24["recordings"]["silent"] == 0
    # Attempts axis is strictly separated from recording count (no double counting!).
    assert agg24["attempts"]["total_attempts"] == 3
    assert agg24["attempts"]["retries"] == 2
    assert agg24["attempts"]["failures"] == 2
    assert agg24["attempts"]["deferrals"] == 4

    agg7d = body["aggregates"]["7d"]
    assert agg7d["recordings"]["total"] == 2
    assert agg7d["recordings"]["silent"] == 1
    assert agg7d["attempts"]["total_attempts"] == 4

    # Sensitive text / names / paths must never appear in response.
    raw_text = json.dumps(body, ensure_ascii=False)
    for forbidden in ("秘密 患者名", "秘密の会話本文", "合成 管理者", str(env.root)):
        assert forbidden not in raw_text

    # Audit fail-closed in resident mode.
    handler_fail = _make_handler(env.server, user=admin_user, cookie=env.admin_cookie, audit_ok=False)
    ops.status(handler_fail, "", now=now_ts)
    assert handler_fail.responses[-1] == (503, {"error": "access_log_unavailable"})

    # Second office cache must be isolated from first office.
    env2 = _make_office(tmp_path / "second", monkeypatch, clear_cache=False)
    _install_v2_candidate(env2.root, active=True)
    h2 = _make_handler(env2.server, user={"staff_id": env2.admin_id, "name": "合成 管理者", "admin": True}, cookie=env2.admin_cookie)
    ops.status(
        h2,
        "",
        now=now_ts,
        resource_observer=lambda: audio_locks.ResourceSnapshot(1, 4 * 1024**3, 0, 100.0),
    )
    code2, body2 = h2.responses[-1]
    assert code2 == 200
    assert body2["aggregates"]["24h"]["recordings"]["total"] == 0
    assert body2["aggregates"]["7d"]["recordings"]["total"] == 0


@pytest.mark.parametrize("rows", [
    ((1, 1, "failed"),),
    ((2, 1, "ready"), (1, 2, "failed")),
    ((2, 1, "failed"), (2, 2, "ready")),
])
def test_status_ignores_diarization_of_an_older_transcript(tmp_path, monkeypatch, rows):
    env = _make_office(tmp_path, monkeypatch)
    now_ts = 1_700_000_000.0
    db = homecare_store.connect(env.homecare, env.registry.modules)
    try:
        with homecare_store.transaction(db):
            pid = db.execute(
                "INSERT INTO patients(name, created_at, updated_at) VALUES('合成 患者', ?, ?)", (now_ts, now_ts),
            ).lastrowid
            cid = db.execute(
                "INSERT INTO audio_consents(patient_id, version, explained_on, recipient, recording, actor, created_at) "
                "VALUES(?, 1, '2026-12-01', 'self', 'agreed', ?, ?)",
                (pid, env.admin_id, now_ts),
            ).lastrowid
            vid = db.execute(
                "INSERT INTO visits(patient_id, visit_date, status, kind, created_at, updated_at) "
                "VALUES(?, '2026-12-28', 'planned', 'pharmacy.home', ?, ?)",
                (pid, now_ts, now_ts),
            ).lastrowid
            audio_id = db.execute(
                "INSERT INTO visit_audio(visit_id, patient_id, consent_id, actor, visit_date, session_tag, state, "
                "version, next_seq, samples, has_gap, storage_key, created_at, updated_at, delete_after) "
                "VALUES(?, ?, ?, ?, '2026-12-28', ?, 'sealed', 1, 2, 32000, 0, ?, ?, ?, ?)",
                (vid, pid, cid, env.admin_id, "1" * 32, "a" * 32, now_ts - 300, now_ts - 300, now_ts + 86400),
            ).lastrowid
            db.execute(
                "INSERT INTO visit_transcripts(audio_id, version, audio_version, model_digest, state, segment_count, "
                "created_at, updated_at) VALUES(?, 2, 1, ?, 'ready', 1, ?, ?)",
                (audio_id, "c" * 64, now_ts - 200, now_ts - 200),
            )
            for transcript_version, diarization_version, state in rows:
                db.execute(
                    "INSERT INTO visit_transcript_diarizations(audio_id, transcript_version, diarization_version, "
                    "config_digest, state, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                    (audio_id, transcript_version, diarization_version, "c" * 64, state, now_ts - 100, now_ts - 100),
                )
    finally:
        db.close()

    handler = _make_handler(env.server, user={"staff_id": env.admin_id, "name": "合成 管理者", "admin": True},
                            cookie=env.admin_cookie)
    ops.status(handler, "", now=now_ts,
               resource_observer=lambda: audio_locks.ResourceSnapshot(1, 4 * 1024**3, 0, 100.0))
    code, body = handler.responses[-1]
    assert code == 200
    assert body["aggregates"]["24h"]["recordings"]["total"] == 1
    assert body["aggregates"]["24h"]["recordings"]["diarization_failed"] == 0
