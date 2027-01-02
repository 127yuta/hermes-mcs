"""訪問録音 v2 承認済み構成の切替計画・予約・確定・取消・復帰を原子的に制御する。"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing, contextmanager, suppress
import fcntl
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from typing import Any

import homecare_audio as audio
import homecare_audio_approval as audio_approval
import homecare_audio_isolation as audio_isolation
import homecare_audio_locks as audio_locks
import homecare_audio_pipeline as audio_pipeline
import homecare_audio_probe as audio_probe
import homecare_audio_registry as audio_registry
import homecare_settings as settings
import homecare_store as store
import local_chat_audio_ops as ops
import mcs_util
import safe_io

SWITCH_STATE_REL = audio_approval.AUDIO_V2_DIR_REL / "switch_state.json"
SWITCH_LOCK_REL = audio_approval.AUDIO_V2_DIR_REL / "switch.lock"
RUNS_DIR_REL = Path("data/homecare_audio_runs")

MAX_SWITCH_STATE_BYTES = 64 * 1024
DEFAULT_RESERVATION_TTL_S = 1800
MIN_RESERVATION_TTL_S = 1
MAX_RESERVATION_TTL_S = 7200

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_OP_ID_RE = re.compile(r"^sw-[0-9a-f]{20}$")
_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

_ALLOWED_ACTION_KEYS: dict[str, frozenset[str]] = {
    "candidates": frozenset({"action", "actor", "actor_staff_id"}),
    "plan": frozenset({
        "action", "target_config_digest", "target_diarizer_mode",
        "target_report_digest", "expected_version", "ttl_seconds",
        "actor", "actor_staff_id",
    }),
    "reserve": frozenset({
        "action", "operation_id", "expected_version", "plan_digest", "ttl_seconds",
        "actor", "actor_staff_id",
    }),
    "cancel": frozenset({"action", "operation_id", "actor", "actor_staff_id"}),
    "restore": frozenset({"action", "operation_id", "expected_version", "actor", "actor_staff_id"}),
}


class AudioSwitchError(RuntimeError):
    """固定エラーコード付きの音声構成切替エラー（パス・本文・秘密値非含有）。"""

    def __init__(self, code: str, *, status: int = 409, extra: dict[str, Any] | None = None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.extra = dict(extra) if extra else {}


@contextmanager
def _switch_file_lock(root: Path):
    """data/homecare_inference/audio_v2/switch.lock の排他ロックを取得する。"""
    lock_path = root / SWITCH_LOCK_REL
    if lock_path.is_symlink() or lock_path.parent.is_symlink():
        raise AudioSwitchError("symlink_rejected", status=503)
    safe_io.make_private_dirs(lock_path.parent)
    fd = safe_io.open_lock_file(str(lock_path))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        with suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        with suppress(OSError):
            os.close(fd)


def _default_state() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "idle",
        "version": 0,
        "office_fingerprint": None,
        "operation_id": None,
        "plan_digest": None,
        "planned": None,
        "previous": None,
        "target": None,
        "active": None,
        "reserved_at": None,
        "expires_at": None,
        "committed_at": None,
        "cancelled_at": None,
        "restored_at": None,
        "expired_at": None,
        "recovery_required": False,
        "last_error": None,
        "updated_at": None,
    }


def _load_switch_state_raw(root: Path) -> dict[str, Any]:
    path = root / SWITCH_STATE_REL
    if not path.exists() and not path.is_symlink():
        return _default_state()
    try:
        data = ops.read_private_json(path, MAX_SWITCH_STATE_BYTES)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError) as exc:
        raise AudioSwitchError("switch_state_unreadable", status=503) from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise AudioSwitchError("switch_state_unreadable", status=503)
    merged = _default_state()
    merged.update(data)
    return merged


def _save_switch_state(root: Path, state: dict[str, Any]) -> None:
    path = root / SWITCH_STATE_REL
    ops.write_private_json_atomic(path, state, MAX_SWITCH_STATE_BYTES)


def _public_pointer(ref: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(ref, dict):
        return None
    cd = ref.get("config_digest")
    dm = ref.get("diarizer_mode")
    rd = ref.get("report_digest")
    if type(cd) is not str or not _SHA256_RE.fullmatch(cd):
        return None
    if type(dm) is not str or dm not in audio_registry.SUPPORTED_DIARIZER_METHODS:
        return None
    return {
        "candidate_id": audio_registry.opaque_candidate_id(cd),
        "config_digest": cd,
        "diarizer_mode": dm,
        "report_digest": rd if (type(rd) is str and _SHA256_RE.fullmatch(rd)) else None,
        "activated_at": ref.get("activated_at") if type(ref.get("activated_at")) in (int, float) else None,
    }


def has_pending_switch(root: Path | str) -> bool:
    """確定待ち（reserved / committing）または復旧照合が必要な切替状態がディスクにあるか軽く確認する。"""
    root_path = Path(root)
    path = root_path / SWITCH_STATE_REL
    if not path.exists() and not path.is_symlink():
        return False
    try:
        raw = _load_switch_state_raw(root_path)
    except AudioSwitchError:
        return True
    return raw.get("status") in ("reserved", "committing")


def switch_state(root: Path | str, *, now: float | None = None) -> dict[str, Any]:
    """音声構成切替の現在状態を安全に照会する（LLM の restore.json とは完全に独立）。"""
    root_path = Path(root)
    now_ts = time.time() if now is None else float(now)
    try:
        raw = _load_switch_state_raw(root_path)
    except AudioSwitchError:
        return {
            "status": "corrupt",
            "version": 0,
            "operation_id": None,
            "first_activation": False,
            "active": None,
            "previous": None,
            "target": None,
            "reserved_at": None,
            "expires_at": None,
            "recovery_required": True,
            "last_error": "switch_state_unreadable",
        }
    pointer, ptr_state = ops._read_active_pointer_lightweight(root_path)
    effective_status = raw["status"]
    if effective_status == "reserved" and isinstance(raw.get("expires_at"), (int, float)) and now_ts >= raw["expires_at"]:
        effective_status = "expired"
    return {
        "status": effective_status,
        "version": int(raw["version"]) if type(raw.get("version")) is int else 0,
        "operation_id": raw.get("operation_id") if isinstance(raw.get("operation_id"), str) else None,
        "first_activation": pointer is None and ptr_state == "missing",
        "active": _public_pointer(pointer),
        "previous": _public_pointer(raw.get("previous")),
        "target": _public_pointer(raw.get("target")),
        "reserved_at": raw.get("reserved_at"),
        "expires_at": raw.get("expires_at"),
        "committed_at": raw.get("committed_at"),
        "restored_at": raw.get("restored_at"),
        "recovery_required": bool(raw.get("recovery_required", False) or ptr_state == "invalid"),
        "last_error": raw.get("last_error") if isinstance(raw.get("last_error"), str) else None,
    }


def _active_work_counts(db) -> dict[str, int]:
    """現行構成で消化すべき録音中・待機中・実行中の件数を返す。"""
    recording = 0
    queued = 0
    running = 0
    if ops._has_table(db, "visit_audio"):
        recording = int(db.execute(
            "SELECT COUNT(*) FROM visit_audio WHERE state='recording'"
        ).fetchone()[0])
    if ops._has_table(db, "visit_transcripts"):
        queued = int(db.execute(
            "SELECT COUNT(*) FROM visit_transcripts WHERE state='queued'"
        ).fetchone()[0])
        running = int(db.execute(
            "SELECT COUNT(*) FROM visit_transcripts WHERE state='running'"
        ).fetchone()[0])
    return {
        "recording": recording,
        "queued": queued,
        "running": running,
        "total": recording + queued + running,
    }


def _any_benchmark_lock_held(root: Path) -> bool:
    runs_dir = root / RUNS_DIR_REL
    if not runs_dir.is_dir() or runs_dir.is_symlink():
        return False
    try:
        entries = sorted(runs_dir.iterdir())
    except OSError:
        return False
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir() or not _RUN_ID_RE.fullmatch(entry.name):
            continue
        lock_path = entry / "run.lock"
        if not lock_path.exists() or lock_path.is_symlink():
            continue
        try:
            fd = safe_io.open_lock_file(str(lock_path))
        except OSError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            with suppress(OSError):
                os.close(fd)
    return False


def _default_release_verifier(root: Path) -> tuple[bool, str | None]:
    with audio_isolation._ACTIVE_LOCK:
        if audio_isolation._ACTIVE_HANDLE is not None or audio_isolation._UNRELEASED_HANDLES:
            return False, "audio_release_pending"
    if _any_benchmark_lock_held(root):
        return False, "run_busy"
    return True, None


def _lookup_approved_target(
    root: Path,
    *,
    config_digest: str,
    diarizer_mode: str,
    report_digest: str | None = None,
    criteria_path: Path | None = None,
    now: float | None = None,
) -> tuple[audio_approval.ApprovalCheck, audio_registry.AudioCandidate]:
    """台帳と承認を照合する。内容の照合は呼出元で行い、切替時はその結果を確定まで保持する。"""
    if type(config_digest) is not str or not _SHA256_RE.fullmatch(config_digest):
        raise AudioSwitchError("invalid_fields", status=400)
    if type(diarizer_mode) is not str or diarizer_mode not in audio_registry.SUPPORTED_DIARIZER_METHODS:
        raise AudioSwitchError("invalid_fields", status=400)
    if report_digest is not None and (type(report_digest) is not str or not _SHA256_RE.fullmatch(report_digest)):
        raise AudioSwitchError("invalid_fields", status=400)

    inspection = audio_registry.inspect(root, only_digest=config_digest, verify_hashes=False)
    if inspection.registry_broken:
        raise AudioSwitchError("registry_corrupt", status=409)
    cand = inspection.by_digest(config_digest)
    if cand is None:
        raise AudioSwitchError("candidate_not_found", status=409)
    # 構成指紋に紐づく分離方式と不一致なら未承認の組替えとして拒否する。
    if cand.diarizer.get("method") != diarizer_mode:
        raise AudioSwitchError("unapproved_combination", status=409)
    if cand.status != audio_registry.STATUS_AVAILABLE:
        raise AudioSwitchError("candidate_artifact_mismatch", status=409)

    if report_digest is not None:
        checked = audio_approval.check_v2_readiness(
            root,
            config_digest=config_digest,
            diarizer_mode=diarizer_mode,
            report_digest=report_digest,
            criteria_path=criteria_path,
            now=now,
        )
        if not checked.ready:
            code = "approval_expired" if checked.state == "expired" else "target_not_approved"
            raise AudioSwitchError(code, status=409)
        return checked, cand

    # report_digest 未指定時は受領済み承認から最新の有効報告を照合する。
    latest = ops.latest_approval(
        root, config_digest=config_digest, diarizer_mode=diarizer_mode, criteria_path=criteria_path, now=now,
    )
    if latest is not None and latest.ready:
        return latest, cand
    if latest is not None and latest.state == "expired":
        raise AudioSwitchError("approval_expired", status=409)
    raise AudioSwitchError("target_not_approved", status=409)


def _resolve_approved_target(
    root: Path, *, config_digest: str, diarizer_mode: str, report_digest: str | None = None,
    criteria_path: Path | None = None, now: float | None = None,
) -> tuple[audio_approval.ApprovalCheck, audio_registry.AudioCandidate]:
    checked, candidate = _lookup_approved_target(
        root, config_digest=config_digest, diarizer_mode=diarizer_mode,
        report_digest=report_digest, criteria_path=criteria_path, now=now,
    )
    verified, _reason = audio_registry.verify_runtime_entity(root, config_digest)
    if not verified:
        raise AudioSwitchError("candidate_artifact_mismatch", status=409)
    return checked, candidate


def _prepare_activation(
    root: Path, target: dict[str, Any], *, criteria_path: Path | None,
    now: float | None, reservation_expires_at: float | None = None,
) -> tuple[audio_approval.ApprovalCheck, Callable[[], dict[str, Any]]]:
    if not target.get("report_digest"):
        raise AudioSwitchError("target_not_approved", status=409)
    checked, _candidate = _lookup_approved_target(
        root, config_digest=target.get("config_digest", ""), diarizer_mode=target.get("diarizer_mode", ""),
        report_digest=target.get("report_digest"), criteria_path=criteria_path, now=now,
    )
    try:
        return checked, audio_approval.prepare_v2_activation(
            root, checked, criteria_path=criteria_path, now=now, reservation_expires_at=reservation_expires_at,
        )
    except (OSError, ValueError) as exc:
        raise AudioSwitchError("candidate_artifact_mismatch", status=409) from exc


def _default_synthetic_check(
    root: Path,
    target: dict[str, Any],
    *,
    criteria_path: Path | None = None,
    now: float | None = None,
) -> tuple[bool, str | None]:
    """切替直前の短い合成整合確認と隔離プローブ・実体照合（DB排他外で実行、外部通信・実音声なし）。"""
    if not audio_probe.FIXED_PROBE_INPUT or len(audio_probe.FIXED_PROBE_INPUT) % audio.SAMPLE_BYTES != 0:
        return False, "audio_stage_failed"
    try:
        _checked, cand = _resolve_approved_target(
            root,
            config_digest=target["config_digest"],
            diarizer_mode=target["diarizer_mode"],
            report_digest=target.get("report_digest"),
            criteria_path=criteria_path,
            now=now,
        )
    except AudioSwitchError as exc:
        return False, exc.code
    # 専用の環境検査があればそれを使い、省略時は文字起こしの実行物が兼ねる。
    gen_dir = Path(root).resolve() / audio_registry.V2_GENERATIONS_REL / cand.generation_id
    exec_art = audio_registry.stage_engine(cand.artifacts, "probe")
    if exec_art is None:
        return False, "candidate_artifact_mismatch"
    probe_cand = audio_probe.ProbeCandidate(
        candidate_id=cand.candidate_id,
        runtime=audio_registry._ASR_RUNTIME.get(cand.asr.get("method"), ""),
        executable=str((gen_dir / exec_art.relpath).resolve()),
        readonly_paths=(str(gen_dir),),
    )
    probe_res = audio_probe.run_probe(probe_cand, measured=True)
    if not probe_res.promotable:
        return False, "audio_stage_failed"
    try:
        audio_pipeline.check_candidate_stages(
            Path(root), cand, audio_probe.FIXED_PROBE_INPUT, timeout_s=audio_probe.DEFAULT_TIMEOUT_SECONDS,
        )
    except audio_isolation.AudioReleasePending:
        return False, "audio_release_pending"
    except Exception:
        return False, "audio_stage_failed"
    rel = audio_isolation.clear_unreleased_handles()
    if not rel.released:
        return False, "audio_release_pending"
    return True, None


def _current_pointer_snapshot(root: Path) -> tuple[dict[str, Any] | None, str]:
    pointer, ptr_state = ops._read_active_pointer_lightweight(root)
    if ptr_state == "invalid":
        return None, "invalid"
    return pointer, ptr_state


def _pointers_equal(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    if a is None and b is None:
        return True
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    return (
        a.get("config_digest") == b.get("config_digest")
        and a.get("diarizer_mode") == b.get("diarizer_mode")
        and a.get("report_digest") == b.get("report_digest")
    )


def _parse_ttl(raw: Any) -> int:
    if raw is None:
        return DEFAULT_RESERVATION_TTL_S
    if type(raw) is not int or not (MIN_RESERVATION_TTL_S <= raw <= MAX_RESERVATION_TTL_S):
        raise AudioSwitchError("invalid_fields", status=400)
    return raw


def _do_plan(
    root: Path,
    db,
    body: dict[str, Any],
    *,
    homecare_path: Path,
    now_ts: float,
    criteria_path: Path | None = None,
) -> dict[str, Any]:
    target_cd = body.get("target_config_digest")
    target_dm = body.get("target_diarizer_mode")
    target_rd = body.get("target_report_digest")
    expected_version = body.get("expected_version")
    ttl_s = _parse_ttl(body.get("ttl_seconds"))

    if expected_version is not None and (type(expected_version) is not int or expected_version < 0):
        raise AudioSwitchError("invalid_fields", status=400)

    office_fp = ops.office_fingerprint(root, homecare_path)

    with _switch_file_lock(root):
        state = _load_switch_state_raw(root)
        if state.get("recovery_required"):
            raise AudioSwitchError("audio_deferred_recovery", status=409)
        if (
            state["status"] == "reserved"
            and isinstance(state.get("expires_at"), (int, float))
            and now_ts < state["expires_at"]
        ):
            raise AudioSwitchError("switch_already_reserved", status=409)

        cur_version = int(state["version"])
        if expected_version is not None and expected_version != cur_version:
            raise AudioSwitchError("version_conflict", status=409)

        current_ptr, ptr_state = _current_pointer_snapshot(root)
        if ptr_state == "invalid":
            raise AudioSwitchError("active_pointer_invalid", status=409)

        checked, cand = _resolve_approved_target(
            root,
            config_digest=target_cd,
            diarizer_mode=target_dm,
            report_digest=target_rd,
            criteria_path=criteria_path,
            now=now_ts,
        )

        target_ref = {
            "candidate_id": cand.candidate_id,
            "config_digest": checked.config_digest,
            "diarizer_mode": checked.diarizer_mode,
            "report_digest": checked.report_digest,
        }
        operation_id = "sw-" + secrets.token_hex(10)
        plan_payload = {
            "operation_id": operation_id,
            "office_fingerprint": office_fp,
            "expected_version": cur_version,
            "current": _public_pointer(current_ptr),
            "target": target_ref,
        }
        plan_digest = mcs_util.payload_hash(plan_payload)
        active_work = _active_work_counts(db)

        state["office_fingerprint"] = office_fp
        state["operation_id"] = operation_id
        state["plan_digest"] = plan_digest
        state["status"] = "planned"
        state["planned"] = {
            "operation_id": operation_id,
            "plan_digest": plan_digest,
            "expected_version": cur_version,
            "current": current_ptr,
            "target": target_ref,
            "ttl_seconds": ttl_s,
            "planned_at": now_ts,
        }
        state["updated_at"] = now_ts
        _save_switch_state(root, state)

    return {
        "ok": True,
        "action": "plan",
        "operation_id": operation_id,
        "plan_digest": plan_digest,
        "expected_version": cur_version,
        "first_activation": current_ptr is None,
        "current": _public_pointer(current_ptr),
        "target": _public_pointer(target_ref),
        "active_work": active_work,
        "ttl_seconds": ttl_s,
        "settings_auto_enabled": False,
    }


def _do_reserve(
    root: Path,
    db,
    body: dict[str, Any],
    *,
    homecare_path: Path,
    now_ts: float,
    criteria_path: Path | None = None,
) -> dict[str, Any]:
    op_id = body.get("operation_id")
    expected_version = body.get("expected_version")
    plan_digest = body.get("plan_digest")
    ttl_override = body.get("ttl_seconds")

    if type(op_id) is not str or not _OP_ID_RE.fullmatch(op_id):
        raise AudioSwitchError("invalid_fields", status=400)
    if type(expected_version) is not int or expected_version < 0:
        raise AudioSwitchError("invalid_fields", status=400)
    if plan_digest is not None and (type(plan_digest) is not str or not _SHA256_RE.fullmatch(plan_digest)):
        raise AudioSwitchError("invalid_fields", status=400)
    ttl_s = _parse_ttl(ttl_override) if ttl_override is not None else None

    office_fp = ops.office_fingerprint(root, homecare_path)

    with _switch_file_lock(root):
        state = _load_switch_state_raw(root)
        if state.get("recovery_required"):
            raise AudioSwitchError("audio_deferred_recovery", status=409)
        if state.get("office_fingerprint") != office_fp:
            raise AudioSwitchError("office_mismatch", status=403)
        planned = state.get("planned")
        if (
            state["status"] != "planned"
            or not isinstance(planned, dict)
            or planned.get("operation_id") != op_id
        ):
            raise AudioSwitchError("stale_plan", status=409)
        if expected_version != int(state["version"]) or expected_version != planned.get("expected_version"):
            raise AudioSwitchError("version_conflict", status=409)
        if plan_digest is not None and plan_digest != planned.get("plan_digest"):
            raise AudioSwitchError("stale_plan", status=409)

        if _any_benchmark_lock_held(root):
            raise AudioSwitchError("run_busy", status=409)

        current_ptr, ptr_state = _current_pointer_snapshot(root)
        if ptr_state == "invalid" or not _pointers_equal(current_ptr, planned.get("current")):
            raise AudioSwitchError("stale_plan", status=409)

        target = planned.get("target")
        if not isinstance(target, dict):
            raise AudioSwitchError("stale_plan", status=409)

        checked, cand = _resolve_approved_target(
            root,
            config_digest=target["config_digest"],
            diarizer_mode=target["diarizer_mode"],
            report_digest=target.get("report_digest"),
            criteria_path=criteria_path,
            now=now_ts,
        )

        effective_ttl = int(ttl_s if ttl_s is not None else planned.get("ttl_seconds", DEFAULT_RESERVATION_TTL_S))
        expires_at = now_ts + effective_ttl
        new_version = int(state["version"]) + 1
        active_work = _active_work_counts(db)

        state.update({
            "status": "reserved",
            "version": new_version,
            "operation_id": op_id,
            "plan_digest": planned["plan_digest"],
            "previous": current_ptr,
            "target": {
                "candidate_id": cand.candidate_id,
                "config_digest": checked.config_digest,
                "diarizer_mode": checked.diarizer_mode,
                "report_digest": checked.report_digest,
            },
            "reserved_at": now_ts,
            "expires_at": expires_at,
            "recovery_required": False,
            "last_error": None,
            "updated_at": now_ts,
        })
        _save_switch_state(root, state)

    return {
        "ok": True,
        "action": "reserve",
        "operation_id": op_id,
        "version": new_version,
        "status": "reserved",
        "reserved_at": now_ts,
        "expires_at": expires_at,
        "active_work": active_work,
        "active_unchanged": True,
        "settings_auto_enabled": False,
    }


def commit_if_ready(
    root: Path | str,
    db,
    *,
    now: float | None = None,
    criteria_path: Path | None = None,
    synthetic_checker: Callable[[Path, dict[str, Any]], tuple[bool, str | None]] | None = None,
    release_verifier: Callable[[Path], tuple[bool, str | None]] | None = None,
    host_lock_ctx: Any = None,
) -> dict[str, Any]:
    """予約済み切替を消化完了・短い合成確認・解放確認後に短い DB 排他区間で原子確定する。

    - 録音中・queued・running が残る間は現行を維持して待機する。
    - 上限時間超過時は予約だけを失効させ、現行 active.json は変更しない。
    - 録音・文字起こし・話者分離・要約の設定を自動で有効にしない。
    """
    root_path = Path(root)
    now_ts = time.time() if now is None else float(now)

    with _switch_file_lock(root_path):
        state = _load_switch_state_raw(root_path)
        if state["status"] in ("reserved", "committing") and state.get("office_fingerprint") != ops.office_fingerprint(
            root_path, db.execute("PRAGMA database_list").fetchone()[2],
        ):
            # 別の台帳のサーバーは、予約した事業所の録音や処理待ちを確かめられない。何も変えずに戻す。
            return {"committed": False, "status": state["status"], "reason": "office_mismatch"}
        if state["status"] == "committing":
            # 切替途中の停止からの起動時照合: active.json が target なら確定完了、previous なら安全失敗、それ以外は要復旧。
            cur_ptr, ptr_state = _current_pointer_snapshot(root_path)
            tgt = state.get("target")
            if ptr_state != "invalid" and isinstance(tgt, dict) and _pointers_equal(cur_ptr, tgt):
                state["status"] = "committed"
                state["active"] = cur_ptr
                state["committed_at"] = state.get("committed_at") or now_ts
                state["recovery_required"] = False
                state["last_error"] = None
                state["updated_at"] = now_ts
                state["version"] = int(state["version"]) + 1
                _save_switch_state(root_path, state)
                return {
                    "committed": True,
                    "reconciled": True,
                    "status": "committed",
                    "operation_id": state.get("operation_id"),
                    "version": state["version"],
                    "active": _public_pointer(cur_ptr),
                    "previous": _public_pointer(state.get("previous")),
                    "settings_auto_enabled": False,
                }
            if ptr_state != "invalid" and _pointers_equal(cur_ptr, state.get("previous")):
                state["status"] = "failed"
                state["recovery_required"] = False
                state["last_error"] = "switch_interrupted_previous_intact"
                state["updated_at"] = now_ts
                state["version"] = int(state["version"]) + 1
                _save_switch_state(root_path, state)
                return {
                    "committed": False,
                    "reconciled": True,
                    "status": "failed",
                    "error_code": "switch_interrupted_previous_intact",
                    "recovery_required": False,
                }
            state["status"] = "recovery_required"
            state["recovery_required"] = True
            state["last_error"] = "switch_interrupted_inconsistent"
            state["updated_at"] = now_ts
            state["version"] = int(state["version"]) + 1
            _save_switch_state(root_path, state)
            return {
                "committed": False,
                "reconciled": True,
                "status": "recovery_required",
                "error_code": "switch_interrupted_inconsistent",
                "recovery_required": True,
            }

        if state["status"] != "reserved":
            return {"committed": False, "status": state["status"], "recovery_required": bool(state.get("recovery_required"))}

        def _expire_reservation(at: float) -> dict[str, Any]:
            state["status"] = "expired"
            state["expired_at"] = at
            state["last_error"] = "switch_reservation_expired"
            state["updated_at"] = at
            state["version"] = int(state["version"]) + 1
            _save_switch_state(root_path, state)
            return {
                "committed": False,
                "expired": True,
                "status": "expired",
                "reason": "reservation_expired",
                "error_code": "switch_reservation_expired",
                "recovery_required": False,
                "version": state["version"],
            }

        expires_at = state.get("expires_at")
        if not isinstance(expires_at, (int, float)) or not now_ts < expires_at:
            return _expire_reservation(now_ts)

        # 1. 長時間 DB ロックを取らずに消化待ちを確認する。
        active_work = _active_work_counts(db)
        if active_work["total"] > 0:
            return {
                "committed": False,
                "waiting": True,
                "status": "reserved",
                "active_work": active_work,
            }

        # 2. DB 排他に入る前に解放確認と短い合成確認を済ませる。
        rel_fn = _default_release_verifier if release_verifier is None else release_verifier
        rel_ok, rel_code = rel_fn(root_path)
        if not rel_ok:
            return {
                "committed": False,
                "waiting": True,
                "status": "reserved",
                "reason": rel_code or "audio_release_pending",
            }

        target = state.get("target")
        if not isinstance(target, dict):
            state["status"] = "failed"
            state["last_error"] = "stale_plan"
            state["updated_at"] = now_ts
            state["version"] = int(state["version"]) + 1
            _save_switch_state(root_path, state)
            return {"committed": False, "status": "failed", "error_code": "stale_plan", "recovery_required": False}

        effective_host_ctx = host_lock_ctx
        if effective_host_ctx is None and synthetic_checker is None:
            effective_host_ctx = lambda: audio_pipeline.default_host_lock_context(  # noqa: E731
                "audio_switch",
                data_dir=audio.root_for(db).parent,
                runtime_home=root_path,
                db=db,
            )

        if synthetic_checker is not None:
            syn_ok, syn_code = synthetic_checker(root_path, dict(target))
        else:
            # 検査は各工程のモデルを読み込むので、LLM などの重い処理と重ねない。空くまでは予約のまま待つ。
            try:
                with effective_host_ctx() if callable(effective_host_ctx) else effective_host_ctx:
                    syn_ok, syn_code = _default_synthetic_check(
                        root_path,
                        target,
                        criteria_path=criteria_path,
                        now=now_ts,
                    )
            except audio_locks.AudioDeferred as exc:
                return {
                    "committed": False,
                    "waiting": True,
                    "status": "reserved",
                    "reason": exc.code,
                }
        if not syn_ok:
            err_code = syn_code or "audio_stage_failed"
            state["status"] = "failed"
            state["last_error"] = err_code
            state["recovery_required"] = False
            state["updated_at"] = now_ts
            state["version"] = int(state["version"]) + 1
            _save_switch_state(root_path, state)
            return {
                "committed": False,
                "status": "failed",
                "error_code": err_code,
                "recovery_required": False,
            }

        # 2.5. DB 排他に入る前に、重い承認・実体照合を完了させる（DB書込みロック時間を最小化）。
        try:
            prechecked, activate = _prepare_activation(
                root_path, target, criteria_path=criteria_path, now=now, reservation_expires_at=expires_at,
            )
        except AudioSwitchError as exc:
            state["status"] = "failed"
            state["last_error"] = exc.code
            state["recovery_required"] = False
            state["updated_at"] = time.time() if now is None else float(now)
            state["version"] = int(state["version"]) + 1
            _save_switch_state(root_path, state)
            return {
                "committed": False,
                "status": "failed",
                "error_code": exc.code,
                "recovery_required": False,
            }

        # 3. 短い DB 排他区間だけで新規録音開始・再試行と直列化し、再検査のうえ active.json を原子切替。
        ledger_lock_path = audio.root_for(db).parent / audio_pipeline.V2_LEDGER_LOCK_NAME

        def _commit_under_short_tx(*, require_host: bool) -> dict[str, Any]:
            with audio_locks.acquire_audio_ledger_lock(
                ledger_lock_path,
                operation="audio_switch",
                require_host=require_host,
                db=db,
            ):
                with audio_locks.short_db_tx(db):
                    # 確定直前に期限・切替設定・復元保留・処理残数を再確認する。
                    now_ts = time.time() if now is None else float(now)
                    if now_ts >= expires_at:
                        return _expire_reservation(now_ts)
                    if settings.stored_value(db, settings.CORE_SCHEMA, ops.SWITCH_ENABLED_KEY) is not True:
                        return {
                            "committed": False,
                            "status": "reserved",
                            "error_code": "switch_disabled",
                            "recovery_required": False,
                        }
                    # 待機直前に開始された録音・キューがあれば現行で消化させる。
                    rechecked_work = _active_work_counts(db)
                    if rechecked_work["total"] > 0:
                        return {
                            "committed": False,
                            "waiting": True,
                            "status": "reserved",
                            "active_work": rechecked_work,
                        }
                    if audio.restored(db):
                        return {
                            "committed": False,
                            "status": "reserved",
                            "error_code": "audio_restored_hold",
                            "recovery_required": False,
                        }

                    current_ptr, ptr_state = _current_pointer_snapshot(root_path)
                    if ptr_state == "invalid" or not _pointers_equal(current_ptr, state.get("previous")):
                        state["status"] = "failed"
                        state["last_error"] = "stale_plan"
                        state["updated_at"] = now_ts
                        state["version"] = int(state["version"]) + 1
                        _save_switch_state(root_path, state)
                        return {
                            "committed": False,
                            "status": "failed",
                            "error_code": "stale_plan",
                            "recovery_required": False,
                        }

                    # 切替途中のクラッシュから起動時に照合できるよう committing 状態を先に永続化する。
                    state["status"] = "committing"
                    state["updated_at"] = now_ts
                    state["version"] = int(state["version"]) + 1
                    _save_switch_state(root_path, state)

                    try:
                        new_pointer = activate()
                    except audio_approval.ActivationExpired as exc:
                        if str(exc) == "switch_reservation_expired":
                            return _expire_reservation(time.time() if now is None else float(now))
                        raise AudioSwitchError("approval_expired") from exc
                    except (OSError, ValueError):
                        after_ptr, after_state = _current_pointer_snapshot(root_path)
                        consistent = (
                            after_state != "invalid"
                            and _pointers_equal(after_ptr, state.get("previous"))
                        )
                        state["status"] = "failed" if consistent else "recovery_required"
                        state["recovery_required"] = not consistent
                        state["last_error"] = "switch_commit_failed"
                        state["updated_at"] = now_ts
                        state["version"] = int(state["version"]) + 1
                        _save_switch_state(root_path, state)
                        return {
                            "committed": False,
                            "status": state["status"],
                            "error_code": "switch_commit_failed",
                            "recovery_required": not consistent,
                        }
                    now_ts = time.time() if now is None else float(now)
                    verify_after = audio_approval.check_v2_readiness(
                        root_path,
                        config_digest=prechecked.config_digest,
                        diarizer_mode=prechecked.diarizer_mode,
                        criteria_path=criteria_path,
                        now=now_ts,
                    )
                    if not verify_after.ready:
                        state["status"] = "recovery_required"
                        state["recovery_required"] = True
                        state["last_error"] = "active_verification_failed"
                        state["updated_at"] = now_ts
                        state["version"] = int(state["version"]) + 1
                        _save_switch_state(root_path, state)
                        return {
                            "committed": False,
                            "status": "recovery_required",
                            "error_code": "active_verification_failed",
                            "recovery_required": True,
                        }

                    state["status"] = "committed"
                    state["active"] = new_pointer
                    state["committed_at"] = now_ts
                    state["updated_at"] = now_ts
                    state["recovery_required"] = False
                    state["last_error"] = None
                    state["version"] = int(state["version"]) + 1
                    _save_switch_state(root_path, state)

                    return {
                        "committed": True,
                        "status": "committed",
                        "operation_id": state["operation_id"],
                        "version": state["version"],
                        "active": _public_pointer(new_pointer),
                        "previous": _public_pointer(state.get("previous")),
                        "settings_auto_enabled": False,
                    }

        try:
            if effective_host_ctx is not None:
                cm = effective_host_ctx() if callable(effective_host_ctx) else effective_host_ctx
                with cm:
                    return _commit_under_short_tx(require_host="host" in audio_locks.held_lock_levels())
            return _commit_under_short_tx(require_host=False)
        except audio_locks.AudioDeferred as exc:
            return {
                "committed": False,
                "waiting": True,
                "status": "reserved",
                "reason": exc.code,
            }
        except AudioSwitchError as exc:
            state["status"] = "failed"
            state["last_error"] = exc.code
            state["recovery_required"] = False
            state["updated_at"] = now_ts
            state["version"] = int(state["version"]) + 1
            _save_switch_state(root_path, state)
            return {
                "committed": False,
                "status": "failed",
                "error_code": exc.code,
                "recovery_required": False,
            }


def _do_cancel(
    root: Path,
    body: dict[str, Any],
    *,
    homecare_path: Path,
    now_ts: float,
) -> dict[str, Any]:
    op_id = body.get("operation_id")
    if type(op_id) is not str or not _OP_ID_RE.fullmatch(op_id):
        raise AudioSwitchError("invalid_fields", status=400)

    office_fp = ops.office_fingerprint(root, homecare_path)

    with _switch_file_lock(root):
        state = _load_switch_state_raw(root)
        if state.get("office_fingerprint") != office_fp:
            raise AudioSwitchError("office_mismatch", status=403)
        if state["status"] not in ("planned", "reserved") or state.get("operation_id") != op_id:
            raise AudioSwitchError("stale", status=409)
        state["status"] = "cancelled"
        state["cancelled_at"] = now_ts
        state["updated_at"] = now_ts
        state["planned"] = None
        state["version"] = int(state["version"]) + 1
        _save_switch_state(root, state)

    return {
        "ok": True,
        "action": "cancel",
        "operation_id": op_id,
        "status": "cancelled",
        "version": state["version"],
        "active_unchanged": True,
    }


def _do_restore(
    root: Path,
    db,
    body: dict[str, Any],
    *,
    homecare_path: Path,
    now: float | None,
    criteria_path: Path | None = None,
    release_verifier: Callable[[Path], tuple[bool, str | None]] | None = None,
) -> dict[str, Any]:
    now_ts = time.time() if now is None else float(now)
    op_id = body.get("operation_id")
    expected_version = body.get("expected_version")
    if op_id is not None and (type(op_id) is not str or not _OP_ID_RE.fullmatch(op_id)):
        raise AudioSwitchError("invalid_fields", status=400)
    if expected_version is not None and (type(expected_version) is not int or expected_version < 0):
        raise AudioSwitchError("invalid_fields", status=400)

    office_fp = ops.office_fingerprint(root, homecare_path)

    with _switch_file_lock(root):
        state = _load_switch_state_raw(root)
        if state.get("office_fingerprint") is None:
            raise AudioSwitchError("nothing_to_restore", status=409)
        if state.get("office_fingerprint") != office_fp:
            raise AudioSwitchError("office_mismatch", status=403)
        if op_id is not None and state.get("operation_id") != op_id:
            raise AudioSwitchError("stale", status=409)
        if expected_version is not None and expected_version != int(state["version"]):
            raise AudioSwitchError("version_conflict", status=409)

        previous = state.get("previous")
        if not isinstance(previous, dict):
            state["status"] = "recovery_required"
            state["recovery_required"] = True
            state["last_error"] = "restore_previous_missing"
            state["updated_at"] = now_ts
            state["version"] = int(state["version"]) + 1
            _save_switch_state(root, state)
            raise AudioSwitchError(
                "restore_previous_missing",
                status=409,
                extra={"restored": False, "recovery_required": True},
            )

        # 切替前後の参照を照合する。記録にない第三の構成へ変わっていたら矛盾を防ぐため復帰せず要復旧とする。
        current_ptr, ptr_state = _current_pointer_snapshot(root)
        if ptr_state == "ok" and current_ptr is not None:
            matches_known = (
                _pointers_equal(current_ptr, state.get("active"))
                or _pointers_equal(current_ptr, state.get("target"))
                or _pointers_equal(current_ptr, previous)
            )
            if not matches_known:
                state["status"] = "recovery_required"
                state["recovery_required"] = True
                state["last_error"] = "active_reference_mismatch"
                state["updated_at"] = now_ts
                state["version"] = int(state["version"]) + 1
                _save_switch_state(root, state)
                raise AudioSwitchError(
                    "active_reference_mismatch",
                    status=409,
                    extra={"restored": False, "recovery_required": True},
                )

        # 旧構成が依然として承認済み＋実体有効である場合のみ復帰する。
        try:
            _checked, restore = _prepare_activation(root, previous, criteria_path=criteria_path, now=now)
        except AudioSwitchError as exc:
            # 旧構成が無効・失効なら active.json を書き換えず recovery_required=True に固定する。
            state["status"] = "recovery_required"
            state["recovery_required"] = True
            state["last_error"] = exc.code
            state["updated_at"] = now_ts
            state["version"] = int(state["version"]) + 1
            _save_switch_state(root, state)
            raise AudioSwitchError(
                "previous_config_invalid",
                status=409,
                extra={"restored": False, "recovery_required": True, "detail_code": exc.code},
            ) from exc

        rel_fn = _default_release_verifier if release_verifier is None else release_verifier
        rel_ok, rel_code = rel_fn(root)
        if not rel_ok:
            raise AudioSwitchError(rel_code or "audio_release_pending", status=409)

        ledger_lock_path = audio.root_for(db).parent / audio_pipeline.V2_LEDGER_LOCK_NAME
        try:
            with audio_locks.acquire_audio_ledger_lock(
                ledger_lock_path,
                operation="audio_switch",
                require_host=False,
                db=db,
            ):
                with audio_locks.short_db_tx(db):
                    active_work = _active_work_counts(db)
                    if active_work["total"] > 0:
                        raise AudioSwitchError("audio_deferred_busy", status=409, extra={"active_work": active_work})
                    latest, latest_state = _current_pointer_snapshot(root)
                    if latest_state != ptr_state or not _pointers_equal(latest, current_ptr):
                        raise AudioSwitchError("active_reference_mismatch", status=409)
                    try:
                        restored_ptr = restore()
                    except (OSError, ValueError) as exc:
                        state["status"] = "recovery_required"
                        state["recovery_required"] = True
                        state["last_error"] = "previous_config_invalid"
                        state["updated_at"] = time.time() if now is None else float(now)
                        state["version"] = int(state["version"]) + 1
                        _save_switch_state(root, state)
                        raise AudioSwitchError(
                            "previous_config_invalid", status=409, extra={"restored": False, "recovery_required": True},
                        ) from exc
                    now_ts = restored_ptr["activated_at"]
                    state["status"] = "restored"
                    state["active"] = restored_ptr
                    state["restored_at"] = now_ts
                    state["updated_at"] = now_ts
                    state["recovery_required"] = False
                    state["last_error"] = None
                    state["version"] = int(state["version"]) + 1
                    _save_switch_state(root, state)
        except audio_locks.AudioDeferred as exc:
            raise AudioSwitchError(exc.code, status=409) from exc

    return {
        "ok": True,
        "action": "restore",
        "restored": True,
        "recovery_required": False,
        "version": state["version"],
        "active": _public_pointer(restored_ptr),
        "settings_auto_enabled": False,
    }


def _well_formed_body(body: Any) -> tuple[bool, str | None]:
    if type(body) is not dict:
        return False, None
    action = body.get("action")
    if type(action) is not str or action not in _ALLOWED_ACTION_KEYS:
        return False, None
    if not set(body.keys()) <= _ALLOWED_ACTION_KEYS[action]:
        return False, None
    return True, action


def change(
    handler,
    body: Any,
    *,
    now: float | None = None,
    criteria_path: Path | None = None,
    release_verifier: Callable[[Path], tuple[bool, str | None]] | None = None,
) -> None:
    """POST api/ops/audio.switch ハンドラ（candidates / plan / reserve / cancel / restore）。"""
    raw_action = body.get("action") if isinstance(body, dict) else None
    auth_action = (
        f"switch_{raw_action}"
        if isinstance(raw_action, str) and raw_action in _ALLOWED_ACTION_KEYS
        else "switch_cancel"
    )
    auth = ops.authorize(handler, auth_action, body=body, now=now)
    if not auth.ok or auth.root is None:
        handler._error(auth.status, auth.error_code or "forbidden")
        return

    ok_shape, action = _well_formed_body(body)
    if not ok_shape or action is None:
        handler._error(400, "bad_request")
        return

    if action == "candidates":
        if handler.server.tailnet_host and not handler._audit("view", "audio_switch", outcome="ok"):
            handler._error(503, "access_log_unavailable")
            return
        try:
            candidates = ops.switch_candidates(
                auth.root, now_ts=time.time() if now is None else float(now), criteria_path=criteria_path,
            )
        except (OSError, ValueError):
            handler._error(503, "storage_unavailable")
            return
        handler._json(200, {"ok": True, "candidates": candidates})
        return

    # 操作を記録できないときは、状態を変える前に止める。
    if handler.server.tailnet_host and not handler._audit("command", "audio_switch", outcome="submit"):
        handler._error(503, "access_log_unavailable")
        return

    now_ts = time.time() if now is None else float(now)
    homecare_path = Path(handler.server.homecare)

    try:
        if action == "cancel":
            payload = _do_cancel(auth.root, body, homecare_path=homecare_path, now_ts=now_ts)
            http_status = 200
        elif action == "restore":
            modules = getattr(getattr(handler.server, "homecare_registry", None), "modules", ())
            with closing(store.connect(handler.server.homecare, modules, migrate=False)) as db:
                payload = _do_restore(
                    auth.root,
                    db,
                    body,
                    homecare_path=homecare_path,
                    now=now,
                    criteria_path=criteria_path,
                    release_verifier=release_verifier,
                )
            http_status = 200
        else:
            with closing(store.connect_readonly(handler.server.homecare)) as db:
                if action == "plan":
                    payload = _do_plan(
                        auth.root,
                        db,
                        body,
                        homecare_path=homecare_path,
                        now_ts=now_ts,
                        criteria_path=criteria_path,
                    )
                    http_status = 200
                elif action == "reserve":
                    payload = _do_reserve(
                        auth.root,
                        db,
                        body,
                        homecare_path=homecare_path,
                        now_ts=now_ts,
                        criteria_path=criteria_path,
                    )
                    http_status = 202
                else:
                    handler._error(400, "bad_request")
                    return
    except AudioSwitchError as err:
        handler._json(err.status, {"error": err.code, **err.extra}, compress=False)
        return
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "storage_unavailable")
        return

    if handler.server.tailnet_host:
        handler._audit("command", "audio_switch", outcome="ok")
    handler._json(http_status, payload)
