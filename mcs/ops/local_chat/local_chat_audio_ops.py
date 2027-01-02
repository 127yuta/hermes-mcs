"""訪問録音の運用状態照会と共通認可を提供し、未測定・期限超過・未導入を分離して返す。"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time
from typing import Any

import homecare_audio as audio
import homecare_audio_approval as audio_approval
import homecare_audio_locks as audio_locks
import homecare_audio_pipeline as audio_pipeline
import homecare_audio_registry as audio_registry
import homecare_settings as settings
import homecare_store as store
import local_chat_homecare as hc
import mcs_util
import safe_io

BENCHMARK_ENABLED_KEY = "core.audio.benchmark_enabled"
SWITCH_ENABLED_KEY = "core.audio.switch_enabled"
RECORDING_ENABLED_KEY = "core.audio.recording_enabled"
TRANSCRIPTION_ENABLED_KEY = "core.audio.transcription_enabled"
DIARIZATION_ENABLED_KEY = "core.audio.diarization_enabled"

AUDIO_SETTING_KEYS = (
    RECORDING_ENABLED_KEY,
    TRANSCRIPTION_ENABLED_KEY,
    DIARIZATION_ENABLED_KEY,
    BENCHMARK_ENABLED_KEY,
    SWITCH_ENABLED_KEY,
)

READ_ACTIONS = frozenset({"status", "runs_read"})
BENCHMARK_WRITE_ACTIONS = frozenset({"runs_inspect", "runs_plan", "runs_start", "runs_cancel"})
# switch_candidates は状態を変えないが、管理者だけに返すので書込みと同じ照合を通す。
SWITCH_WRITE_ACTIONS = frozenset({"switch_candidates", "switch_plan", "switch_reserve", "switch_cancel", "switch_restore"})
WRITE_ACTIONS = BENCHMARK_WRITE_ACTIONS | SWITCH_WRITE_ACTIONS
VALID_ACTIONS = READ_ACTIONS | WRITE_ACTIONS

DEVELOPER_COOKIE = "__Host-mcs_developer_session"
SWITCH_STATE_REL = audio_approval.AUDIO_V2_DIR_REL / "switch_state.json"
RUNS_DIR_REL = Path("data/homecare_audio_runs")

MAX_PRIVATE_JSON_BYTES = 256 * 1024
AGGREGATE_ROW_LIMIT = 5000
AGGREGATE_CACHE_TTL_S = 15.0
AGGREGATE_CACHE_MAX_ENTRIES = 16
RESOURCE_STALE_SECONDS = 300.0

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_OPAQUE_CANDIDATE_RE = re.compile(r"^a-[0-9a-f]{20}$")
_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

_AGG_CACHE_LOCK = threading.Lock()
_AGG_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


@dataclass(frozen=True)
class AuthResult:
    """音声運用 API のサーバー側認可結果（機密・絶対パス非含有）。"""

    ok: bool
    status: int
    error_code: str | None = None
    root: Path | None = None
    actor_staff_id: int | None = None
    resident: bool = False
    is_admin: bool = False
    flags: dict[str, bool] | None = None


def clear_status_cache() -> None:
    """事業所別の集計キャッシュを消去する（テスト・再初期化用）。"""
    with _AGG_CACHE_LOCK:
        _AGG_CACHE.clear()


def office_fingerprint(root: Path | str, homecare_path: Path | str) -> str:
    """導入先ルートと台帳位置から非可逆な事業所指紋（SHA-256）を算出する。"""
    resolved_root = str(Path(root).resolve())
    resolved_db = str(Path(homecare_path).resolve())
    return mcs_util.payload_hash({"root": resolved_root, "homecare": resolved_db})


def read_private_json(path: Path, limit: int = MAX_PRIVATE_JSON_BYTES) -> Any:
    """0600・所有者一致・symlink 拒否・上限付きで私有 JSON を読み取る。"""
    if path.is_symlink():
        raise ValueError("symlink_rejected")
    for ancestor in (path.parent, path.parent.parent):
        if ancestor.is_symlink():
            raise ValueError("symlink_rejected")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with safe_io.fdopen_owned(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
            or info.st_size > limit
        ):
            raise ValueError("permissions")
        raw = safe_io.read_bounded(stream, info.st_size, limit)
    if len(raw) > limit:
        raise ValueError("too_large")
    return mcs_util.strict_json(raw.decode("utf-8"))


def write_private_json_atomic(path: Path, payload: dict[str, Any], limit: int = MAX_PRIVATE_JSON_BYTES) -> str:
    """0600・symlink 拒否・サイズ上限付きで私有 JSON を原子保存し、SHA-256 を返す。"""
    raw = mcs_util.canonical(payload)
    if len(raw) > limit:
        raise ValueError("too_large")
    safe_io.make_private_dirs(path.parent)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("symlink_rejected")
    safe_io.atomic_write(str(path), lambda handle: handle.write(raw), mode=0o600, binary=True, makedirs=False)
    return hashlib.sha256(raw).hexdigest()


def _cookie_value(handler, name: str) -> str | None:
    getter = getattr(handler, "_cookie_header", None)
    header = getter() if callable(getter) else None
    if header is None:
        headers = getattr(handler, "headers", None)
        if headers is not None:
            values = headers.get_all("Cookie") if hasattr(headers, "get_all") else None
            if values:
                header = "; ".join(values)
            elif hasattr(headers, "get"):
                header = headers.get("Cookie")
    if not header:
        return None
    found = [val for k, _, val in (part.strip().partition("=") for part in header.split(";")) if k == name]
    return found[0] if len(found) == 1 and found[0] else None


def _session_cookie_token(handler) -> str | None:
    getter = getattr(handler, "_cookie_header", None)
    header = getter() if callable(getter) else None
    if header is None:
        headers = getattr(handler, "headers", None)
        if headers is not None:
            values = headers.get_all("Cookie") if hasattr(headers, "get_all") else None
            if values:
                header = "; ".join(values)
            elif hasattr(headers, "get"):
                header = headers.get("Cookie")
    return hc.session_cookie(header)


def _is_update_only_identity(handler, user: Any) -> bool:
    if isinstance(user, dict):
        if user.get("developer_only") is True or user.get("update_only") is True:
            return True
        if user.get("role") in ("update_only", "developer", "developer_only"):
            return True
    if user is None and _cookie_value(handler, DEVELOPER_COOKIE) is not None:
        return True
    return False


def _has_stale_user_flags(user: dict[str, Any]) -> bool:
    return any(
        user.get(flag) is True
        for flag in ("revoked", "expired", "logged_out", "stale", "inactive")
    )


def office_root(handler) -> tuple[Path | None, str | None]:
    """サーバーがこの導入先事業所・全患者・編集可能・非デモの運用画面に紐づくかを厳密検証する。"""
    server = getattr(handler, "server", None)
    if server is None:
        return None, "office_mismatch"
    if getattr(server, "demo", False) or getattr(server, "is_demo", False):
        return None, "demo_forbidden"
    if getattr(server, "read_only", False):
        return None, "read_only"
    if getattr(server, "allowed", None) is not None:
        return None, "scope_restricted"
    homecare = getattr(server, "homecare", None)
    snapshot = getattr(server, "snapshot", None)
    if homecare is None or snapshot is None:
        return None, "office_mismatch"
    try:
        root = Path(mcs_util.HOME).resolve()
        data = root / "data"
        if data.is_symlink() or data.resolve() != data:
            return None, "office_mismatch"
        if Path(homecare).resolve() != store.default_path(root).resolve():
            return None, "office_mismatch"
        if Path(snapshot).resolve() != (data / "snapshots" / "ledger-snapshot.db").resolve():
            return None, "office_mismatch"
        if getattr(server, "tailnet_host", None):
            access_dir = getattr(server, "access_log_dir", None)
            if access_dir is None or Path(access_dir).resolve() != data:
                return None, "office_mismatch"
    except (OSError, ValueError, RuntimeError, TypeError):
        return None, "office_mismatch"
    return root, None


def _has_table(db, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _verify_staff_admin(db, staff_id: int) -> tuple[bool, str | None]:
    if type(staff_id) is not int or staff_id <= 0:
        return False, "admin_required"
    if not _has_table(db, "staff"):
        return False, "session_invalid"
    row = db.execute(
        "SELECT active, admin FROM staff WHERE staff_id=?",
        (staff_id,),
    ).fetchone()
    if row is None or not row["active"]:
        return False, "session_invalid"
    if not row["admin"]:
        return False, "admin_required"
    return True, None


def _verify_session_cookie_if_present(db, handler, expected_staff_id: int, now_ts: float) -> bool:
    token = _session_cookie_token(handler)
    if not token:
        return True
    if not _has_table(db, "staff_sessions"):
        return True
    digest = hashlib.sha256(token.encode()).hexdigest()
    row = db.execute(
        "SELECT staff_id, revoked_at, expires_at, idle_deadline FROM staff_sessions WHERE session_hash=?",
        (digest,),
    ).fetchone()
    if row is None:
        return False
    if row["staff_id"] != expected_staff_id:
        return False
    if row["revoked_at"] is not None:
        return False
    if row["expires_at"] <= now_ts:
        return False
    if row["idle_deadline"] is not None and row["idle_deadline"] <= now_ts:
        return False
    return True


def _resolve_local_post_actor(handler, body: Any) -> tuple[int | None, str | None]:
    user = getattr(handler, "user", None)
    if _is_update_only_identity(handler, user):
        return None, "update_only_forbidden"
    if isinstance(user, dict) and _has_stale_user_flags(user):
        return None, "session_invalid"
    session_staff = user.get("staff_id") if isinstance(user, dict) else None
    body_staff = None
    if isinstance(body, dict):
        if "actor_staff_id" in body and body["actor_staff_id"] is not None:
            body_staff = body["actor_staff_id"]
        elif "actor" in body and body["actor"] is not None:
            body_staff = body["actor"]
    if session_staff is not None:
        if type(session_staff) is not int or session_staff <= 0:
            return None, "session_invalid"
        if user.get("admin") is False:
            return None, "admin_required"
        if body_staff is not None and body_staff != session_staff:
            return None, "actor_mismatch"
        return session_staff, None
    if body_staff is not None:
        if type(body_staff) is not int or body_staff <= 0:
            return None, "admin_required"
        return body_staff, None
    return None, "admin_required"


def settings_snapshot(db) -> dict[str, Any]:
    """音声関連設定の版・指紋・各フラグ・復元保留状態を返す。"""
    flags = {
        "recording_enabled": settings.stored_value(db, settings.CORE_SCHEMA, RECORDING_ENABLED_KEY) is True,
        "transcription_enabled": settings.stored_value(db, settings.CORE_SCHEMA, TRANSCRIPTION_ENABLED_KEY) is True,
        "diarization_enabled": settings.stored_value(db, settings.CORE_SCHEMA, DIARIZATION_ENABLED_KEY) is True,
        "benchmark_enabled": settings.stored_value(db, settings.CORE_SCHEMA, BENCHMARK_ENABLED_KEY) is True,
        "switch_enabled": settings.stored_value(db, settings.CORE_SCHEMA, SWITCH_ENABLED_KEY) is True,
    }
    restored_hold = False
    with suppress(OSError, sqlite3.Error, ValueError):
        restored_hold = bool(audio.restored(db))

    versions: dict[str, int] = {}
    if _has_table(db, "homecare_settings"):
        placeholders = ",".join("?" * len(AUDIO_SETTING_KEYS))
        rows = db.execute(
            f"SELECT key, version FROM homecare_settings WHERE key IN ({placeholders})",
            AUDIO_SETTING_KEYS,
        ).fetchall()
        for row in rows:
            versions[str(row["key"])] = int(row["version"])
    total_version = sum(versions.get(k, 0) for k in AUDIO_SETTING_KEYS)
    digest = mcs_util.payload_hash({
        "flags": flags,
        "versions": {k: versions.get(k, 0) for k in AUDIO_SETTING_KEYS},
        "restored_hold": restored_hold,
    })
    return {
        "version": total_version,
        "digest": digest,
        "flags": flags,
        "restored_hold": restored_hold,
    }


def _csrf_present_on_get(handler) -> bool:
    headers = getattr(handler, "headers", None)
    if headers is None:
        return False
    if hasattr(headers, "get_all"):
        return bool(headers.get_all("X-MCS-CSRF"))
    return headers.get("X-MCS-CSRF") is not None


def _check_csrf_write(handler) -> bool:
    checker = getattr(handler, "_csrf_ok", None)
    if callable(checker):
        return bool(checker())
    return False


def _check_csrf_matches(handler) -> bool:
    checker = getattr(handler, "_csrf_matches", None)
    if callable(checker):
        return bool(checker())
    return False


def authorize(
    handler,
    action: str,
    *,
    body: Any = None,
    db=None,
    now: float | None = None,
) -> AuthResult:
    """音声運用 API（照会・比較・切替）の共通サーバー側認可を実行する。"""
    if action not in VALID_ACTIONS:
        return AuthResult(ok=False, status=400, error_code="bad_request")

    root, office_err = office_root(handler)
    if office_err is not None or root is None:
        return AuthResult(ok=False, status=403, error_code=office_err or "office_mismatch")

    server = handler.server
    resident = bool(getattr(server, "tailnet_host", None))
    user = getattr(handler, "user", None)
    is_write = action in WRITE_ACTIONS
    now_ts = time.time() if now is None else float(now)

    if _is_update_only_identity(handler, user):
        return AuthResult(ok=False, status=403, error_code="update_only_forbidden", resident=resident)

    if is_write:
        if not _check_csrf_write(handler):
            return AuthResult(ok=False, status=403, error_code="csrf_invalid", resident=resident)
    elif _csrf_present_on_get(handler) and not _check_csrf_matches(handler):
        return AuthResult(ok=False, status=403, error_code="screen_changed", resident=resident)

    owned_db = db is None
    conn = db
    try:
        if conn is None:
            conn = store.connect_readonly(server.homecare)
    except (OSError, sqlite3.Error, ValueError):
        return AuthResult(ok=False, status=503, error_code="storage_unavailable", resident=resident)

    try:
        actor_staff_id: int | None = None
        is_admin = False

        if resident:
            if user is None:
                return AuthResult(ok=False, status=403, error_code="session_required", resident=True)
            if not isinstance(user, dict) or _has_stale_user_flags(user):
                return AuthResult(ok=False, status=403, error_code="session_invalid", resident=True)
            sid = user.get("staff_id")
            if type(sid) is not int or sid <= 0:
                return AuthResult(ok=False, status=403, error_code="session_invalid", resident=True)
            if not _verify_session_cookie_if_present(conn, handler, sid, now_ts):
                return AuthResult(ok=False, status=403, error_code="session_invalid", resident=True)
            if user.get("admin") is not True:
                return AuthResult(ok=False, status=403, error_code="admin_required", resident=True)
            staff_ok, staff_err = _verify_staff_admin(conn, sid)
            if not staff_ok:
                return AuthResult(ok=False, status=403, error_code=staff_err or "admin_required", resident=True)
            if is_write and isinstance(body, dict):
                body_actor = body.get("actor_staff_id", body.get("actor"))
                if body_actor is not None and body_actor != sid:
                    return AuthResult(ok=False, status=403, error_code="actor_mismatch", resident=True)
            actor_staff_id = sid
            is_admin = True
        else:
            if is_write:
                sid, actor_err = _resolve_local_post_actor(handler, body)
                if actor_err is not None or sid is None:
                    return AuthResult(ok=False, status=403, error_code=actor_err or "admin_required", resident=False)
                if not _verify_session_cookie_if_present(conn, handler, sid, now_ts):
                    return AuthResult(ok=False, status=403, error_code="session_invalid", resident=False)
                staff_ok, staff_err = _verify_staff_admin(conn, sid)
                if not staff_ok:
                    return AuthResult(ok=False, status=403, error_code=staff_err or "admin_required", resident=False)
                actor_staff_id = sid
                is_admin = True
            elif user is not None:
                if not isinstance(user, dict) or _has_stale_user_flags(user):
                    return AuthResult(ok=False, status=403, error_code="session_invalid", resident=False)
                sid = user.get("staff_id")
                if sid is not None:
                    if type(sid) is not int or sid <= 0:
                        return AuthResult(ok=False, status=403, error_code="session_invalid", resident=False)
                    if user.get("admin") is False:
                        return AuthResult(ok=False, status=403, error_code="admin_required", resident=False)
                    staff_ok, staff_err = _verify_staff_admin(conn, sid)
                    if not staff_ok:
                        return AuthResult(ok=False, status=403, error_code=staff_err or "admin_required", resident=False)
                    actor_staff_id = sid
                    is_admin = True
                elif user.get("admin") is False:
                    return AuthResult(ok=False, status=403, error_code="admin_required", resident=False)

        snap = settings_snapshot(conn)
        flags = dict(snap["flags"])
        flags["restored_hold"] = bool(snap["restored_hold"])

        if action in ("runs_inspect", "runs_plan", "runs_start"):
            if not flags["benchmark_enabled"]:
                return AuthResult(
                    ok=False, status=403, error_code="benchmark_disabled",
                    root=root, actor_staff_id=actor_staff_id, resident=resident, is_admin=is_admin, flags=flags,
                )
            if flags["restored_hold"]:
                return AuthResult(
                    ok=False, status=409, error_code="audio_restored_hold",
                    root=root, actor_staff_id=actor_staff_id, resident=resident, is_admin=is_admin, flags=flags,
                )
        elif action in ("switch_candidates", "switch_plan", "switch_reserve"):
            if not flags["switch_enabled"]:
                return AuthResult(
                    ok=False, status=403, error_code="switch_disabled",
                    root=root, actor_staff_id=actor_staff_id, resident=resident, is_admin=is_admin, flags=flags,
                )
            if flags["restored_hold"] and action != "switch_candidates":
                return AuthResult(
                    ok=False, status=409, error_code="audio_restored_hold",
                    root=root, actor_staff_id=actor_staff_id, resident=resident, is_admin=is_admin, flags=flags,
                )
        elif action == "switch_restore":
            if flags["restored_hold"]:
                return AuthResult(
                    ok=False, status=409, error_code="audio_restored_hold",
                    root=root, actor_staff_id=actor_staff_id, resident=resident, is_admin=is_admin, flags=flags,
                )

        return AuthResult(
            ok=True,
            status=200,
            error_code=None,
            root=root,
            actor_staff_id=actor_staff_id,
            resident=resident,
            is_admin=is_admin,
            flags=flags,
        )
    except (OSError, sqlite3.Error, ValueError):
        return AuthResult(ok=False, status=503, error_code="storage_unavailable", resident=resident)
    finally:
        if owned_db and conn is not None:
            with suppress(Exception):
                conn.close()


def _read_active_pointer_lightweight(root: Path) -> tuple[dict[str, Any] | None, str]:
    """active.json をハッシュ再走査なしで安全に読む。戻り値は (pointer_or_None, state)。"""
    pointer_path = root / audio_approval.ACTIVE_POINTER_REL
    if not pointer_path.exists() and not pointer_path.is_symlink():
        return None, "missing"
    try:
        pointer = read_private_json(pointer_path, audio_approval.MAX_REPORT_BYTES)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None, "invalid"
    if (
        type(pointer) is not dict
        or pointer.keys() != {"contract", "config_digest", "diarizer_mode", "report_digest", "receipt_digest", "activated_at"}
        or pointer["contract"] != audio_approval.CODE_V2
        or not mcs_util.positive(pointer["activated_at"])
        or any(type(pointer[k]) is not str or not _SHA256_RE.fullmatch(pointer[k])
               for k in ("config_digest", "report_digest", "receipt_digest"))
        or type(pointer["diarizer_mode"]) is not str
        or pointer["diarizer_mode"] not in audio_registry.SUPPORTED_DIARIZER_METHODS
    ):
        return None, "invalid"
    return pointer, "ok"


def _read_switch_state_lightweight(root: Path) -> dict[str, Any]:
    path = root / SWITCH_STATE_REL
    if not path.exists() and not path.is_symlink():
        return {
            "status": "idle",
            "version": 0,
            "operation_id": None,
            "reserved_expires_at": None,
            "recovery_required": False,
        }
    try:
        data = read_private_json(path, 64 * 1024)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return {
            "status": "corrupt",
            "version": 0,
            "operation_id": None,
            "reserved_expires_at": None,
            "recovery_required": True,
        }
    if not isinstance(data, dict):
        return {
            "status": "corrupt",
            "version": 0,
            "operation_id": None,
            "reserved_expires_at": None,
            "recovery_required": True,
        }
    _valid_switch_statuses = {
        "idle", "planned", "reserved", "committing", "committed",
        "cancelled", "expired", "restored", "failed", "recovery_required",
    }
    raw_st = data.get("status")
    safe_status = raw_st if isinstance(raw_st, str) and raw_st in _valid_switch_statuses else "corrupt"
    raw_op = data.get("operation_id")
    safe_op = raw_op if isinstance(raw_op, str) and re.fullmatch(r"[a-zA-Z0-9._-]{8,80}", raw_op) else None
    return {
        "status": safe_status,
        "version": int(data["version"]) if type(data.get("version")) is int and data["version"] >= 0 else 0,
        "operation_id": safe_op,
        "reserved_expires_at": data.get("expires_at") if type(data.get("expires_at")) in (int, float) else None,
        "recovery_required": bool(data.get("recovery_required", False)) or safe_status == "corrupt",
    }


def _scan_runs_recovery(root: Path) -> bool:
    runs_dir = root / RUNS_DIR_REL
    if not runs_dir.is_dir() or runs_dir.is_symlink():
        return False
    try:
        entries = sorted(runs_dir.iterdir())[:64]
    except OSError:
        return False
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir() or not _RUN_ID_RE.fullmatch(entry.name):
            continue
        state_path = entry / "state.json"
        if not state_path.exists() or state_path.is_symlink():
            continue
        try:
            st = read_private_json(state_path, 2 * 1024 * 1024)
        except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
            continue
        if isinstance(st, dict) and st.get("recovery_required") is True:
            return True
    return False


def _queue_and_stage_snapshot(db, *, now_ts: float, installed: bool) -> dict[str, Any]:
    has_audio = _has_table(db, "visit_audio")
    has_transcripts = _has_table(db, "visit_transcripts")
    has_jobs = _has_table(db, "visit_transcript_jobs")

    recording_count = 0
    if has_audio:
        recording_count = int(db.execute(
            "SELECT COUNT(*) FROM visit_audio WHERE state='recording'"
        ).fetchone()[0])

    waiting_count = 0
    running_count = 0
    waiting_samples = 0
    oldest_waiting_at: float | None = None
    last_response_at: float | None = None
    last_success_at: float | None = None
    current_stage = "idle" if installed else "uninstalled"
    running_entity: dict[str, Any] | None = None
    deferred_reason: str | None = None

    if has_transcripts:
        q_row = db.execute(
            "SELECT COUNT(*) AS cnt, MIN(t.created_at) AS oldest, COALESCE(SUM(a.samples), 0) AS total_samples "
            "FROM visit_transcripts t LEFT JOIN visit_audio a ON a.audio_id=t.audio_id "
            "WHERE t.state='queued'"
        ).fetchone()
        waiting_count = int(q_row["cnt"] or 0)
        oldest_waiting_at = float(q_row["oldest"]) if q_row["oldest"] is not None else None
        waiting_samples = int(q_row["total_samples"] or 0)

        r_row = db.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(a.samples), 0) AS total_samples "
            "FROM visit_transcripts t LEFT JOIN visit_audio a ON a.audio_id=t.audio_id "
            "WHERE t.state='running'"
        ).fetchone()
        running_count = int(r_row["cnt"] or 0)
        waiting_samples += int(r_row["total_samples"] or 0)

        ts_row = db.execute(
            "SELECT MAX(updated_at) AS last_any, "
            "MAX(CASE WHEN state IN ('ready','silent') THEN updated_at END) AS last_ok "
            "FROM visit_transcripts"
        ).fetchone()
        if ts_row["last_any"] is not None:
            last_response_at = float(ts_row["last_any"])
        if ts_row["last_ok"] is not None:
            last_success_at = float(ts_row["last_ok"])

    if has_jobs and has_transcripts:
        active_job = db.execute(
            "SELECT j.stage, j.config_digest, j.diarizer_mode, j.updated_at "
            "FROM visit_transcript_jobs j JOIN visit_transcripts t ON t.audio_id=j.audio_id "
            "WHERE t.state='running' ORDER BY j.updated_at DESC LIMIT 1"
        ).fetchone()
        if active_job is not None:
            current_stage = str(active_job["stage"])
            cd = str(active_job["config_digest"])
            running_entity = {
                "state": "running",
                "candidate_id": audio_registry.opaque_candidate_id(cd) if _SHA256_RE.fullmatch(cd) else None,
                "config_digest": cd if _SHA256_RE.fullmatch(cd) else None,
                "diarizer_mode": str(active_job["diarizer_mode"]),
            }
        else:
            def_job = db.execute(
                "SELECT j.deferred_reason, j.updated_at "
                "FROM visit_transcript_jobs j JOIN visit_transcripts t ON t.audio_id=j.audio_id "
                "WHERE t.state='queued' AND j.stage='deferred' AND j.deferred_reason IS NOT NULL "
                "ORDER BY j.updated_at DESC LIMIT 1"
            ).fetchone()
            if def_job is not None:
                raw_reason = str(def_job["deferred_reason"])
                if raw_reason in audio_locks.DEFER_CODES or raw_reason == "audio_release_pending":
                    deferred_reason = raw_reason
                else:
                    deferred_reason = audio_locks.DEFER_UNVERIFIABLE
                if running_count == 0:
                    current_stage = "deferred"
        job_ts = db.execute("SELECT MAX(updated_at) FROM visit_transcript_jobs").fetchone()[0]
        if job_ts is not None:
            last_response_at = max(last_response_at, float(job_ts)) if last_response_at is not None else float(job_ts)
    elif running_count > 0:
        current_stage = "v1_running"

    oldest_age = max(0.0, now_ts - oldest_waiting_at) if (waiting_count > 0 and oldest_waiting_at is not None) else None
    waiting_seconds = round(waiting_samples / float(audio.SAMPLE_RATE), 3) if (has_transcripts and has_audio) else 0.0

    return {
        "current_stage": current_stage,
        "running_entity": running_entity,
        "deferred_reason": deferred_reason,
        "queue": {
            "waiting_count": waiting_count,
            "running_count": running_count,
            "recording_count": recording_count,
            "waiting_audio_seconds": waiting_seconds,
            "oldest_waiting_age_seconds": oldest_age,
        },
        "timestamps": {
            "last_response_at": last_response_at,
            "last_success_at": last_success_at,
        },
    }


def _compute_window_aggregate(db, *, now_ts: float, window_seconds: int, installed: bool) -> dict[str, Any]:
    has_audio = _has_table(db, "visit_audio")
    has_transcripts = _has_table(db, "visit_transcripts")
    has_jobs = _has_table(db, "visit_transcript_jobs")
    has_diar = _has_table(db, "visit_transcript_diarizations")

    if not has_audio or not has_transcripts:
        return {
            "window_seconds": window_seconds,
            "observation_state": "uninstalled" if not installed else "unmeasured",
            "truncated": False,
            "recordings": {
                "total": None,
                "succeeded": None,
                "silent": None,
                "with_gap": None,
                "diarization_failed": None,
                "failed": None,
                "cancelled": None,
                "in_progress": None,
            },
            "attempts": {
                "total_attempts": None,
                "retries": None,
                "deferrals": None,
                "failures": None,
                "cancellations": None,
            },
        }

    cutoff = now_ts - float(window_seconds)
    job_join = (
        "LEFT JOIN visit_transcript_jobs j ON j.audio_id = a.audio_id "
        if has_jobs
        else ""
    )
    job_cols = (
        "j.attempt AS j_attempt, j.failure_count AS j_failure_count, "
        "j.defer_count AS j_defer_count, j.diarization_state AS j_diar_state, "
        "j.has_gap AS j_has_gap, j.updated_at AS j_updated_at"
        if has_jobs
        else "NULL AS j_attempt, NULL AS j_failure_count, NULL AS j_defer_count, "
             "NULL AS j_diar_state, NULL AS j_has_gap, NULL AS j_updated_at"
    )
    # 話者分離は版ごとに行が増えるので、現行の文字版の最新1行だけを結合する。
    diar_join = (
        "LEFT JOIN visit_transcript_diarizations d ON d.diarization_id = "
        "(SELECT x.diarization_id FROM visit_transcript_diarizations x WHERE x.audio_id = a.audio_id "
        "AND x.transcript_version = t.version ORDER BY x.diarization_version DESC LIMIT 1) "
        if has_diar
        else ""
    )
    diar_col = "d.state AS d_state" if has_diar else "NULL AS d_state"

    rows = db.execute(
        f"SELECT a.audio_id, a.state AS a_state, a.has_gap AS a_has_gap, "
        f"a.deleted_reason AS a_deleted_reason, a.updated_at AS a_updated_at, "
        f"t.state AS t_state, t.updated_at AS t_updated_at, "
        f"{job_cols}, {diar_col} "
        f"FROM visit_audio a "
        f"LEFT JOIN visit_transcripts t ON t.audio_id = a.audio_id "
        f"{job_join}{diar_join}"
        f"WHERE COALESCE(j_updated_at, t.updated_at, a.updated_at) >= ? "
        f"ORDER BY COALESCE(j_updated_at, t.updated_at, a.updated_at) DESC, a.audio_id DESC "
        f"LIMIT ?",
        (cutoff, AGGREGATE_ROW_LIMIT + 1),
    ).fetchall()

    truncated = len(rows) > AGGREGATE_ROW_LIMIT
    rows = rows[:AGGREGATE_ROW_LIMIT]

    rec = {
        "total": 0,
        "succeeded": 0,
        "silent": 0,
        "with_gap": 0,
        "diarization_failed": 0,
        "failed": 0,
        "cancelled": 0,
        "in_progress": 0,
    }
    att = {
        "total_attempts": 0,
        "retries": 0,
        "deferrals": 0,
        "failures": 0,
        "cancellations": 0,
    }

    for row in rows:
        rec["total"] += 1
        a_state = row["a_state"]
        t_state = row["t_state"]
        a_deleted_reason = row["a_deleted_reason"]
        j_diar = row["j_diar_state"]
        d_state = row["d_state"]

        if t_state == "ready":
            rec["succeeded"] += 1
        elif t_state == "silent":
            rec["silent"] += 1
        elif t_state == "failed":
            rec["failed"] += 1
        elif t_state in ("queued", "running") or a_state == "recording":
            rec["in_progress"] += 1

        if bool(row["a_has_gap"]) or bool(row["j_has_gap"]) or a_state == "interrupted":
            rec["with_gap"] += 1

        if j_diar == "failed" or (j_diar is None and d_state == "failed"):
            rec["diarization_failed"] += 1

        is_cancelled = (
            (a_state == "deleted" and a_deleted_reason in ("revoked", "refused"))
            or t_state == "offsite_excluded"
        )
        if is_cancelled:
            rec["cancelled"] += 1
            att["cancellations"] += 1

        j_attempt = row["j_attempt"]
        if j_attempt is not None:
            attempts_n = max(1, int(j_attempt))
            att["total_attempts"] += attempts_n
            att["retries"] += max(0, attempts_n - 1)
            att["deferrals"] += max(0, int(row["j_defer_count"] or 0))
            att["failures"] += max(0, int(row["j_failure_count"] or 0))
        elif t_state is not None:
            att["total_attempts"] += 1
            if t_state == "failed":
                att["failures"] += 1

    obs_state = "uninstalled" if (not installed and rec["total"] == 0) else "measured"
    return {
        "window_seconds": window_seconds,
        "observation_state": obs_state,
        "truncated": truncated,
        "recordings": rec,
        "attempts": att,
    }


def _cached_aggregates(
    db,
    *,
    cache_key: tuple[str, str] | None,
    now_ts: float,
    installed: bool,
) -> dict[str, Any]:
    mono = time.monotonic()
    if cache_key is not None:
        with _AGG_CACHE_LOCK:
            cached = _AGG_CACHE.get(cache_key)
            if (
                cached is not None
                and cached["installed"] == installed
                and (mono - cached["stored_mono"]) < AGGREGATE_CACHE_TTL_S
                and abs(now_ts - cached["now_ts"]) < AGGREGATE_CACHE_TTL_S
            ):
                return {
                    "24h": dict(cached["data"]["24h"]),
                    "7d": dict(cached["data"]["7d"]),
                }

    computed = {
        "24h": _compute_window_aggregate(db, now_ts=now_ts, window_seconds=86400, installed=installed),
        "7d": _compute_window_aggregate(db, now_ts=now_ts, window_seconds=7 * 86400, installed=installed),
    }

    if cache_key is not None:
        with _AGG_CACHE_LOCK:
            if len(_AGG_CACHE) >= AGGREGATE_CACHE_MAX_ENTRIES and cache_key not in _AGG_CACHE:
                oldest_key = min(_AGG_CACHE, key=lambda k: _AGG_CACHE[k]["stored_mono"])
                del _AGG_CACHE[oldest_key]
            _AGG_CACHE[cache_key] = {
                "stored_mono": mono,
                "now_ts": now_ts,
                "installed": installed,
                "data": computed,
            }
    return computed


def _observe_host_resources(
    resource_observer: Callable[[], Any] | None,
    *,
    now_mono: float,
) -> dict[str, Any]:
    """ホスト資源を安全に観測する。未測定は None のまま保持し 0 に丸めない。"""
    raw = None
    try:
        raw = audio_locks.observe_resources() if resource_observer is None else resource_observer()
    except Exception:  # noqa: BLE001 -- 観測不能は unmeasured として扱う
        raw = None

    pressure: int | None = None
    headroom: int | None = None
    swap: int | None = None
    observed_at: float | None = None
    age_s: float | None = None

    if isinstance(raw, audio_locks.ResourceSnapshot):
        pressure = raw.pressure if (type(raw.pressure) is int and raw.pressure in (1, 2, 4)) else None
        headroom = raw.headroom_bytes if (type(raw.headroom_bytes) is int and raw.headroom_bytes >= 0) else None
        swap = raw.swap_bytes if (type(raw.swap_bytes) is int and raw.swap_bytes >= 0) else None
        if isinstance(raw.observed_at, (int, float)) and not isinstance(raw.observed_at, bool) and math.isfinite(raw.observed_at):
            observed_at = float(raw.observed_at)
            age_s = max(0.0, now_mono - observed_at)
    elif isinstance(raw, dict):
        p = raw.get("pressure")
        h = raw.get("headroom_bytes")
        s = raw.get("swap_bytes")
        pressure = p if (type(p) is int and p in (1, 2, 4)) else None
        headroom = h if (type(h) is int and h >= 0) else None
        swap = s if (type(s) is int and s >= 0) else None
        raw_age = raw.get("age_seconds")
        if isinstance(raw_age, (int, float)) and not isinstance(raw_age, bool) and math.isfinite(raw_age) and raw_age >= 0:
            age_s = float(raw_age)
        elif isinstance(raw.get("observed_at"), (int, float)) and math.isfinite(raw["observed_at"]):
            observed_at = float(raw["observed_at"])
            age_s = max(0.0, now_mono - observed_at)

    if pressure is None and headroom is None and swap is None:
        state = "unmeasured"
    elif age_s is not None and age_s > RESOURCE_STALE_SECONDS:
        state = "stale"
    elif pressure is None or headroom is None or swap is None:
        state = "partial"
    else:
        state = "measured"

    return {
        "state": state,
        "pressure": pressure,
        "headroom_bytes": headroom,
        "swap_bytes": swap,
        "age_seconds": round(age_s, 3) if age_s is not None else None,
    }


def _next_action_code(
    *,
    installation_state: str,
    restored_hold: bool,
    switch_recovery: bool,
    run_recovery: bool,
    deferred_reason: str | None,
    resources_state: str,
) -> str:
    if restored_hold:
        return "release_restored_hold"
    if switch_recovery:
        return "run_switch_restore"
    if run_recovery:
        return "reconcile_benchmark_run"
    if installation_state == "uninstalled":
        return "install_audio_model"
    if installation_state == "broken":
        return "repair_audio_registry"
    if deferred_reason is not None:
        spec = audio_locks.DEFER_RESOLUTIONS.get(deferred_reason)
        if spec is not None:
            return spec["resolution"]
        if deferred_reason == "audio_release_pending":
            return "wait_audio_release"
        return "verify_host_state"
    if resources_state == "stale":
        return "refresh_host_observation"
    if resources_state == "unmeasured":
        return "verify_host_state"
    return "none"


def latest_approval(
    root: Path,
    *,
    config_digest: str,
    diarizer_mode: str,
    criteria_path: Path | None = None,
    now: float | None = None,
) -> audio_approval.ApprovalCheck | None:
    """受領済み承認を新しい順に照合し、有効な結果を返す。無ければ最初の不合格、受領記録が無ければ None。"""
    failure: audio_approval.ApprovalCheck | None = None
    for rec in audio_pipeline._iter_receipts(root):
        if rec["config_digest"] != config_digest or rec["diarizer_mode"] != diarizer_mode:
            continue
        checked = audio_approval.check_v2_readiness(
            root,
            config_digest=config_digest,
            diarizer_mode=diarizer_mode,
            report_digest=rec["report"],
            criteria_path=criteria_path,
            now=now,
        )
        if checked.ready:
            return checked
        failure = failure or checked
    return failure


def switch_candidates(root: Path, *, now_ts: float, criteria_path: Path | None = None) -> list[dict[str, Any]]:
    """構成切替で選ぶ登録候補と承認状態を返す。比較は起動せず、モデル本体も照合し直さない。"""
    out = []
    for cand in audio_registry.discover(root).candidates:
        checked = latest_approval(
            root,
            config_digest=cand.config_digest,
            diarizer_mode=str(cand.diarizer.get("method")),
            criteria_path=criteria_path,
            now=now_ts,
        )
        if checked is not None and checked.ready:
            state = "approved"
        elif checked is not None and checked.state == "expired":
            state = "expired"
        else:
            state = "unapproved"
        out.append({**cand.public(), "approval_state": state})
    return out


def build_status_payload(
    root: Path | str,
    db,
    *,
    now: float | None = None,
    now_mono: float | None = None,
    resource_observer: Callable[[], Any] | None = None,
    cache_key: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """音声運用状態ペイロードを軽量読取のみで構築する（モデル起動・全ハッシュ走査・音声読込なし）。"""
    root_path = Path(root)
    now_ts = time.time() if now is None else float(now)
    mono_ts = time.monotonic() if now_mono is None else float(now_mono)

    snap = settings_snapshot(db)
    # 軽量発見のみ（verify_hashes=False）。GET で全モデルハッシュ走査や外部通信をしない。
    discovery = audio_registry.discover(root_path)
    pointer, pointer_state = _read_active_pointer_lightweight(root_path)

    installed = bool(discovery.registry_present or discovery.v1_present or pointer is not None)
    if discovery.registry_broken or pointer_state == "invalid":
        installation_state = "broken"
    elif not installed:
        installation_state = "uninstalled"
    else:
        installation_state = "installed"

    selected_cand = discovery.by_digest(pointer["config_digest"]) if (pointer and discovery.registry_present) else None
    if pointer is not None:
        selected_config: dict[str, Any] = {
            "state": "configured",
            "candidate_id": audio_registry.opaque_candidate_id(pointer["config_digest"]),
            "config_digest": pointer["config_digest"],
            "diarizer_mode": pointer["diarizer_mode"],
            "display_name": selected_cand.display_name if selected_cand is not None else None,
            "report_digest": pointer["report_digest"],
            "activated_at": int(pointer["activated_at"]),
            "v1_present": discovery.v1_present,
            "registry_present": discovery.registry_present,
            "registry_broken": discovery.registry_broken,
        }
    else:
        selected_config = {
            "state": "invalid" if pointer_state == "invalid" else ("uninstalled" if not installed else "unselected"),
            "candidate_id": None,
            "config_digest": None,
            "diarizer_mode": None,
            "display_name": None,
            "report_digest": None,
            "activated_at": None,
            "v1_present": discovery.v1_present,
            "registry_present": discovery.registry_present,
            "registry_broken": discovery.registry_broken,
        }

    queue_info = _queue_and_stage_snapshot(db, now_ts=now_ts, installed=installed)
    switch_info = _read_switch_state_lightweight(root_path)
    run_recovery = _scan_runs_recovery(root_path)
    resources = _observe_host_resources(resource_observer, now_mono=mono_ts)

    running_entity = queue_info["running_entity"]
    if running_entity is not None:
        loaded_entity = {
            **running_entity,
            "matches_selected": (
                running_entity["config_digest"] == selected_config["config_digest"]
                if selected_config["config_digest"] is not None
                else None
            ),
        }
    elif installation_state == "uninstalled":
        loaded_entity = {
            "state": "uninstalled",
            "candidate_id": None,
            "config_digest": None,
            "diarizer_mode": None,
            "matches_selected": None,
        }
    else:
        loaded_entity = {
            "state": "idle",
            "candidate_id": selected_config["candidate_id"],
            "config_digest": selected_config["config_digest"],
            "diarizer_mode": selected_config["diarizer_mode"],
            "matches_selected": True if selected_config["config_digest"] is not None else None,
        }

    deferred_reason = queue_info["deferred_reason"]
    if deferred_reason is None and snap["restored_hold"]:
        deferred_reason = "audio_restored_hold"

    recovery_required = bool(switch_info["recovery_required"] or run_recovery or snap["restored_hold"])
    if installation_state == "uninstalled":
        obs_state = "uninstalled"
    elif resources["state"] == "stale":
        obs_state = "stale"
    elif resources["state"] == "unmeasured":
        obs_state = "unmeasured"
    else:
        obs_state = "fresh"

    next_action = _next_action_code(
        installation_state=installation_state,
        restored_hold=bool(snap["restored_hold"]),
        switch_recovery=bool(switch_info["recovery_required"]),
        run_recovery=run_recovery,
        deferred_reason=deferred_reason,
        resources_state=resources["state"],
    )

    aggregates = _cached_aggregates(
        db,
        cache_key=cache_key,
        now_ts=now_ts,
        installed=installed,
    )

    return {
        "at": now_ts,
        "settings_version": snap["version"],
        "settings_digest": snap["digest"],
        "flags": snap["flags"],
        "selected_config": selected_config,
        "loaded_entity": loaded_entity,
        "current_stage": queue_info["current_stage"],
        "queue": queue_info["queue"],
        "timestamps": queue_info["timestamps"],
        "health": {
            "installation_state": installation_state,
            "observation_state": obs_state,
            "deferred_reason": deferred_reason,
            "next_action_code": next_action,
            "recovery_required": recovery_required,
            "restored_hold": bool(snap["restored_hold"]),
            "resources": resources,
        },
        "switch": switch_info,
        "aggregates": aggregates,
    }


def status(
    handler,
    query: str = "",
    *,
    now: float | None = None,
    resource_observer: Callable[[], Any] | None = None,
) -> None:
    """GET api/ops/audio.status ハンドラ。認証・事業所照合・監査の上で集計状態のみを返す。"""
    if query:
        handler._error(400, "bad_request")
        return
    auth = authorize(handler, "status", now=now)
    if not auth.ok or auth.root is None:
        handler._error(auth.status, auth.error_code or "forbidden")
        return
    if handler.server.tailnet_host and not handler._audit("view", "audio_status", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    try:
        cache_key = (str(auth.root.resolve()), str(Path(handler.server.homecare).resolve()))
        with closing(store.connect_readonly(handler.server.homecare)) as db:
            payload = build_status_payload(
                auth.root,
                db,
                now=now,
                resource_observer=resource_observer,
                cache_key=cache_key,
            )
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "storage_unavailable")
        return
    handler._json(200, payload)
