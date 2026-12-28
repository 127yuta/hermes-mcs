"""訪問録音の固定合成モデル比較 API（inspect/plan/start/cancel/照会）を提供する。"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import closing, suppress
import fcntl
import hashlib
import math
import os
from pathlib import Path
import platform as _platform
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any

import error_codes
import homecare_audio_locks as audio_locks
import homecare_audio_registry as audio_registry
import homecare_store as store
import llm_operation
import local_chat_audio_ops as ops
import mcs_util
import safe_io

SCHEMA_VERSION = 1
CORPUS_KIND = "diarization_diagnostic"
DIAGNOSTIC_ONLY = True
APPROVAL_ELIGIBLE = False

RUNS_DIR_REL = Path("data/homecare_audio_runs")
PLAN_FILENAME = "plan.json"
STATE_FILENAME = "state.json"
SUMMARY_FILENAME = "summary.json"
META_FILENAME = "ops_meta.json"
LOCK_FILENAME = "run.lock"
CANCEL_FILENAME = "cancel"
WORK_DIRNAME = "work"

DEFAULT_WARM_REPEATS = 3
MAX_WARM_REPEATS = 10
MAX_CANDIDATES = 32
DEFAULT_MIN_FREE_BYTES = 512 * 1024 * 1024
MAX_DURATION_SECONDS = 3600
MAX_PLAN_BYTES = 256 * 1024
MAX_STATE_BYTES = 2 * 1024 * 1024
MAX_SUMMARY_BYTES = 4 * 1024 * 1024
MAX_META_BYTES = 64 * 1024
HISTORY_LIMIT = 20

STAGE_GROUP_ORDER: dict[str, int] = {
    "diarization_none": 10,
    "diarization_pyannote_community_1": 20,
    "diarization_fluidaudio_standard": 30,
    "diarization_fluidaudio_short_turn": 40,
    "asr_swap": 50,
    "full_combination": 60,
}

_NON_TERMINAL_PHASES = frozenset({
    "synthesizing", "baseline_asr", "running", "recovering", "publishing",
})

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "evaluation" / "compare_audio_backends.py"
_CORPUS_PATH = Path(__file__).resolve().parents[3] / "evaluation" / "homecare_visit_audio_diarization_cases.json"

_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_OPAQUE_CANDIDATE_RE = re.compile(r"^a-[0-9a-f]{20}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,63}$")
_URL_SCHEME_RE = re.compile(r"(?:https?|ftp|ssh|file)://", re.IGNORECASE)
_PATH_SEP_RE = re.compile(r"[/\\]")

_FORBIDDEN_INPUT_KEYS = frozenset({
    "audio_path", "audio_file", "wav_path", "wav_file", "pcm_path", "pcm_file",
    "input_path", "input_file", "file_path", "source_path", "media_path",
    "corpus_path", "custom_audio", "external_audio",
    "command", "cmd", "argv", "shell", "exec",
    "url", "download_url", "endpoint", "repo_url", "hf_url",
    "token", "secret", "api_key",
})

_VALID_PHASES = frozenset({
    "planned", "synthesizing", "baseline_asr", "running", "recovering", "publishing", "finished",
})
_VALID_OUTCOMES = frozenset({
    "completed", "partial_failed", "failed", "cancelled", "deferred",
    "aborted", "interrupted", "summary_write_failed", "unexecuted",
})
_VALID_CAND_STATUSES = frozenset({
    "pending", "running", "completed", "failed", "excluded",
    "cancelled", "deferred", "aborted", "interrupted",
})

_ALLOWED_ACTION_KEYS: dict[str, frozenset[str]] = {
    "inspect": frozenset({"action", "actor", "actor_staff_id"}),
    "plan": frozenset({
        "action", "candidates", "mode", "warm_repeats",
        "target_duration_seconds", "repeat_for_duration", "device_profile",
        "actor", "actor_staff_id",
    }),
    "start": frozenset({"action", "run_id", "plan_digest", "actor", "actor_staff_id"}),
    "cancel": frozenset({"action", "run_id", "actor", "actor_staff_id"}),
}

_START_LOCK = threading.Lock()
_CHILDREN_LOCK = threading.Lock()
_ACTIVE_CHILDREN: dict[str, dict[str, Any]] = {}


class AudioRunError(RuntimeError):
    """固定エラーコード付きの比較実行エラー（絶対パス・本文・秘密値非含有）。"""

    def __init__(self, code: str, *, status: int = 409, extra: dict[str, Any] | None = None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.extra = dict(extra) if extra else {}


def _safe_error_code(raw: Any, default: str = "audio_stage_failed") -> str:
    if isinstance(raw, str) and raw in error_codes.KNOWN_ERROR_CODES:
        return raw
    return default


def _validate_run_id(run_id: Any) -> str:
    if (
        type(run_id) is not str
        or not _RUN_ID_RE.fullmatch(run_id)
        or ".." in run_id
        or run_id in (".", "..")
    ):
        raise ValueError("invalid_fields")
    return run_id


def _run_dir(root: Path, run_id: str) -> Path:
    valid_id = _validate_run_id(run_id)
    cur = root
    if cur.is_symlink():
        raise ValueError("symlink_rejected")
    for part in ("data", "homecare_audio_runs", valid_id):
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("symlink_rejected")
    return cur


def _is_run_lock_held(run_dir: Path) -> bool:
    lock_path = run_dir / LOCK_FILENAME
    if not lock_path.exists() or lock_path.is_symlink():
        return False
    try:
        fd = safe_io.open_lock_file(str(lock_path))
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        with suppress(OSError):
            os.close(fd)


def _is_audio_host_lock_busy(root: Path) -> bool:
    lock_path = root / "data" / audio_locks.AUDIO_HOST_LOCK_NAME
    if not lock_path.exists() or lock_path.is_symlink():
        return False
    try:
        fd = safe_io.open_lock_file(str(lock_path))
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        with suppress(OSError):
            os.close(fd)


def _child_alive(root_key: str, run_id: str) -> bool:
    with _CHILDREN_LOCK:
        entry = _ACTIVE_CHILDREN.get(root_key)
        if not entry or entry.get("run_id") != run_id:
            return False
        proc = entry.get("process")
        if proc is None:
            return False
        return proc.poll() is None


def _any_child_alive(root_key: str, *, exclude_run_id: str | None = None) -> str | None:
    with _CHILDREN_LOCK:
        entry = _ACTIVE_CHILDREN.get(root_key)
        if not entry:
            return None
        rid = entry.get("run_id")
        proc = entry.get("process")
        if proc is not None and proc.poll() is None and rid != exclude_run_id:
            return str(rid)
        return None


def _fixed_corpus_scope() -> dict[str, Any]:
    """所有者承認済みの固定合成試験範囲の識別情報のみを返す（絶対パス・本文なし）。"""
    corpus_sha: str | None = None
    available = False
    try:
        if _CORPUS_PATH.is_file() and not _CORPUS_PATH.is_symlink():
            raw = _CORPUS_PATH.read_bytes()
            corpus_sha = hashlib.sha256(raw).hexdigest()
            available = True
    except OSError:
        available = False
    return {
        "corpus_kind": CORPUS_KIND,
        "corpus_sha256": corpus_sha,
        "available": available,
        "synthetic_only": True,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "diagnostic_only": DIAGNOSTIC_ONLY,
    }


def _default_device_profile() -> dict[str, Any]:
    return {
        "arch": (_platform.machine() or "arm64")[:32],
        "os": (sys.platform or "darwin")[:32],
    }


def _sanitize_device_profile(raw: Any) -> dict[str, Any] | str:
    if raw is None:
        return _default_device_profile()
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned or len(cleaned) > 64 or _URL_SCHEME_RE.search(cleaned) or _PATH_SEP_RE.search(cleaned):
            raise ValueError("bad_plan")
        return cleaned
    if type(raw) is not dict or not raw or len(raw) > 16:
        raise ValueError("bad_plan")
    out: dict[str, Any] = {}
    for k, v in sorted(raw.items()):
        if type(k) is not str or not _TOKEN_RE.fullmatch(k):
            raise ValueError("bad_plan")
        if type(v) not in (int, float, bool, str):
            raise ValueError("bad_plan")
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError("bad_plan")
        if isinstance(v, str):
            cleaned = v.strip()
            if not cleaned or len(cleaned) > 64 or _URL_SCHEME_RE.search(cleaned) or _PATH_SEP_RE.search(cleaned):
                raise ValueError("bad_plan")
            out[k] = cleaned
        else:
            out[k] = v
    return out


def _contains_forbidden_keys(obj: Any) -> bool:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str) or k.lower() in _FORBIDDEN_INPUT_KEYS:
                return True
            if _contains_forbidden_keys(v):
                return True
    elif isinstance(obj, list):
        return any(_contains_forbidden_keys(item) for item in obj)
    elif isinstance(obj, str):
        if "\x00" in obj or _URL_SCHEME_RE.search(obj):
            return True
    return False


def _sanitize_label(raw: Any, max_len: int = 80) -> str:
    if type(raw) is not str:
        return ""
    cleaned = " ".join(raw.strip().split())
    if not cleaned or _URL_SCHEME_RE.search(cleaned) or _PATH_SEP_RE.search(cleaned):
        return ""
    return cleaned[:max_len]


def _read_meta(run_dir: Path) -> dict[str, Any] | None:
    meta_path = run_dir / META_FILENAME
    if not meta_path.exists() and not meta_path.is_symlink():
        return None
    try:
        data = ops.read_private_json(meta_path, MAX_META_BYTES)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _read_plan_file(run_dir: Path) -> dict[str, Any] | None:
    plan_path = run_dir / PLAN_FILENAME
    if not plan_path.exists() and not plan_path.is_symlink():
        return None
    try:
        data = ops.read_private_json(plan_path, MAX_PLAN_BYTES)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _read_state_file(run_dir: Path) -> dict[str, Any] | None:
    state_path = run_dir / STATE_FILENAME
    if not state_path.exists() and not state_path.is_symlink():
        return None
    try:
        data = ops.read_private_json(state_path, MAX_STATE_BYTES)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _read_summary_file(run_dir: Path) -> dict[str, Any] | None:
    summary_path = run_dir / SUMMARY_FILENAME
    if not summary_path.exists() and not summary_path.is_symlink():
        return None
    try:
        data = ops.read_private_json(summary_path, MAX_SUMMARY_BYTES)
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _recompute_plan_digest(plan_doc: dict[str, Any]) -> str | None:
    required = (
        "schema_version", "corpus_kind", "chunking_version", "merge_version",
        "device_profile", "warm_repeats", "min_free_bytes", "voice_spec",
        "baseline_asr", "candidates", "target_duration_seconds",
        "repeat_for_duration", "diagnostic_only", "approval_eligible",
    )
    if any(k not in plan_doc for k in required):
        return None
    core_payload = {k: plan_doc[k] for k in required}
    return mcs_util.payload_hash(core_payload)


def _public_state_view(
    run_id: str,
    state: dict[str, Any] | None,
    meta: dict[str, Any] | None,
    *,
    alive: bool,
    cancel_requested: bool,
) -> dict[str, Any]:
    """画面・履歴向けの安全な状態射影（本文・作業領域情報・絶対パス・秘密値を一切含めない）。"""
    if state is None:
        return {
            "run_id": run_id,
            "diagnostic_only": DIAGNOSTIC_ONLY,
            "approval_eligible": APPROVAL_ELIGIBLE,
            "phase": "planned",
            "outcome": None,
            "succeeded": False,
            "error_code": None,
            "plan_digest": meta.get("plan_digest") if isinstance(meta, dict) else None,
            "settings_digest": meta.get("settings_digest") if isinstance(meta, dict) else None,
            "created_at": meta.get("created_at") if isinstance(meta, dict) else None,
            "started_at": meta.get("started_at") if isinstance(meta, dict) else None,
            "updated_at": meta.get("updated_at") if isinstance(meta, dict) else None,
            "finished_at": None,
            "alive": alive,
            "cancel_requested": cancel_requested,
            "interrupted": False,
            "recovery_verified": False,
            "recovery_required": False,
            "summary_saved": False,
            "progress": None,
            "candidates": [],
        }

    raw_cands = state.get("candidates") if isinstance(state.get("candidates"), list) else []
    safe_cands = []
    for item in raw_cands:
        if not isinstance(item, dict):
            continue
        cid = item.get("candidate_id")
        if type(cid) is not str or not _TOKEN_RE.fullmatch(cid):
            continue
        safe_cands.append({
            "position": item.get("position") if type(item.get("position")) is int else None,
            "candidate_id": cid,
            "display_name": _sanitize_label(item.get("display_name", cid)) or cid,
            "stage_group": item.get("stage_group") if item.get("stage_group") in STAGE_GROUP_ORDER else None,
            "candidate_id": (
                item.get("candidate_id")
                if isinstance(item.get("candidate_id"), str) and _TOKEN_RE.fullmatch(item["candidate_id"])
                else None
            ),
            "mode": item.get("mode") if item.get("mode") in ("diarization_stage", "end_to_end") else None,
            "config_digest": item.get("config_digest") if (
                type(item.get("config_digest")) is str and _SHA256_RE.fullmatch(item["config_digest"])
            ) else None,
            "status": item.get("status") if (
                isinstance(item.get("status"), str) and item["status"] in _VALID_CAND_STATUSES
            ) else None,
            "excluded_reason": _safe_error_code(item.get("excluded_reason")) if item.get("excluded_reason") else None,
            "error_code": _safe_error_code(item.get("error_code")) if item.get("error_code") else None,
            "completed_trials": int(item.get("completed_trials", 0)) if type(item.get("completed_trials")) is int else 0,
            "planned_trials": int(item.get("planned_trials", 0)) if type(item.get("planned_trials")) is int else 0,
        })

    raw_prog = state.get("progress") if isinstance(state.get("progress"), dict) else {}
    safe_prog = {}
    for key in (
        "current_position", "total_candidates", "current_candidate_id",
        "current_mode", "current_stage", "current_trial_kind",
        "current_repeat_index", "completed_candidates", "excluded_candidates",
        "failed_candidates", "completed_trials", "planned_trials",
    ):
        if key not in raw_prog:
            continue
        val = raw_prog[key]
        if val is None or type(val) in (int, bool):
            safe_prog[key] = val
        elif isinstance(val, str) and _TOKEN_RE.fullmatch(val):
            safe_prog[key] = val

    return {
        "run_id": run_id,
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "phase": state.get("phase") if (
            isinstance(state.get("phase"), str) and state["phase"] in _VALID_PHASES
        ) else None,
        "outcome": state.get("outcome") if (
            isinstance(state.get("outcome"), str) and state["outcome"] in _VALID_OUTCOMES
        ) else None,
        "succeeded": bool(state.get("succeeded", False)),
        "error_code": _safe_error_code(state.get("error_code")) if state.get("error_code") else None,
        "plan_digest": state.get("plan_digest") if (
            type(state.get("plan_digest")) is str and _SHA256_RE.fullmatch(state["plan_digest"])
        ) else None,
        "settings_digest": state.get("settings_digest") if (
            type(state.get("settings_digest")) is str and _SHA256_RE.fullmatch(state["settings_digest"])
        ) else None,
        "created_at": state.get("created_at") if type(state.get("created_at")) in (int, float) else None,
        "started_at": state.get("started_at") if type(state.get("started_at")) in (int, float) else None,
        "updated_at": state.get("updated_at") if type(state.get("updated_at")) in (int, float) else None,
        "finished_at": state.get("finished_at") if type(state.get("finished_at")) in (int, float) else None,
        "alive": alive,
        "cancel_requested": bool(state.get("cancel_requested", False) or cancel_requested),
        "interrupted": bool(state.get("interrupted", False)),
        "recovery_verified": bool(state.get("recovery_verified", False)),
        "recovery_required": bool(state.get("recovery_required", False)),
        "summary_saved": bool(state.get("summary_saved", False)),
        "summary_sha256": state.get("summary_sha256") if (
            type(state.get("summary_sha256")) is str and _SHA256_RE.fullmatch(state["summary_sha256"])
        ) else None,
        "progress": safe_prog,
        "candidates": safe_cands,
    }


def _public_summary_view(summary: dict[str, Any] | None) -> dict[str, Any] | None:
    """summary.json から本文・作業領域・パスを排除した数値・コード要約だけを射影する。"""
    if not isinstance(summary, dict):
        return None
    raw_cands = summary.get("candidates") if isinstance(summary.get("candidates"), list) else []
    safe_cands = []
    for item in raw_cands:
        if not isinstance(item, dict):
            continue
        axis = item.get("comparison_axis") if isinstance(item.get("comparison_axis"), dict) else {}
        cid = axis.get("candidate_id")
        if type(cid) is not str or not _TOKEN_RE.fullmatch(cid):
            continue
        warm = item.get("warm_repeats") if isinstance(item.get("warm_repeats"), dict) else {}
        warm_rtf = warm.get("real_rtf") if isinstance(warm.get("real_rtf"), dict) else {}
        warm_elapsed = warm.get("elapsed_seconds") if isinstance(warm.get("elapsed_seconds"), dict) else {}
        score = item.get("representative_score") if isinstance(item.get("representative_score"), dict) else None
        safe_score = None
        if score is not None:
            der = score.get("der") if isinstance(score.get("der"), dict) else {}
            t_cer = score.get("text_cer") if isinstance(score.get("text_cer"), dict) else {}
            cp_cer = score.get("cp_cer") if isinstance(score.get("cp_cer"), dict) else {}
            crit = score.get("critical_terms") if isinstance(score.get("critical_terms"), dict) else {}
            safe_score = {
                "der": der.get("der") if type(der.get("der")) in (int, float) else None,
                "text_cer": t_cer.get("cer") if type(t_cer.get("cer")) in (int, float) else None,
                "cp_cer": cp_cer.get("cer") if type(cp_cer.get("cer")) in (int, float) else None,
                "critical_misattribution_rate": (
                    crit.get("misattribution_rate")
                    if type(crit.get("misattribution_rate")) in (int, float)
                    else None
                ),
            }
        safe_cands.append({
            "position": item.get("position") if type(item.get("position")) is int else None,
            "candidate_id": cid,
            "display_name": _sanitize_label(axis.get("display_name", cid)) or cid,
            "mode": axis.get("mode") if axis.get("mode") in ("diarization_stage", "end_to_end") else None,
            "stage_group": axis.get("stage_group") if axis.get("stage_group") in STAGE_GROUP_ORDER else None,
            "config_digest": axis.get("config_digest") if (
                type(axis.get("config_digest")) is str and _SHA256_RE.fullmatch(axis["config_digest"])
            ) else None,
            "status": item.get("status") if isinstance(item.get("status"), str) else None,
            "excluded_reason": _safe_error_code(item.get("excluded_reason")) if item.get("excluded_reason") else None,
            "error_code": _safe_error_code(item.get("error_code")) if item.get("error_code") else None,
            "warm_completed_count": warm.get("completed_count") if type(warm.get("completed_count")) is int else 0,
            "warm_planned_count": warm.get("planned_count") if type(warm.get("planned_count")) is int else 0,
            "warm_real_rtf_median": warm_rtf.get("median") if type(warm_rtf.get("median")) in (int, float) else None,
            "warm_elapsed_median": (
                warm_elapsed.get("median") if type(warm_elapsed.get("median")) in (int, float) else None
            ),
            "representative_score": safe_score,
        })
    return {
        "run_id": summary.get("run_id") if isinstance(summary.get("run_id"), str) else None,
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "plan_digest": summary.get("plan_digest") if (
            type(summary.get("plan_digest")) is str and _SHA256_RE.fullmatch(summary["plan_digest"])
        ) else None,
        "recorded_at": summary.get("recorded_at") if type(summary.get("recorded_at")) in (int, float) else None,
        "outcome": summary.get("outcome") if isinstance(summary.get("outcome"), str) else None,
        "recovery_verified": bool(summary.get("recovery_verified", False)),
        "candidates": safe_cands,
    }


def _scan_office_runs(root: Path, office_fp: str) -> list[dict[str, Any]]:
    runs_dir = root / RUNS_DIR_REL
    if not runs_dir.is_dir() or runs_dir.is_symlink():
        return []
    root_key = str(root.resolve())
    items: list[dict[str, Any]] = []
    try:
        entries = sorted(runs_dir.iterdir())
    except OSError:
        return []
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir() or not _RUN_ID_RE.fullmatch(entry.name):
            continue
        run_id = entry.name
        meta = _read_meta(entry)
        state = _read_state_file(entry)
        # 事業所メタ情報欠落または不一致の実行は公開しない（他事業所・不明履歴の混入防止）。
        if meta is None or meta.get("office_fingerprint") != office_fp:
            continue
        alive = _is_run_lock_held(entry) or _child_alive(root_key, run_id)
        cancel_marker = (entry / CANCEL_FILENAME).exists() and not (entry / CANCEL_FILENAME).is_symlink()
        pub = _public_state_view(run_id, state, meta, alive=alive, cancel_requested=cancel_marker)
        items.append({
            "run_id": run_id,
            "dir": entry,
            "meta": meta,
            "state": state,
            "public": pub,
            "alive": alive,
            "cancel_marker": cancel_marker,
        })
    items.sort(
        key=lambda row: (
            bool(row["alive"]),
            bool(row["public"].get("recovery_required")),
            float(row["public"].get("updated_at") or row["public"].get("created_at") or 0.0),
            row["run_id"],
        ),
        reverse=True,
    )
    return items


def _scan_any_busy_or_recovery(root: Path, *, exclude_run_id: str | None = None) -> tuple[str | None, str | None]:
    """他 run の実行中または要復旧を全 run_id に渡って検出する（最大1本制約用）。"""
    root_key = str(root.resolve())
    busy_child = _any_child_alive(root_key, exclude_run_id=exclude_run_id)
    if busy_child is not None:
        return busy_child, None
    runs_dir = root / RUNS_DIR_REL
    if not runs_dir.is_dir() or runs_dir.is_symlink():
        return None, None
    busy_id: str | None = None
    recovery_id: str | None = None
    try:
        entries = sorted(runs_dir.iterdir())
    except OSError:
        return None, None
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir() or not _RUN_ID_RE.fullmatch(entry.name):
            continue
        rid = entry.name
        if rid == exclude_run_id:
            continue
        if _is_run_lock_held(entry):
            busy_id = busy_id or rid
        st = _read_state_file(entry)
        if isinstance(st, dict):
            if st.get("recovery_required") is True:
                recovery_id = recovery_id or rid
            if st.get("phase") in _NON_TERMINAL_PHASES and _is_run_lock_held(entry):
                busy_id = busy_id or rid
    return busy_id, recovery_id


def _build_runs_status_payload(root: Path, db, *, homecare_path: Path, benchmark_enabled: bool) -> dict[str, Any]:
    office_fp = ops.office_fingerprint(root, homecare_path)
    items = _scan_office_runs(root, office_fp)
    busy_other, recovery_any = _scan_any_busy_or_recovery(root)
    switch_info = ops._read_switch_state_lightweight(root)

    active_item = next((row for row in items if row["alive"]), None)
    recovery_item = next((row for row in items if row["public"].get("recovery_required")), None)
    latest_finished = next(
        (row for row in items if row["state"] is not None and row["state"].get("phase") == "finished"),
        None,
    )

    if active_item is not None:
        overall_state = "cancelling" if active_item["public"].get("cancel_requested") else "running"
    elif recovery_item is not None or recovery_any is not None or switch_info.get("recovery_required"):
        overall_state = "recovery_required"
    elif busy_other is not None or _is_audio_host_lock_busy(root):
        overall_state = "busy"
    else:
        overall_state = "idle"

    latest_payload = None
    if latest_finished is not None:
        summary = _public_summary_view(_read_summary_file(latest_finished["dir"]))
        latest_payload = {
            "run": latest_finished["public"],
            "summary": summary,
        }

    history = [
        {
            "run_id": row["run_id"],
            "phase": row["public"]["phase"],
            "outcome": row["public"]["outcome"],
            "succeeded": row["public"]["succeeded"],
            "error_code": row["public"]["error_code"],
            "plan_digest": row["public"]["plan_digest"],
            "created_at": row["public"]["created_at"],
            "finished_at": row["public"]["finished_at"],
            "recovery_verified": row["public"]["recovery_verified"],
            "recovery_required": row["public"]["recovery_required"],
            "summary_saved": row["public"]["summary_saved"],
            "candidate_count": len(row["public"]["candidates"]),
        }
        for row in items[:HISTORY_LIMIT]
    ]

    snap = ops.settings_snapshot(db)
    return {
        "enabled": bool(benchmark_enabled and _SCRIPT.is_file()),
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "state": overall_state,
        "settings_version": snap["version"],
        "settings_digest": snap["digest"],
        "active_run": active_item["public"] if active_item is not None else None,
        "latest": latest_payload,
        "history": history,
        "fixed_corpus": _fixed_corpus_scope(),
    }


def status(handler, query: str = "", *, now: float | None = None) -> None:
    """GET api/ops/audio.runs ハンドラ。ファイルとロック状態のみから安全な比較状態を返す。"""
    if query:
        handler._error(400, "bad_request")
        return
    auth = ops.authorize(handler, "runs_read", now=now)
    if not auth.ok or auth.root is None:
        handler._error(auth.status, auth.error_code or "forbidden")
        return
    if handler.server.tailnet_host and not handler._audit("view", "audio_runs", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    try:
        with closing(store.connect_readonly(handler.server.homecare)) as db:
            payload = _build_runs_status_payload(
                auth.root,
                db,
                homecare_path=Path(handler.server.homecare),
                benchmark_enabled=bool((auth.flags or {}).get("benchmark_enabled")),
            )
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "storage_unavailable")
        return
    handler._json(200, payload)


def _current_active_summary(root: Path) -> dict[str, Any] | None:
    pointer, state = ops._read_active_pointer_lightweight(root)
    if pointer is None or state != "ok":
        return None
    return {
        "candidate_id": audio_registry.opaque_candidate_id(pointer["config_digest"]),
        "config_digest": pointer["config_digest"],
        "diarizer_mode": pointer["diarizer_mode"],
        "report_digest": pointer["report_digest"],
        "activated_at": int(pointer["activated_at"]),
    }


def _map_registry_candidate(cand: audio_registry.AudioCandidate, *, mode: str) -> dict[str, Any]:
    diar_method = str(cand.diarizer.get("method") or "none")
    asr_method = str(cand.asr.get("method") or "baseline_asr")
    aligner_method = str(cand.aligner.get("method") or "none")

    if diar_method == "none":
        diar_profile = "none"
        stage_group = "diarization_none" if mode == "diarization_stage" else "asr_swap"
    elif diar_method == "pyannote_local":
        diar_profile = "pyannote_community_1"
        stage_group = "diarization_pyannote_community_1" if mode == "diarization_stage" else "full_combination"
    elif diar_method == "fluidaudio_diarizer":
        diar_profile = "fluidaudio_standard"
        stage_group = "diarization_fluidaudio_standard" if mode == "diarization_stage" else "full_combination"
    else:
        diar_profile = "none"
        stage_group = "asr_swap" if mode == "end_to_end" else "diarization_none"

    depends = mode == "diarization_stage"
    return {
        "candidate_id": cand.candidate_id,
        "display_name": _sanitize_label(cand.display_name) or cand.candidate_id,
        "stage_group": stage_group,
        "mode": mode,
        "asr_profile": asr_method if _TOKEN_RE.fullmatch(asr_method) else "baseline_asr",
        "aligner_profile": aligner_method if _TOKEN_RE.fullmatch(aligner_method) else "none",
        "diarizer_profile": diar_profile,
        "config_digest": cand.config_digest,
        "measurable": True,
        "unmeasurable_reason": None,
        "depends_on_baseline_asr": depends,
        "reuses_baseline_asr": depends,
    }


def _do_inspect(root: Path, db) -> dict[str, Any]:
    """構成台帳の再検査のみを行う（起動・書込み・承認変更なし）。"""
    active = _current_active_summary(root)
    running_digest = active["config_digest"] if active is not None else None
    inspection = audio_registry.inspect(root, verify_hashes=True, running_digest=running_digest)
    snap = ops.settings_snapshot(db)
    return {
        "ok": True,
        "action": "inspect",
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "settings_version": snap["version"],
        "settings_digest": snap["digest"],
        "active_config": active,
        "registry": inspection.public(),
        "fixed_corpus": _fixed_corpus_scope(),
    }


def _do_plan(root: Path, db, body: dict[str, Any], *, homecare_path: Path, now_ts: float) -> dict[str, Any]:
    raw_candidates = body.get("candidates")
    if (
        type(raw_candidates) is not list
        or not raw_candidates
        or len(raw_candidates) > MAX_CANDIDATES
        or any(type(cid) is not str or not _OPAQUE_CANDIDATE_RE.fullmatch(cid) for cid in raw_candidates)
        or len(set(raw_candidates)) != len(raw_candidates)
    ):
        raise AudioRunError("invalid_fields", status=400)

    mode = body.get("mode", "end_to_end")
    if mode not in ("end_to_end", "diarization_stage"):
        raise AudioRunError("invalid_fields", status=400)

    warm_repeats = body.get("warm_repeats", DEFAULT_WARM_REPEATS)
    if type(warm_repeats) is not int or not (0 <= warm_repeats <= MAX_WARM_REPEATS):
        raise AudioRunError("invalid_fields", status=400)

    target_duration = body.get("target_duration_seconds")
    if target_duration is not None:
        if (
            type(target_duration) not in (int, float)
            or not math.isfinite(target_duration)
            or target_duration <= 0
            or target_duration > MAX_DURATION_SECONDS
        ):
            raise AudioRunError("invalid_fields", status=400)
        target_duration = float(target_duration)

    repeat_for_duration = body.get("repeat_for_duration", False)
    if type(repeat_for_duration) is not bool:
        raise AudioRunError("invalid_fields", status=400)

    try:
        device_profile = _sanitize_device_profile(body.get("device_profile"))
    except ValueError as exc:
        raise AudioRunError("bad_plan", status=400) from exc

    fixed_corpus = _fixed_corpus_scope()
    if not fixed_corpus["available"]:
        raise AudioRunError("synthetic_corpus_required", status=409)

    active = _current_active_summary(root)
    running_digest = active["config_digest"] if active is not None else None
    inspection = audio_registry.inspect(root, verify_hashes=True, running_digest=running_digest)
    if inspection.registry_broken:
        raise AudioRunError("registry_corrupt", status=409)

    selected_entries: list[dict[str, Any]] = []
    excluded_entries: list[dict[str, Any]] = []
    required_bytes = DEFAULT_MIN_FREE_BYTES

    for cid in raw_candidates:
        cand = inspection.by_id(cid)
        if cand is None:
            excluded_entries.append({
                "candidate_id": cid,
                "excluded_reason": "candidate_not_found",
            })
            continue
        if cand.status != audio_registry.STATUS_AVAILABLE:
            excluded_entries.append({
                "candidate_id": cid,
                "display_name": _sanitize_label(cand.display_name) or cid,
                "excluded_reason": cand.reasons[0] if cand.reasons else "candidate_unavailable",
            })
            continue
        selected_entries.append(_map_registry_candidate(cand, mode=mode))
        required_bytes = max(required_bytes, DEFAULT_MIN_FREE_BYTES + max(0, int(cand.required_bytes)))

    if not selected_entries:
        raise AudioRunError(
            "not_available",
            status=409,
            extra={"excluded_candidates": excluded_entries},
        )

    indexed = list(enumerate(selected_entries))
    indexed.sort(key=lambda pair: (STAGE_GROUP_ORDER[pair[1]["stage_group"]], pair[0]))
    ordered_cands = [item for _, item in indexed]

    free_bytes = shutil.disk_usage(root).free
    snap = ops.settings_snapshot(db)
    core_payload = {
        "schema_version": SCHEMA_VERSION,
        "corpus_kind": CORPUS_KIND,
        "chunking_version": "chunk_v1",
        "merge_version": "turn_boundary_v1",
        "device_profile": device_profile,
        "warm_repeats": warm_repeats,
        "min_free_bytes": DEFAULT_MIN_FREE_BYTES,
        "voice_spec": None,
        "baseline_asr": {"asr_profile": "baseline_asr", "aligner_profile": "baseline_aligner"},
        "candidates": ordered_cands,
        "target_duration_seconds": target_duration,
        "repeat_for_duration": repeat_for_duration,
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
    }
    plan_digest = mcs_util.payload_hash(core_payload)
    plan_doc = {
        **core_payload,
        "plan_digest": plan_digest,
        "settings_digest": snap["digest"],
    }

    run_id = f"audio-{int(now_ts)}-{secrets.token_hex(6)}"
    run_dir = _run_dir(root, run_id)
    ops.write_private_json_atomic(run_dir / PLAN_FILENAME, plan_doc, MAX_PLAN_BYTES)

    meta_doc = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "office_fingerprint": ops.office_fingerprint(root, homecare_path),
        "plan_digest": plan_digest,
        "settings_version": snap["version"],
        "settings_digest": snap["digest"],
        "status": "planned",
        "created_at": now_ts,
        "updated_at": now_ts,
        "started_at": None,
        "required_bytes": required_bytes,
        "selected_candidate_ids": [c["candidate_id"] for c in ordered_cands],
        "excluded_candidates": excluded_entries,
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
    }
    ops.write_private_json_atomic(run_dir / META_FILENAME, meta_doc, MAX_META_BYTES)

    business_impact = {
        "serial_execution": True,
        "max_concurrent_runs": 1,
        "active_config_unchanged": True,
        "approval_unchanged": True,
        "defers_heavy_audio_jobs": True,
        "protects_last_llm_slot": True,
        "manual_input_unaffected": True,
        "recording_stop_unaffected": True,
        "consent_revoke_unaffected": True,
    }

    return {
        "ok": True,
        "action": "plan",
        "run_id": run_id,
        "plan_digest": plan_digest,
        "settings_version": snap["version"],
        "settings_digest": snap["digest"],
        "current_config": active,
        "selected_candidates": [
            {
                "candidate_id": c["candidate_id"],
                "display_name": c["display_name"],
                "mode": c["mode"],
                "stage_group": c["stage_group"],
                "config_digest": c["config_digest"],
                "asr_profile": c["asr_profile"],
                "aligner_profile": c["aligner_profile"],
                "diarizer_profile": c["diarizer_profile"],
            }
            for c in ordered_cands
        ],
        "excluded_candidates": excluded_entries,
        "required_bytes": required_bytes,
        "free_bytes": free_bytes,
        "space_sufficient": free_bytes >= required_bytes,
        "business_impact": business_impact,
        "fixed_corpus": fixed_corpus,
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
    }


def _launch_series_process(root: Path, run_id: str, plan_path: Path):
    """独立セッションで compare_audio_backends.py series を起動する。"""
    if not _SCRIPT.is_file():
        raise AudioRunError("not_available", status=503)
    return subprocess.Popen(
        [sys.executable, str(_SCRIPT), "series", run_id, "--root", str(root), "--plan", str(plan_path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _run_cancel_cli(root: Path, run_id: str) -> subprocess.CompletedProcess:
    """compare_audio_backends.py cancel を安全に呼び出す（PID 単独 kill を行わない）。"""
    if not _SCRIPT.is_file():
        raise AudioRunError("not_available", status=503)
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "cancel", run_id, "--root", str(root)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def _check_host_ready_for_start(root: Path, *, required_bytes: int) -> str | None:
    if shutil.disk_usage(root).free < required_bytes:
        return "disk_full"
    if _is_audio_host_lock_busy(root):
        return audio_locks.DEFER_BUSY
    data_dir = root / "data"
    update_defer = audio_locks._check_update_and_restart(data_dir, root)
    if update_defer is not None:
        return update_defer
    if llm_operation.ROOT.exists() and not llm_operation.ROOT.is_symlink():
        if llm_operation.leftover(llm_operation.ROOT) is not None:
            return audio_locks.DEFER_RECOVERY
        if llm_operation.busy(llm_operation.ROOT):
            return audio_locks.DEFER_LLM_BUSY
    return None


def _do_start(
    root: Path,
    db,
    body: dict[str, Any],
    *,
    homecare_path: Path,
    now_ts: float,
    launcher: Callable[[Path, str, Path], Any] | None = None,
) -> dict[str, Any]:
    try:
        run_id = _validate_run_id(body.get("run_id"))
    except ValueError as exc:
        raise AudioRunError("invalid_fields", status=400) from exc
    plan_digest = body.get("plan_digest")
    if type(plan_digest) is not str or not _SHA256_RE.fullmatch(plan_digest):
        raise AudioRunError("invalid_fields", status=400)

    office_fp = ops.office_fingerprint(root, homecare_path)
    root_key = str(root.resolve())

    with _START_LOCK:
        run_dir = _run_dir(root, run_id)
        meta = _read_meta(run_dir)
        plan_doc = _read_plan_file(run_dir)
        if meta is None or plan_doc is None:
            raise AudioRunError("not_found", status=404)
        if meta.get("office_fingerprint") != office_fp:
            raise AudioRunError("office_mismatch", status=403)

        recomputed = _recompute_plan_digest(plan_doc)
        if (
            recomputed is None
            or recomputed != plan_doc.get("plan_digest")
            or recomputed != meta.get("plan_digest")
            or recomputed != plan_digest
        ):
            raise AudioRunError("stale_plan", status=409)

        cancel_marker = (run_dir / CANCEL_FILENAME).exists() and not (run_dir / CANCEL_FILENAME).is_symlink()
        existing_state = _read_state_file(run_dir)
        if cancel_marker or (isinstance(existing_state, dict) and existing_state.get("cancel_requested") is True):
            raise AudioRunError("audio_cancelled", status=409)

        # 同一 run_id + 同一 plan_digest の再送は同じ受付結果を返す（冪等）。
        already_started = (
            meta.get("status") == "started"
            or _is_run_lock_held(run_dir)
            or _child_alive(root_key, run_id)
            or existing_state is not None
        )
        if already_started:
            return {
                "ok": True,
                "action": "start",
                "run_id": run_id,
                "plan_digest": plan_digest,
                "accepted": True,
                "idempotent": True,
                "diagnostic_only": DIAGNOSTIC_ONLY,
                "approval_eligible": APPROVAL_ELIGIBLE,
            }

        # 別 run_id の同時比較は最大 1 本で拒否。
        busy_other, recovery_any = _scan_any_busy_or_recovery(root, exclude_run_id=run_id)
        if busy_other is not None:
            raise AudioRunError("run_busy", status=409)
        switch_info = ops._read_switch_state_lightweight(root)
        if recovery_any is not None or switch_info.get("recovery_required"):
            raise AudioRunError("audio_deferred_recovery", status=409)

        # 開始直前に設定版・候補・ホスト状態を再確認。
        snap = ops.settings_snapshot(db)
        if snap["digest"] != meta.get("settings_digest") or snap["version"] != meta.get("settings_version"):
            raise AudioRunError("settings_changed", status=409)

        inspection = audio_registry.inspect(root, verify_hashes=True)
        if inspection.registry_broken:
            raise AudioRunError("registry_corrupt", status=409)
        for cand_entry in plan_doc.get("candidates") or []:
            if not isinstance(cand_entry, dict) or not cand_entry.get("measurable", True):
                continue
            cid = cand_entry.get("candidate_id")
            cd = cand_entry.get("config_digest")
            found = inspection.by_id(cid) if isinstance(cid, str) else None
            if (
                found is None
                or found.status != audio_registry.STATUS_AVAILABLE
                or found.config_digest != cd
            ):
                raise AudioRunError("candidate_artifact_mismatch", status=409)

        required_bytes = max(
            int(plan_doc.get("min_free_bytes", DEFAULT_MIN_FREE_BYTES)),
            int(meta.get("required_bytes", DEFAULT_MIN_FREE_BYTES)),
        )
        host_err = _check_host_ready_for_start(root, required_bytes=required_bytes)
        if host_err is not None:
            raise AudioRunError(host_err, status=409)

        launch_fn = _launch_series_process if launcher is None else launcher
        proc = launch_fn(root, run_id, run_dir / PLAN_FILENAME)
        with _CHILDREN_LOCK:
            _ACTIVE_CHILDREN[root_key] = {
                "run_id": run_id,
                "plan_digest": plan_digest,
                "process": proc,
                "started_at": now_ts,
            }

        updated_meta = {**meta, "status": "started", "started_at": now_ts, "updated_at": now_ts}
        ops.write_private_json_atomic(run_dir / META_FILENAME, updated_meta, MAX_META_BYTES)

        return {
            "ok": True,
            "action": "start",
            "run_id": run_id,
            "plan_digest": plan_digest,
            "accepted": True,
            "idempotent": False,
            "diagnostic_only": DIAGNOSTIC_ONLY,
            "approval_eligible": APPROVAL_ELIGIBLE,
        }


def _do_cancel(
    root: Path,
    body: dict[str, Any],
    *,
    homecare_path: Path,
    now_ts: float,
    cancel_cli: Callable[[Path, str], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    try:
        run_id = _validate_run_id(body.get("run_id"))
    except ValueError as exc:
        raise AudioRunError("invalid_fields", status=400) from exc

    office_fp = ops.office_fingerprint(root, homecare_path)
    root_key = str(root.resolve())
    run_dir = _run_dir(root, run_id)
    meta = _read_meta(run_dir)
    if meta is None:
        raise AudioRunError("not_found", status=404)
    if meta.get("office_fingerprint") != office_fp:
        raise AudioRunError("office_mismatch", status=403)

    cancel_path = run_dir / CANCEL_FILENAME
    already_cancelling = cancel_path.exists() and not cancel_path.is_symlink()
    state_before = _read_state_file(run_dir)
    alive_before = _is_run_lock_held(run_dir) or _child_alive(root_key, run_id)

    # すでに正常終了し解放確認済みの run は取り消せない（stale）。
    work_dir = run_dir / WORK_DIRNAME
    work_present = work_dir.exists() or work_dir.is_symlink()
    if (
        not alive_before
        and isinstance(state_before, dict)
        and state_before.get("phase") == "finished"
        and state_before.get("recovery_required") is not True
        and not work_present
        and state_before.get("outcome") != "cancelled"
    ):
        raise AudioRunError(
            "stale",
            status=409,
            extra={
                "run_id": run_id,
                "cancel_state": "release_verified",
                "recovery_required": False,
            },
        )

    cli_fn = _run_cancel_cli if cancel_cli is None else cancel_cli
    res = cli_fn(root, run_id)
    returncode = getattr(res, "returncode", 0)
    if returncode != 0:
        raise AudioRunError("audio_stage_failed", status=503)

    state_after = _read_state_file(run_dir)
    alive_after = _is_run_lock_held(run_dir) or _child_alive(root_key, run_id)
    work_after = work_dir.exists() or work_dir.is_symlink()
    recovery_required = bool(
        (isinstance(state_after, dict) and state_after.get("recovery_required") is True)
        or (not alive_after and work_after)
    )

    if recovery_required:
        cancel_state = "recovery_required"
        http_status = 200
    elif alive_after:
        cancel_state = "waiting_exit" if already_cancelling else "accepted"
        http_status = 202
    else:
        cancel_state = "release_verified"
        http_status = 200

    updated_meta = {
        **meta,
        "cancel_requested": True,
        "cancel_state": cancel_state,
        "updated_at": now_ts,
    }
    with suppress(OSError, ValueError):
        ops.write_private_json_atomic(run_dir / META_FILENAME, updated_meta, MAX_META_BYTES)

    return http_status, {
        "ok": True,
        "action": "cancel",
        "run_id": run_id,
        "cancel_requested": True,
        "cancel_state": cancel_state,
        "alive": alive_after,
        "recovery_required": recovery_required,
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
    }


def _well_formed_body(body: Any) -> tuple[bool, str | None]:
    if type(body) is not dict:
        return False, None
    action = body.get("action")
    if type(action) is not str or action not in _ALLOWED_ACTION_KEYS:
        return False, None
    if _contains_forbidden_keys(body):
        return False, None
    if not set(body.keys()) <= _ALLOWED_ACTION_KEYS[action]:
        return False, None
    return True, action


def change(
    handler,
    body: Any,
    *,
    now: float | None = None,
    launcher: Callable[[Path, str, Path], Any] | None = None,
    cancel_cli: Callable[[Path, str], Any] | None = None,
) -> None:
    """POST api/ops/audio.runs ハンドラ（inspect / plan / start / cancel）。"""
    raw_action = body.get("action") if isinstance(body, dict) else None
    auth_action = (
        f"runs_{raw_action}"
        if isinstance(raw_action, str) and raw_action in _ALLOWED_ACTION_KEYS
        else "runs_cancel"
    )
    auth = ops.authorize(handler, auth_action, body=body, now=now)
    if not auth.ok or auth.root is None:
        handler._error(auth.status, auth.error_code or "forbidden")
        return

    ok_shape, action = _well_formed_body(body)
    if not ok_shape or action is None:
        handler._error(400, "bad_request")
        return

    now_ts = time.time() if now is None else float(now)
    homecare_path = Path(handler.server.homecare)

    try:
        if action == "cancel":
            http_status, payload = _do_cancel(
                auth.root,
                body,
                homecare_path=homecare_path,
                now_ts=now_ts,
                cancel_cli=cancel_cli,
            )
            if handler.server.tailnet_host:
                handler._audit("command", "audio_runs", outcome="ok")
            handler._json(http_status, payload)
            return

        with closing(store.connect_readonly(handler.server.homecare)) as db:
            if action == "inspect":
                payload = _do_inspect(auth.root, db)
                http_status = 200
            elif action == "plan":
                payload = _do_plan(auth.root, db, body, homecare_path=homecare_path, now_ts=now_ts)
                http_status = 200
            elif action == "start":
                payload = _do_start(
                    auth.root,
                    db,
                    body,
                    homecare_path=homecare_path,
                    now_ts=now_ts,
                    launcher=launcher,
                )
                http_status = 202
            else:
                handler._error(400, "bad_request")
                return
    except AudioRunError as err:
        response: dict[str, Any] = {"error": err.code, **err.extra}
        handler._json(err.status, response, compress=False)
        return
    except (OSError, sqlite3.Error, ValueError, subprocess.SubprocessError):
        handler._error(503, "storage_unavailable")
        return

    if handler.server.tailnet_host:
        handler._audit("command", "audio_runs", outcome="ok")
    handler._json(http_status, payload)
