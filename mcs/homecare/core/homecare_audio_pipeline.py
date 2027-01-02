"""停止済み訪問録音の v2 構成固定ジョブと分離・認識失敗分離パイプラインを実装する。

既存 ``visit_transcripts`` と ``Worker`` を維持しつつ、受付時に録音版・録音同意・話者分離同意・
承認済み構成指紋・独立承認済み ``diarizer=none`` フォールバック構成指紋・試行回数を固定する。
実行時は ``diarize -> 解放確認 -> asr -> 解放確認 -> align -> merge`` を厳格に逐次実行し、
資源待ち（``audio_deferred_*``）と処理失敗を分離する。話者分離のみ失敗または撤回された場合は、
独立承認済みの ``diarizer=none`` 構成が有効なときに限り文字を原子保存し、話者分離結果を一切残さない。
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
from typing import Any

import homecare_audio as audio
import homecare_audio_approval as approval
import homecare_audio_asr as audio_asr
import homecare_audio_consent as consent
import homecare_audio_diarization_store as diarization_store
import homecare_audio_isolation as isolation
import homecare_audio_locks as locks
import homecare_audio_merge as audio_merge
import homecare_audio_probe as audio_probe
import homecare_audio_registry as audio_registry
import homecare_settings as settings
import homecare_store as store
import homecare_transcription as transcription
import homecare_transcription_engine as transcription_engine
from mcs_util import HOME, positive, strict_json
import safe_io

ENABLED = transcription.ENABLED
FAILURE_MESSAGE = transcription.FAILURE

PIPELINE_STAGES = ("diarize", "asr", "align", "merge")
ACTIVE_STAGES = frozenset({"diarize", "asr", "align", "merge", "saving"})
JOB_STAGES = frozenset({
    "queued", "diarize", "asr", "align", "merge", "saving", "done", "deferred", "failed",
})
DIARIZATION_STATES = frozenset({
    "not_run", "ready", "failed", "withdrawn", "unknown", "none",
})

DEFER_BASE_SECONDS = 30.0
DEFER_MAX_SECONDS = 600.0
MAX_DEFER_COUNT = 24
V2_LEDGER_LOCK_NAME = "homecare_transcription.lock"
V2_TMP_DIR_NAME = "homecare_audio_pipeline_tmp"

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_JOB_COLUMNS = (
    "audio_id,audio_version,recording_consent_id,diarization_consent_id,"
    "config_digest,diarizer_mode,fallback_none_config_digest,"
    "attempt,failure_count,defer_count,deferred_reason,next_attempt_at,"
    "stage,diarization_state,has_gap,updated_at"
)
_JOB_COLUMNS_ALIASED = ",".join(f"j.{col}" for col in _JOB_COLUMNS.split(","))
# いま引き取れる待ち行列の条件。保留は再試行の期限が来るまで引かない（引数は現在時刻）。
_DUE_JOB = (
    "t.state='queued' AND (j.stage='queued' "
    "OR (j.stage='deferred' AND (j.next_attempt_at IS NULL OR j.next_attempt_at<=?)))"
)


@dataclass(frozen=True)
class StageContext:
    """単一工程ランナーへ渡す隔離コンテキスト（本文・秘密値・患者名は含めない）。"""

    stage: str
    audio_id: int
    attempt: int
    total_samples: int
    config_digest: str
    diarizer_mode: str
    candidate: audio_registry.AudioCandidate
    read_samples: Callable[[int, int], bytes]
    asr_rows: list[dict[str, Any]] | None
    diarize_rows: list[dict[str, Any]] | None
    temp_dir: Path | None
    is_current: Callable[[], bool]
    launch_guard: Callable[[], Any]
    budget: isolation.StageBudget


@dataclass(frozen=True)
class StageOutput:
    """単一工程の検証対象出力と解放確認結果。"""

    rows: list[dict[str, Any]]
    released: bool = True
    pending_reasons: tuple[str, ...] = ()
    output_bytes: int = 0


def _core_registry():
    import homecare_modules

    return homecare_modules.Registry([])


def _audit(db, audio_id: int, state: str, count: int = 0, **extra: Any) -> None:
    payload: dict[str, Any] = {"state": state, "count": int(count)}
    for key in ("attempt", "diarization_state", "reason", "defer_count", "has_gap"):
        if key in extra and extra[key] is not None:
            payload[key] = extra[key]
    store.system_audit(
        db, _core_registry(), "core.transcription", "transcription.state",
        audio_id, None, payload,
    )


def _has_jobs_table(db) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='visit_transcript_jobs'"
    ).fetchone() is not None


def _read_private_json_dict(path: Path, limit: int = approval.MAX_REPORT_BYTES) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError("invalid_fields")
    for ancestor in (path.parent, path.parent.parent):
        if ancestor.is_symlink():
            raise ValueError("invalid_fields")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with safe_io.fdopen_owned(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
            or info.st_size > limit
        ):
            raise ValueError("invalid_fields")
        raw = safe_io.read_bounded(stream, info.st_size, limit)
    if len(raw) > limit:
        raise ValueError("invalid_fields")
    parsed = strict_json(raw.decode("utf-8"))
    if type(parsed) is not dict:
        raise ValueError("invalid_fields")
    return parsed


def _iter_receipts(root: Path) -> list[dict[str, Any]]:
    receipts_dir = root / approval.RECEIPTS_DIR_REL
    try:
        if not receipts_dir.is_dir() or receipts_dir.is_symlink():
            return []
        entries = sorted(receipts_dir.iterdir())
    except OSError:
        # 一覧が読めなくても録音の停止は妨げない。個別に確認できない構成は使わない。
        return []
    found: list[dict[str, Any]] = []
    for entry in entries:
        if entry.suffix != ".json" or entry.is_symlink():
            continue
        try:
            rec = _read_private_json_dict(entry)
        except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
            continue
        if (
            rec.keys() == {"report", "config_digest", "diarizer_mode", "reason", "at"}
            and isinstance(rec["report"], str) and _HEX64.fullmatch(rec["report"])
            and isinstance(rec["config_digest"], str) and _HEX64.fullmatch(rec["config_digest"])
            and isinstance(rec["diarizer_mode"], str)
            and rec["diarizer_mode"] in audio_registry.SUPPORTED_DIARIZER_METHODS
            and positive(rec["at"])
        ):
            found.append(rec)
    found.sort(key=lambda item: (-int(item["at"]), str(item["report"])))
    return found


def _verify_entity(
    root: Path,
    config_digest: str,
    diarizer_mode: str,
    *,
    macos_version: str | None = None,
    arch: str | None = None,
    verify_hashes: bool = True,
) -> audio_registry.AudioCandidate | None:
    if not isinstance(config_digest, str) or not _HEX64.fullmatch(config_digest):
        return None
    if diarizer_mode not in audio_registry.SUPPORTED_DIARIZER_METHODS:
        return None
    inspection = audio_registry.inspect(
        root,
        only_digest=config_digest,
        verify_hashes=verify_hashes,
        macos_version=macos_version,
        arch=arch,
    )
    if inspection.registry_broken or not inspection.registry_present:
        return None
    cand = inspection.by_digest(config_digest)
    if cand is None or cand.status != audio_registry.STATUS_AVAILABLE:
        return None
    if cand.diarizer.get("method") != diarizer_mode:
        return None
    return cand


def verify_pinned_config(
    root: Path | str,
    config_digest: str,
    diarizer_mode: str,
    *,
    criteria_path: Path | None = None,
    now: float | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
    verify_hashes: bool = True,
) -> tuple[approval.ApprovalCheck, audio_registry.AudioCandidate] | None:
    """固定済みの構成指紋・分離方式について、現行参照切替後も含めて自身の承認と実体を照合する。"""
    if not isinstance(config_digest, str) or not _HEX64.fullmatch(config_digest):
        return None
    if diarizer_mode not in audio_registry.SUPPORTED_DIARIZER_METHODS:
        return None
    root_path = Path(root)

    # まず active.json が同一構成なら直接検証する。
    active = approval.check_v2_readiness(
        root_path,
        config_digest=config_digest,
        diarizer_mode=diarizer_mode,
        criteria_path=criteria_path,
        now=now,
    )
    if active.ready:
        cand = _verify_entity(
            root_path, config_digest, diarizer_mode,
            macos_version=macos_version, arch=arch, verify_hashes=verify_hashes,
        )
        if cand is not None:
            return active, cand
        return None

    # 切替前の受付分や独立承認済みフォールバック構成は不変の受領記録・報告から照合する。
    for rec in _iter_receipts(root_path):
        if rec["config_digest"] != config_digest or rec["diarizer_mode"] != diarizer_mode:
            continue
        checked = approval.check_v2_readiness(
            root_path,
            config_digest=config_digest,
            diarizer_mode=diarizer_mode,
            report_digest=rec["report"],
            criteria_path=criteria_path,
            now=now,
        )
        if checked.ready:
            cand = _verify_entity(
                root_path, config_digest, diarizer_mode,
                macos_version=macos_version, arch=arch, verify_hashes=verify_hashes,
            )
            if cand is not None:
                return checked, cand
            return None
    return None


def _prepare_model_check(db, root, digest, mode, *, macos_version, arch):
    locks.assert_no_db_transaction(db)
    try:
        return audio_registry.verify_before_write(
            Path(root), digest, mode, macos_version=macos_version, arch=arch,
        )
    except (OSError, ValueError):
        return None


def _unchanged(recheck):
    if recheck is None:
        return False
    try:
        recheck()
        return True
    except (OSError, ValueError):
        return False


_INTAKE_CHECKS = ContextVar("audio_intake_checks", default=None)


@contextmanager
def prepare_intake(db, *, root=HOME, criteria_path=None, now=None, macos_version=None, arch=None):
    """録音の書込み要求1件に限り、現行構成と代替構成の大きなファイルを取引前に照合する。"""
    if db.in_transaction:
        yield
        return
    root = Path(root)
    checks = {}

    def prepare(choice):
        key = (root, choice.config_digest, choice.diarizer_mode)
        if key not in checks:
            checks[key] = _prepare_model_check(db, *key, macos_version=macos_version, arch=arch)
        return checks[key] is not None

    if (audio.recording_enabled(db) and settings.stored_value(db, settings.CORE_SCHEMA, ENABLED) is True
            and _has_jobs_table(db)):
        active = approval.check_v2_readiness(root, criteria_path=criteria_path, now=now)
        if active.ready and prepare(active) and active.diarizer_mode != "none":
            for fallback in _approved_fallbacks(root, criteria_path=criteria_path, now=now):
                if prepare(fallback):
                    break
    # 録音が無効なら空の照合結果を渡す。取引内で設定が変わっても未照合の構成を使わない。
    token = _INTAKE_CHECKS.set(checks)
    try:
        yield
    finally:
        _INTAKE_CHECKS.reset(token)


def _intake_entity(root, choice, *, macos_version, arch):
    """承認と同意は毎回読む。照合後に切り替わった構成や、変更された実体には受付しない。"""
    key = (root, choice.config_digest, choice.diarizer_mode)
    checks = _INTAKE_CHECKS.get()
    if checks is not None and key not in checks:
        return None
    candidate = _verify_entity(*key, macos_version=macos_version, arch=arch, verify_hashes=checks is None)
    if checks is not None and not _unchanged(checks.get(key)):
        return None
    return candidate


def resolve_active_config(
    root: Path | str,
    *,
    criteria_path: Path | None = None,
    now: float | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> tuple[approval.ApprovalCheck, audio_registry.AudioCandidate] | None:
    """新規受付用に現行承認済み active.json と実体の一致を検証して返す。"""
    root_path = Path(root)
    active = approval.check_v2_readiness(
        root_path,
        criteria_path=criteria_path,
        now=now,
    )
    if not active.ready:
        return None
    cand = _intake_entity(root_path, active, macos_version=macos_version, arch=arch)
    if cand is None:
        return None
    return active, cand


def _approved_fallbacks(root_path, *, criteria_path, now):
    for rec in _iter_receipts(root_path):
        if rec["diarizer_mode"] != "none":
            continue
        checked = approval.check_v2_readiness(
            root_path,
            config_digest=rec["config_digest"],
            diarizer_mode="none",
            report_digest=rec["report"],
            criteria_path=criteria_path,
            now=now,
        )
        if checked.ready:
            yield checked


def find_approved_fallback_none(
    root: Path | str,
    *,
    criteria_path: Path | None = None,
    now: float | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> tuple[approval.ApprovalCheck, audio_registry.AudioCandidate] | None:
    """独立に本番承認され実体が利用可能な ``diarizer=none`` 構成を返す。無ければ None。"""
    root_path = Path(root)
    for checked in _approved_fallbacks(root_path, criteria_path=criteria_path, now=now):
        cand = _intake_entity(root_path, checked, macos_version=macos_version, arch=arch)
        if cand is not None:
            return checked, cand
    return None


def _intake_config(
    db, patient_id: int, visit_id: int | None, *, root: Path | str, now: float,
    criteria_path: Path | None, macos_version: str | None, arch: str | None,
) -> tuple[approval.ApprovalCheck, int | None] | None:
    """録音開始・再試行・受付で共通の、患者に使える承認構成と話者分離同意の組。"""
    active = resolve_active_config(
        root, criteria_path=criteria_path, now=now, macos_version=macos_version, arch=arch,
    )
    if active is None:
        return None
    if active[0].diarizer_mode == "none":
        return active[0], None
    if diarization_store.allowed(db, patient_id, visit_id=visit_id, now=now):
        holder = diarization_store.diarization_consent(db, patient_id)
        if holder is not None:
            return active[0], int(holder["diarization_consent_id"])
    fallback = find_approved_fallback_none(
        root, criteria_path=criteria_path, now=now, macos_version=macos_version, arch=arch,
    )
    return (fallback[0], None) if fallback is not None else None


def ready_v2(
    db,
    *,
    root: Path | str = HOME,
    patient_id: int | None = None,
    now: float | None = None,
    criteria_path: Path | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> bool:
    """文字起こし設定と v2 構成を確認する。患者の指定があれば話者分離の同意と代替構成も照合する。"""
    if settings.stored_value(db, settings.CORE_SCHEMA, ENABLED) is not True:
        return False
    if patient_id is not None:
        return _has_jobs_table(db) and _intake_config(
            db, patient_id, None, root=root, now=time.time() if now is None else float(now),
            criteria_path=criteria_path, macos_version=macos_version, arch=arch,
        ) is not None
    return resolve_active_config(
        root,
        criteria_path=criteria_path,
        now=now,
        macos_version=macos_version,
        arch=arch,
    ) is not None


def retryable_v2(
    db,
    audio_id: int,
    *,
    root: Path | str = HOME,
    now: float | None = None,
    criteria_path: Path | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> bool:
    """未受付または失敗した録音を v2 経路でいま受け付けられるか（録音・同意・期限・承認構成）。"""
    if not positive(audio_id) or not _has_jobs_table(db):
        return False
    now_ts = time.time() if now is None else float(now)
    audio_row = _eligible_audio_row(db, audio_id, now_ts)
    if audio_row is None:
        return False
    existing_t = db.execute(
        "SELECT state FROM visit_transcripts WHERE audio_id=?",
        (audio_id,),
    ).fetchone()
    if existing_t is not None and existing_t["state"] != "failed":
        return False
    return _intake_config(
        db, audio_row["patient_id"], audio_row["visit_id"], root=root, now=now_ts,
        criteria_path=criteria_path, macos_version=macos_version, arch=arch,
    ) is not None


def compute_next_defer_at(
    defer_count: int,
    now: float,
    *,
    base_seconds: float = DEFER_BASE_SECONDS,
    max_seconds: float = DEFER_MAX_SECONDS,
) -> float:
    """資源待ち回数に応じた次回試行時刻を算出する（指数バックオフ・上限付き）。"""
    count = max(1, int(defer_count))
    delay = min(float(max_seconds), float(base_seconds) * (2 ** min(count - 1, 5)))
    return float(now) + delay


def _eligible_audio_row(db, audio_id: int, now: float):
    if settings.stored_value(db, settings.CORE_SCHEMA, ENABLED) is not True or not audio.recording_enabled(db):
        return None
    row = db.execute(
        "SELECT a.* FROM visit_audio a "
        "LEFT JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
        "LEFT JOIN patient_meetings m ON m.meeting_id=a.meeting_id AND m.patient_id=a.patient_id "
        "JOIN patients p ON p.patient_id=a.patient_id "
        "WHERE a.audio_id=? "
        "AND ((a.visit_id IS NOT NULL AND v.visit_id IS NOT NULL AND v.status!='cancelled') "
        "  OR (a.meeting_id IS NOT NULL AND m.meeting_id IS NOT NULL)) "
        "AND a.state IN ('sealed','interrupted') "
        "AND a.deleted_at IS NULL AND a.purged_at IS NULL "
        "AND a.samples BETWEEN 1 AND ? AND a.delete_after>?",
        (audio_id, audio.VISIT_MAX_SAMPLES, now),
    ).fetchone()
    if row is None:
        return None
    if row["visit_id"] is not None and audio.refused(db, row["visit_id"]):
        return None
    if row["meeting_id"] is not None and audio.meeting_refused(db, row["meeting_id"]):
        return None
    holder = consent.recording_consent(db, row["patient_id"])
    if holder is None or holder["consent_id"] != row["consent_id"]:
        return None
    return row


def _diarization_consent_matches(db, audio_row, pinned_diar_consent_id: int | None) -> bool:
    if pinned_diar_consent_id is None:
        return False
    if not diarization_store.diarization_enabled(db):
        return False
    holder = diarization_store.diarization_consent(db, audio_row["patient_id"])
    return holder is not None and holder["diarization_consent_id"] == pinned_diar_consent_id


def enqueue_v2(
    db,
    audio_id: int,
    *,
    root: Path | str = HOME,
    retry: bool = False,
    now: float | None = None,
    criteria_path: Path | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> bool:
    """停止済み（sealed/interrupted）録音を構成固定で v2 キューへ登録する。

    - 録音中（``recording``）は予約不可。
    - 既存 ``ready`` / ``silent`` / ``offsite_excluded`` は絶対に上書きしない。
    - 失敗後の再受付は ``retry=True`` 明示時のみ ``attempt`` を +1 して受け付ける。
    """
    if not positive(audio_id) or not _has_jobs_table(db):
        return False
    now_ts = time.time() if now is None else float(now)

    with store.transaction(db):
        audio_row = _eligible_audio_row(db, audio_id, now_ts)
        if audio_row is None:
            return False

        existing_t = db.execute(
            "SELECT audio_id,version,state FROM visit_transcripts WHERE audio_id=?",
            (audio_id,),
        ).fetchone()
        existing_j = db.execute(
            f"SELECT {_JOB_COLUMNS} FROM visit_transcript_jobs WHERE audio_id=?",
            (audio_id,),
        ).fetchone()

        if existing_t is not None:
            if existing_t["state"] in ("ready", "silent", "offsite_excluded", "queued", "running"):
                return False
            if existing_t["state"] == "failed" and not retry:
                return False
            next_attempt = (int(existing_j["attempt"]) + 1) if existing_j is not None else 2
        else:
            next_attempt = 1

        intake = _intake_config(
            db, audio_row["patient_id"], audio_row["visit_id"], root=root, now=now_ts,
            criteria_path=criteria_path, macos_version=macos_version, arch=arch,
        )
        if intake is None:
            return False
        selected, pinned_diar_consent_id = intake
        pinned_digest = selected.config_digest
        pinned_diarizer = selected.diarizer_mode
        initial_diar_state = "none" if pinned_diarizer == "none" else "not_run"
        fallback_none_digest = None
        if pinned_diarizer != "none":
            # 分離途中の失敗や同意撤回に備え、受付の時点で使える代替構成だけを固定する。
            fallback_pair = find_approved_fallback_none(
                root, criteria_path=criteria_path, now=now_ts, macos_version=macos_version, arch=arch,
            )
            if fallback_pair is not None:
                fallback_none_digest = fallback_pair[0].config_digest

        has_gap = 1 if (audio_row["has_gap"] or audio_row["state"] == "interrupted") else 0

        if existing_t is None:
            db.execute(
                "INSERT INTO visit_transcripts("
                "audio_id,audio_version,model_digest,state,segment_count,created_at,updated_at"
                ") VALUES(?,?,?,'queued',0,?,?)",
                (audio_id, int(audio_row["version"]), pinned_digest, now_ts, now_ts),
            )
        else:
            changed = db.execute(
                "UPDATE visit_transcripts "
                "SET state='queued',version=version+1,audio_version=?,model_digest=?,segment_count=0,updated_at=? "
                "WHERE audio_id=? AND state='failed' AND version=?",
                (int(audio_row["version"]), pinned_digest, now_ts, audio_id, int(existing_t["version"])),
            ).rowcount
            if not changed:
                return False

        db.execute(
            "INSERT INTO visit_transcript_jobs("
            "audio_id,audio_version,recording_consent_id,diarization_consent_id,"
            "config_digest,diarizer_mode,fallback_none_config_digest,"
            "attempt,failure_count,defer_count,deferred_reason,next_attempt_at,"
            "stage,diarization_state,has_gap,updated_at"
            ") VALUES(?,?,?,?,?,?,?,?,0,0,NULL,NULL,'queued',?,?,?) "
            "ON CONFLICT(audio_id) DO UPDATE SET "
            "audio_version=excluded.audio_version,"
            "recording_consent_id=excluded.recording_consent_id,"
            "diarization_consent_id=excluded.diarization_consent_id,"
            "config_digest=excluded.config_digest,"
            "diarizer_mode=excluded.diarizer_mode,"
            "fallback_none_config_digest=excluded.fallback_none_config_digest,"
            "attempt=excluded.attempt,"
            "failure_count=0,"
            "defer_count=0,"
            "deferred_reason=NULL,"
            "next_attempt_at=NULL,"
            "stage='queued',"
            "diarization_state=excluded.diarization_state,"
            "has_gap=excluded.has_gap,"
            "updated_at=excluded.updated_at",
            (
                audio_id,
                int(audio_row["version"]),
                int(audio_row["consent_id"]),
                pinned_diar_consent_id,
                pinned_digest,
                pinned_diarizer,
                fallback_none_digest,
                next_attempt,
                initial_diar_state,
                has_gap,
                now_ts,
            ),
        )
        _audit(db, audio_id, "queued", 0, attempt=next_attempt, has_gap=bool(has_gap))
        return True


def _fail_job_tx(
    db,
    *,
    audio_id: int,
    transcript_version: int,
    expected_t_state: str,
    attempt: int | None,
    now_ts: float,
    diarization_state: str | None = None,
    increment_failure: bool = True,
    deferred_reason: str | None = None,
    audit_reason: str | None = None,
) -> bool:
    changed = db.execute(
        "UPDATE visit_transcripts SET state='failed',version=version+1,segment_count=0,updated_at=? "
        "WHERE audio_id=? AND version=? AND state=?",
        (now_ts, audio_id, transcript_version, expected_t_state),
    ).rowcount
    if not changed:
        return False
    if _has_jobs_table(db):
        inc = 1 if increment_failure else 0
        if attempt is not None:
            if diarization_state is not None:
                db.execute(
                    "UPDATE visit_transcript_jobs "
                    "SET stage='failed',diarization_state=?,failure_count=failure_count+?,"
                    "deferred_reason=?,next_attempt_at=NULL,updated_at=? "
                    "WHERE audio_id=? AND attempt=?",
                    (diarization_state, inc, deferred_reason, now_ts, audio_id, attempt),
                )
            else:
                db.execute(
                    "UPDATE visit_transcript_jobs "
                    "SET stage='failed',failure_count=failure_count+?,"
                    "deferred_reason=?,next_attempt_at=NULL,updated_at=? "
                    "WHERE audio_id=? AND attempt=?",
                    (inc, deferred_reason, now_ts, audio_id, attempt),
                )
        else:
            db.execute(
                "UPDATE visit_transcript_jobs "
                "SET stage='failed',failure_count=failure_count+?,next_attempt_at=NULL,updated_at=? "
                "WHERE audio_id=?",
                (inc, now_ts, audio_id),
            )
    _audit(
        db, audio_id, "failed", 0,
        attempt=attempt,
        diarization_state=diarization_state,
        reason=audit_reason,
    )
    return True


def _defer_job_tx(
    db,
    *,
    audio_id: int,
    transcript_version: int,
    expected_t_state: str,
    attempt: int,
    reason_code: str,
    now_ts: float,
    max_defer_count: int | None = MAX_DEFER_COUNT,
) -> dict[str, Any]:
    row = db.execute(
        "SELECT defer_count,failure_count,diarization_state FROM visit_transcript_jobs "
        "WHERE audio_id=? AND attempt=?",
        (audio_id, attempt),
    ).fetchone()
    if row is None:
        return {"status": "stale", "audio_id": audio_id}
    new_defer_count = int(row["defer_count"]) + 1
    if max_defer_count is not None and new_defer_count > max_defer_count:
        # 資源待ち上限到達でも failure_count は加算しない（処理失敗と明確分離）。
        ok = _fail_job_tx(
            db,
            audio_id=audio_id,
            transcript_version=transcript_version,
            expected_t_state=expected_t_state,
            attempt=attempt,
            now_ts=now_ts,
            increment_failure=False,
            deferred_reason=reason_code,
            audit_reason=reason_code,
        )
        if ok:
            db.execute(
                "UPDATE visit_transcript_jobs SET defer_count=?,updated_at=? WHERE audio_id=? AND attempt=?",
                (new_defer_count, now_ts, audio_id, attempt),
            )
        return {
            "status": "failed" if ok else "stale",
            "audio_id": audio_id,
            "reason": reason_code,
            "defer_count": new_defer_count,
            "failure_count": int(row["failure_count"]),
            "next_attempt_at": None,
        }

    next_at = compute_next_defer_at(new_defer_count, now_ts)
    if expected_t_state == "running":
        changed = db.execute(
            "UPDATE visit_transcripts SET state='queued',version=version+1,updated_at=? "
            "WHERE audio_id=? AND version=? AND state='running'",
            (now_ts, audio_id, transcript_version),
        ).rowcount
    else:
        changed = db.execute(
            "UPDATE visit_transcripts SET updated_at=? WHERE audio_id=? AND version=? AND state='queued'",
            (now_ts, audio_id, transcript_version),
        ).rowcount
    if not changed:
        return {"status": "stale", "audio_id": audio_id}

    db.execute(
        "UPDATE visit_transcript_jobs "
        "SET stage='deferred',defer_count=?,deferred_reason=?,next_attempt_at=?,updated_at=? "
        "WHERE audio_id=? AND attempt=?",
        (new_defer_count, reason_code, next_at, now_ts, audio_id, attempt),
    )
    _audit(
        db, audio_id, "queued", 0,
        attempt=attempt,
        reason=reason_code,
        defer_count=new_defer_count,
    )
    return {
        "status": "deferred",
        "audio_id": audio_id,
        "reason": reason_code,
        "defer_count": new_defer_count,
        "failure_count": int(row["failure_count"]),
        "next_attempt_at": next_at,
    }


def _check_job_preconditions(
    db,
    job: dict[str, Any],
    *,
    root: Path | str,
    now_ts: float,
    expected_t_state: str,
    criteria_path: Path | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
    use_fallback_none: bool = False,
    verify_hashes: bool = True,
) -> tuple[bool, dict[str, Any]]:
    """録音・対象・同意・設定・期限・固定構成承認・実体・楽観ロックを再照合する。"""
    audio_id = int(job["audio_id"])
    t_row = db.execute(
        "SELECT audio_id,version,audio_version,model_digest,state FROM visit_transcripts WHERE audio_id=?",
        (audio_id,),
    ).fetchone()
    j_row = db.execute(
        f"SELECT {_JOB_COLUMNS} FROM visit_transcript_jobs WHERE audio_id=?",
        (audio_id,),
    ).fetchone()
    if (
        t_row is None
        or j_row is None
        or t_row["state"] != expected_t_state
        or int(t_row["version"]) != int(job["transcript_version"])
        or t_row["model_digest"] != job["config_digest"]
        or int(j_row["attempt"]) != int(job["attempt"])
        or j_row["config_digest"] != job["config_digest"]
        or j_row["diarizer_mode"] != job["diarizer_mode"]
        or j_row["fallback_none_config_digest"] != job.get("fallback_none_config_digest")
        or (expected_t_state == "queued" and (j_row["stage"], j_row["updated_at"]) != (job["stage"], job["updated_at"]))
    ):
        return False, {"reason": "stale_attempt", "stale": True}

    audio_row = _eligible_audio_row(db, audio_id, now_ts)
    if audio_row is None:
        return False, {"reason": "audio_ineligible", "stale": False}
    if int(audio_row["version"]) != int(job["audio_version"]):
        return False, {"reason": "audio_version_changed", "stale": False}
    if int(audio_row["consent_id"]) != int(job["recording_consent_id"]):
        return False, {"reason": "recording_consent_changed", "stale": False}

    # 固定構成（または承認済みフォールバック none 構成）の承認と実体を照合する。
    if use_fallback_none:
        fb_digest = job.get("fallback_none_config_digest")
        if not fb_digest:
            return False, {"reason": "no_approved_fallback", "stale": False}
        verified = verify_pinned_config(
            root,
            fb_digest,
            "none",
            criteria_path=criteria_path,
            now=now_ts,
            macos_version=macos_version,
            arch=arch,
            verify_hashes=verify_hashes,
        )
    else:
        verified = verify_pinned_config(
            root,
            job["config_digest"],
            job["diarizer_mode"],
            criteria_path=criteria_path,
            now=now_ts,
            macos_version=macos_version,
            arch=arch,
            verify_hashes=verify_hashes,
        )
    if verified is None:
        return False, {"reason": "approval_or_entity_invalid", "stale": False}

    check, candidate = verified
    diar_ok = (
        True
        if job["diarizer_mode"] == "none"
        else _diarization_consent_matches(db, audio_row, job["diarization_consent_id"])
    )
    return True, {
        "audio_row": audio_row,
        "approval": check,
        "candidate": candidate,
        "diarization_ok": diar_ok,
        "stale": False,
    }


@contextmanager
def _job_write_tx(
    db, job, *, root, now_fn, expected_t_state, criteria_path, macos_version, arch,
    use_fallback_none=False, allow_fallback=False,
):
    """モデルの内容は排他前に、録音・同意・承認と照合済みファイルの変更は書込み直前に確認する。"""
    def prepare(digest, mode):
        return _prepare_model_check(db, root, digest, mode, macos_version=macos_version, arch=arch)

    fallback = job.get("fallback_none_config_digest")
    recheck = prepare(fallback, "none") if use_fallback_none else prepare(job["config_digest"], job["diarizer_mode"])
    fallback_checked = False
    recheck_fallback = None
    while True:
        with locks.short_db_tx(db):
            now_ts = float(now_fn())
            ok, info = _check_job_preconditions(
                db, job, root=root, now_ts=now_ts, expected_t_state=expected_t_state,
                criteria_path=criteria_path, macos_version=macos_version, arch=arch,
                use_fallback_none=use_fallback_none, verify_hashes=False,
            )
            if ok and not _unchanged(recheck):
                ok, info = False, {"reason": "approval_or_entity_invalid", "stale": False}
            if not (ok and allow_fallback and not use_fallback_none and fallback and not info["diarization_ok"]):
                yield now_ts, ok, info
                return
            if fallback_checked:
                if _unchanged(recheck_fallback):
                    info["fallback"] = verify_pinned_config(
                        root, fallback, "none", criteria_path=criteria_path, now=now_ts,
                        macos_version=macos_version, arch=arch, verify_hashes=False,
                    )
                yield now_ts, ok, info
                return
        # 話者分離の同意が変わったときだけ排他を離れ、代替の実体を一度照合してから全条件を再確認する。
        recheck_fallback = prepare(fallback, "none")
        fallback_checked = True


def _recover_orphans_tx(db, now_ts: float) -> int:
    """共用の台帳ロック下で、孤立した running と実行中工程を回収する。"""
    if not _has_jobs_table(db):
        return 0
    # running の一意制約は v1 と v2 で共通。実行者がいないことを確認できるときだけ v1 も回収する。
    recovered = int("ledger" in locks.held_lock_levels() and transcription.recover_v1_orphan_tx(db))
    orphans = db.execute(
        "SELECT t.audio_id,t.version,t.state,j.attempt "
        "FROM visit_transcripts t "
        "JOIN visit_transcript_jobs j ON j.audio_id=t.audio_id "
        "WHERE t.state='running'"
    ).fetchall()
    for orphan in orphans:
        if _fail_job_tx(
            db,
            audio_id=int(orphan["audio_id"]),
            transcript_version=int(orphan["version"]),
            expected_t_state="running",
            attempt=int(orphan["attempt"]),
            now_ts=now_ts,
            audit_reason="orphan_running",
        ):
            recovered += 1

    # 親行が running でないのにジョブ行だけ実行中工程に残っている不整合も安全に回収する。
    stray = db.execute(
        "SELECT j.audio_id,j.attempt,t.version AS t_version,t.state AS t_state "
        "FROM visit_transcript_jobs j JOIN visit_transcripts t ON t.audio_id=j.audio_id "
        "WHERE j.stage IN ('diarize','asr','align','merge','saving')"
    ).fetchall()
    for item in stray:
        t_state = item["t_state"]
        if t_state in ("ready", "silent"):
            db.execute(
                "UPDATE visit_transcript_jobs SET stage='done',updated_at=? WHERE audio_id=? AND attempt=?",
                (now_ts, item["audio_id"], item["attempt"]),
            )
        elif t_state == "failed":
            db.execute(
                "UPDATE visit_transcript_jobs SET stage='failed',updated_at=? WHERE audio_id=? AND attempt=?",
                (now_ts, item["audio_id"], item["attempt"]),
            )
        elif t_state == "queued":
            if _fail_job_tx(
                db,
                audio_id=int(item["audio_id"]),
                transcript_version=int(item["t_version"]),
                expected_t_state="queued",
                attempt=int(item["attempt"]),
                now_ts=now_ts,
                audit_reason="orphan_stage",
            ):
                recovered += 1
    return recovered


def has_runnable_v2(db, *, now: float | None = None) -> bool:
    """孤立 running または実行可能な queued / 期限到達 deferred ジョブが存在するか。"""
    if not _has_jobs_table(db):
        return False
    now_ts = time.time() if now is None else float(now)
    row = db.execute(
        "SELECT 1 FROM visit_transcript_jobs j "
        "JOIN visit_transcripts t ON t.audio_id=j.audio_id "
        f"WHERE t.state='running' OR ({_DUE_JOB}) LIMIT 1",
        (now_ts,),
    ).fetchone()
    return row is not None


def next_retry_at_v2(db, *, now: float | None = None) -> float | None:
    """期限がまだ来ていない保留のうち、いちばん早い再試行時刻。無ければ None。"""
    if not _has_jobs_table(db):
        return None
    return db.execute(
        "SELECT min(j.next_attempt_at) FROM visit_transcript_jobs j "
        "JOIN visit_transcripts t ON t.audio_id=j.audio_id "
        "WHERE t.state='queued' AND j.stage='deferred' AND j.next_attempt_at>?",
        (time.time() if now is None else float(now),),
    ).fetchone()[0]


def _due_jobs(db, now_ts: float, *, limit: int = -1) -> list[Any]:
    """通常の引取りと資源不足の保留で共用する順序。初回受付が古い（待ち時間が長い）順。"""
    return db.execute(
        f"SELECT {_JOB_COLUMNS_ALIASED}, t.version AS transcript_version, "
        "t.state AS transcript_state, t.model_digest "
        "FROM visit_transcript_jobs j "
        "JOIN visit_transcripts t ON t.audio_id=j.audio_id "
        f"WHERE {_DUE_JOB} ORDER BY t.created_at, j.audio_id LIMIT ?",
        (now_ts, limit),
    ).fetchall()


def claim_next_v2(
    db,
    *,
    root: Path | str = HOME,
    now: float | None = None,
    now_fn: Callable[[], float] = time.time,
    criteria_path: Path | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> dict[str, Any] | None:
    """孤立 running を安全に failed 化し、構成固定済みの待機ジョブを 1 件だけ取得する。"""
    if not _has_jobs_table(db):
        return None
    clock = now_fn if now is None else lambda: float(now)
    now_ts = float(clock())

    _remove_abandoned_temp_dirs(db)
    with locks.short_db_tx(db):
        _recover_orphans_tx(db, now_ts)
        candidates = _due_jobs(db, now_ts)

    for row in candidates:
        job = dict(row)
        with _job_write_tx(
            db, job, root=root, now_fn=clock, expected_t_state="queued",
            criteria_path=criteria_path, macos_version=macos_version, arch=arch, allow_fallback=True,
        ) as (now_ts, ok, info):
            if not ok:
                if not info.get("stale"):
                    _fail_job_tx(
                        db,
                        audio_id=int(job["audio_id"]),
                        transcript_version=int(job["transcript_version"]),
                        expected_t_state="queued",
                        attempt=int(job["attempt"]),
                        now_ts=now_ts,
                        audit_reason=info.get("reason"),
                    )
                continue

            # 話者分離同意が撤回されていた場合、独立承認済み none フォールバックが無ければ即失敗。
            use_fallback_on_claim = False
            if job["diarizer_mode"] != "none" and not info["diarization_ok"]:
                if info.get("fallback") is None:
                    _fail_job_tx(
                        db,
                        audio_id=int(job["audio_id"]),
                        transcript_version=int(job["transcript_version"]),
                        expected_t_state="queued",
                        attempt=int(job["attempt"]),
                        now_ts=now_ts,
                        diarization_state="withdrawn",
                        audit_reason="diarization_withdrawn_no_fallback",
                    )
                    continue
                use_fallback_on_claim = True

            changed = db.execute(
                "UPDATE visit_transcripts SET state='running',version=version+1,updated_at=? "
                "WHERE audio_id=? AND state='queued' AND version=?",
                (now_ts, job["audio_id"], job["transcript_version"]),
            ).rowcount
            if not changed:
                return None

            next_stage = "asr" if (job["diarizer_mode"] == "none" or use_fallback_on_claim) else "diarize"
            next_diar_state = (
                "withdrawn"
                if use_fallback_on_claim
                else ("none" if job["diarizer_mode"] == "none" else "not_run")
            )
            db.execute(
                "UPDATE visit_transcript_jobs "
                "SET stage=?,diarization_state=?,deferred_reason=NULL,next_attempt_at=NULL,updated_at=? "
                "WHERE audio_id=? AND attempt=?",
                (next_stage, next_diar_state, now_ts, job["audio_id"], job["attempt"]),
            )
            _audit(db, int(job["audio_id"]), "running", 0, attempt=int(job["attempt"]))

            claimed = db.execute(
                f"SELECT {_JOB_COLUMNS_ALIASED}, t.version AS transcript_version, "
                "t.state AS transcript_state, t.model_digest "
                "FROM visit_transcript_jobs j "
                "JOIN visit_transcripts t ON t.audio_id=j.audio_id "
                "WHERE j.audio_id=?",
                (job["audio_id"],),
            ).fetchone()
            return dict(claimed) if claimed is not None else None
    return None


def _update_stage_tx(db, job: dict[str, Any], stage: str, now_ts: float, *, diarization_state: str | None = None) -> bool:
    if stage not in JOB_STAGES:
        raise ValueError("invalid_fields")
    with locks.short_db_tx(db):
        t_row = db.execute(
            "SELECT 1 FROM visit_transcripts WHERE audio_id=? AND version=? AND state='running'",
            (job["audio_id"], job["transcript_version"]),
        ).fetchone()
        if t_row is None:
            return False
        if diarization_state is not None:
            changed = db.execute(
                "UPDATE visit_transcript_jobs SET stage=?,diarization_state=?,updated_at=? "
                "WHERE audio_id=? AND attempt=?",
                (stage, diarization_state, now_ts, job["audio_id"], job["attempt"]),
            ).rowcount
        else:
            changed = db.execute(
                "UPDATE visit_transcript_jobs SET stage=?,updated_at=? WHERE audio_id=? AND attempt=?",
                (stage, now_ts, job["audio_id"], job["attempt"]),
            ).rowcount
        return bool(changed)


def _check_resource_deferral(resource_checker: Callable[[], Any] | None) -> str | None:
    if resource_checker is None:
        return None
    try:
        res = resource_checker()
    except locks.AudioDeferred as exc:
        return exc.code
    if res is None or res is True:
        return None
    if isinstance(res, locks.Deferral):
        return res.code
    if isinstance(res, str) and res:
        return res
    return locks.DEFER_UNVERIFIABLE


def _asr_aligner_compatible(
    cand_a: audio_registry.AudioCandidate,
    cand_b: audio_registry.AudioCandidate,
) -> bool:
    """2 構成の ASR・aligner 設定と実体成果物が完全一致するか判定する。"""
    if cand_a.asr != cand_b.asr or cand_a.aligner != cand_b.aligner:
        return False
    if cand_a.device_policy != cand_b.device_policy:
        return False
    return _artifacts_without(cand_a, ("diarizer_",)) == _artifacts_without(cand_b, ("diarizer_",))


def _artifacts_without(
    cand: audio_registry.AudioCandidate, role_prefixes: tuple[str, ...],
) -> list[tuple[str, str, str, int, bool]]:
    return sorted(
        (a.role, a.relpath, a.sha256, a.size, a.executable)
        for a in cand.artifacts
        if not a.role.startswith(role_prefixes)
    )


def _can_show_by_segment(
    current: audio_registry.AudioCandidate,
    fallback: audio_registry.AudioCandidate,
) -> bool:
    """時刻補正に失敗した認識結果を、時刻補正の無い構成の区間表示として保存できるか判定する。"""
    if fallback.aligner.get("method", "none") != "none":
        return False
    if current.asr != fallback.asr or current.device_policy != fallback.device_policy:
        return False
    prefixes = ("diarizer_", "aligner_")
    return _artifacts_without(current, prefixes) == _artifacts_without(fallback, prefixes)


def _merge_stages(
    asr_rows: list[dict[str, Any]],
    align_rows: list[dict[str, Any]] | None,
    diarize_rows: list[dict[str, Any]] | None,
    total_samples: int,
    merge_rule: dict[str, Any],
    *,
    aligner_used: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """asr・align・diarize を承認済み構成の規則で統合し、発言番号 n と文字を不変保持する。"""
    segments = [
        {
            "n": int(row["n"]),
            "start_sample": int(row["start_sample"]),
            "end_sample": int(row["end_sample"]),
            "text": str(row["text"]),
        }
        for row in asr_rows
    ]
    if diarize_rows is None:
        return segments, [], "none"

    merged = audio_merge.merge_by_rule(
        segments, align_rows, diarize_rows, total_samples, merge_rule, aligner_used=aligner_used)
    if not audio_merge.verify_text_invariance(segments, merged):
        raise ValueError("invalid_fields")
    spans = [sp.to_store_dict() for sp in merged.spans]
    any_identified = any(sp["kind"] != "unknown" for sp in spans)
    return segments, spans, ("ready" if any_identified else "unknown")


def _stage_artifact(candidate: audio_registry.AudioCandidate, stage: str, role: str) -> audio_registry.ArtifactSpec:
    """工程へ渡す成果物を役割で選ぶ。別の役割の成果物で代えない。"""
    artifact = next((a for a in candidate.artifacts if a.role == role and not a.executable), None)
    if artifact is None:
        raise isolation.AudioIsolationError("audio_entity_changed", stage=stage)
    return artifact


def _generation_dir(root: Path, candidate: audio_registry.AudioCandidate) -> Path:
    return (Path(root).resolve() / audio_registry.V2_GENERATIONS_REL / candidate.generation_id).resolve()


def _generation_stage_command(
    root: Path,
    stage: str,
    candidate: audio_registry.AudioCandidate,
    *,
    sandbox: str | None = None,
    platform_name: str | None = None,
) -> Callable[[Path], list[str]]:
    """世代の実行物・モデルを照合し、子ごとの作業領域が決まってから隔離コマンドを組む。"""
    target_platform = sys.platform if platform_name is None else platform_name
    sandbox_bin = transcription_engine.SANDBOX if sandbox is None else sandbox
    if stage not in isolation.STAGE_LIMITS or target_platform != "darwin" or not os.access(sandbox_bin, os.X_OK):
        raise ValueError("invalid_fields")

    role_prefix = {"diarize": "diarizer", "asr": "asr", "align": "aligner"}[stage]
    engine_art = audio_registry.stage_engine(candidate.artifacts, stage)
    model_art = _stage_artifact(candidate, stage, f"{role_prefix}_weights")
    if engine_art is None:
        raise isolation.AudioIsolationError("audio_entity_changed", stage=stage)

    entity_ok, _reason = audio_registry.verify_runtime_entity(root, candidate.config_digest)
    if not entity_ok:
        raise isolation.AudioIsolationError("audio_entity_changed", stage=stage)

    gen_dir = _generation_dir(root, candidate)
    engine_path = gen_dir / engine_art.relpath
    model_path = gen_dir / model_art.relpath
    readonly = []
    for artifact in candidate.artifacts:
        target = gen_dir / artifact.relpath
        if gen_dir not in target.parents or target.resolve() != target or not target.is_file():
            raise isolation.AudioIsolationError("audio_entity_changed", stage=stage)
        if target != engine_path:
            readonly.append(str(target))

    def command(workdir: Path) -> list[str]:
        if workdir.resolve().is_relative_to(gen_dir):
            raise ValueError("invalid_fields")
        profile = audio_probe.build_sandbox_profile(
            str(engine_path), tuple(readonly), workdir, allow_readonly_dirs=False,
        )
        return [sandbox_bin, "-p", profile, str(engine_path), str(model_path), *isolation.stage_arguments(stage)]

    return command


def stage_settings(stage: str, candidate: audio_registry.AudioCandidate) -> dict[str, Any]:
    """承認済み構成のうち、工程の子プロセスへ渡す設定。"""
    block = {"diarize": candidate.diarizer, "asr": candidate.asr, "align": candidate.aligner}[stage]
    settings_payload = {**block, "device_policy": candidate.device_policy}
    if stage != "diarize":
        settings_payload["language"] = isolation.LANGUAGE
    return settings_payload


def _align_request(
    tokens: list[dict[str, Any]], *, start_sample: int = 0, first_segment: int = 0,
) -> dict[str, Any]:
    """時刻補正の子プロセスへ渡す、分割位置と時刻を求める語。発言番号は分割内の番号へ直す。"""
    return {
        "window": {
            "start_sample": start_sample,
            "max_samples": isolation.ALIGN_WINDOW_MAX_SAMPLES,
            "pad_samples": isolation.ALIGN_PAD_SAMPLES,
        },
        "tokens": [
            {
                "segment_n": token["segment_n"] - first_segment,
                "char_start": token["char_start"],
                "char_end": token["char_end"],
            }
            for token in tokens
        ],
    }


def run_candidate_stage(
    root: Path,
    stage: str,
    candidate: audio_registry.AudioCandidate,
    *,
    total_samples: int,
    budget: isolation.StageBudget,
    temp_root: Path | None,
    pcm_source: Any = None,
    read_samples: Callable[[int, int], bytes] | None = None,
    asr_rows: list[dict[str, Any]] | None = None,
    current: Callable[[], bool] = lambda: True,
    launch_guard: Callable[[], Any] = nullcontext,
    verify_entity: Callable[[str], None] | None = None,
    on_child: Callable[[int | None], None] | None = None,
    synthetic_probe: bool = False,
) -> StageOutput:
    """登録済み構成の 1 工程を、構成の設定と分割条件で実行する。評価と本番が同じ経路を通る。"""
    argv = _generation_stage_command(root, stage, candidate)
    deadline, output_limit = budget.limits(stage)
    stage_config = stage_settings(stage, candidate)

    # 短い合成音は発話区間に分けずに渡し、発言や話者が 0 件でも応答を検査する。
    if stage == "asr" and not synthetic_probe and candidate.asr.get("method") in audio_asr.ASR_CANDIDATE_SPECS:
        window_sec = (candidate.asr.get("segmentation") or {}).get("window_sec")
        chunking = {} if window_sec is None else {"max_chunk_samples": round(window_sec * isolation.SAMPLE_RATE)}
        asr_res = audio_asr.run_asr(
            pcm_source,
            total_samples,
            candidate_id=str(candidate.asr["method"]),
            read_samples=read_samples,
            command_for_chunk=lambda _plan, _spec: argv,
            stage_settings=stage_config,
            output_limit=output_limit,
            budget=budget,
            deadline=deadline,
            current=current,
            launch_guard=launch_guard,
            verify_entity=verify_entity,
            on_child=on_child,
            temp_root=temp_root,
            **chunking,
        )
        return StageOutput(
            rows=asr_res.segments_list(),
            released=bool(asr_res.auxiliary.get("released", True)),
            output_bytes=int(asr_res.auxiliary.get("stage_output_bytes", 0)),
        )

    if stage == "align":
        rows = asr_rows or []
        dictionary = _stage_artifact(candidate, stage, "aligner_dictionary")
        spent = 0

        def _align_window(window, window_pcm: bytes, tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
            nonlocal spent
            first = window.segment_indices[0]
            start = window.window_start_sample
            aligned, size = isolation.run_stage(
                stage,
                window_pcm,
                window.sample_count,
                argv,
                deadline=deadline,
                current=current,
                launch_guard=launch_guard,
                verify_entity=verify_entity,
                on_child=on_child,
                output_limit=output_limit - spent,
                budget=budget,
                allow_empty=synthetic_probe,
                # 5 分を超える発言は分割の終わりで切る。はみ出した語は時刻なしで残る。
                asr_rows=[
                    {
                        "n": idx - first,
                        "start_sample": rows[idx]["start_sample"] - start,
                        "end_sample": min(rows[idx]["end_sample"] - start, window.sample_count),
                        "text": rows[idx]["text"],
                    }
                    for idx in window.segment_indices
                ],
                settings=stage_config,
                align_input=_align_request(tokens, start_sample=start, first_segment=first),
                temp_root=temp_root,
            )
            spent += size
            return [{**row, "segment_n": row["segment_n"] + first} for row in aligned]

        aligned = audio_asr.run_forced_alignment(
            rows,
            pcm_source,
            total_samples,
            asr_release_report=isolation.clear_unreleased_handles(),
            dictionary_path=_generation_dir(root, candidate) / dictionary.relpath,
            dictionary_sha256=dictionary.sha256,
            read_samples=read_samples,
            align_runner=_align_window,
            deadline=deadline,
            current=current,
        )
        if not aligned.report["dictionary_verified"]:
            # 使えない辞書のまま、全語を時刻なしにして成功扱いにしない。
            raise audio_asr.AudioAlignError("align_dictionary_missing")
        return StageOutput(rows=[dict(word) for word in aligned.words], output_bytes=spent)

    stage_rows, out_bytes = isolation.run_stage(
        stage,
        pcm_source,
        total_samples,
        argv,
        deadline=deadline,
        current=current,
        launch_guard=launch_guard,
        verify_entity=verify_entity,
        on_child=on_child,
        output_limit=output_limit,
        budget=budget,
        allow_empty=synthetic_probe,
        read_samples=read_samples,
        settings=stage_config,
        temp_root=temp_root,
    )
    return StageOutput(rows=stage_rows, output_bytes=out_bytes)


def check_candidate_stages(
    root: Path, candidate: audio_registry.AudioCandidate, pcm: bytes, *, timeout_s: float,
) -> None:
    """切替の直前に、構成が使う全工程へ短い合成音声を渡し、本番と同じ取り決めで応答することを確かめる。

    合成音声は発話ではないので、文字起こし・単語の時刻付け・話者分離の各工程で 0 件の応答を認める。
    呼び出し元は画面サーバーの待ち受けの中なので、全工程を合わせて ``timeout_s`` で打ち切る。
    """
    samples = len(pcm) // audio.SAMPLE_BYTES
    probe_rows = [{"n": 0, "start_sample": 0, "end_sample": samples, "text": "確認"}]
    stages = ["asr"]
    if candidate.aligner.get("method", "none") != "none":
        stages.append("align")
    if candidate.diarizer.get("method", "none") != "none":
        stages.append("diarize")
    budget = isolation.StageBudget.start(timeout_s=timeout_s)
    for stage in stages:
        run_candidate_stage(
            root, stage, candidate, total_samples=samples, budget=budget, temp_root=None,
            pcm_source=pcm, asr_rows=probe_rows if stage == "align" else None, synthetic_probe=True,
        )
        budget.check_deadline(stage)


def _default_stage_runner(root: Path, stage: str, ctx: StageContext) -> StageOutput:
    """既定の隔離工程アダプター（世代別実体を起動の直前に照合し、共通の経路で実行する）。"""
    if stage == "align" and ctx.candidate.aligner.get("method", "none") == "none":
        return StageOutput(rows=[], released=True, output_bytes=0)

    def _verify(_stage: str) -> None:
        ok = _verify_entity(root, ctx.config_digest, ctx.diarizer_mode)
        if ok is None:
            raise isolation.AudioIsolationError("audio_entity_changed", stage=_stage)

    return run_candidate_stage(
        root,
        stage,
        ctx.candidate,
        total_samples=ctx.total_samples,
        budget=ctx.budget,
        temp_root=ctx.temp_dir,
        read_samples=ctx.read_samples,
        asr_rows=ctx.asr_rows,
        current=ctx.is_current,
        launch_guard=ctx.launch_guard,
        verify_entity=_verify,
    )


def _invoke_stage(
    stage: str,
    ctx: StageContext,
    *,
    root: Path,
    db,
    stage_runner: Callable[[str, StageContext], Any] | None,
) -> StageOutput:
    """1 工程を推論フェーズ内で実行し、終了後の解放確認までを完結させる。"""
    output_before = ctx.budget.output_left
    with locks.inference_phase(db):
        raw = (
            _default_stage_runner(root, stage, ctx)
            if stage_runner is None
            else stage_runner(stage, ctx)
        )
    if isinstance(raw, StageOutput):
        output = raw
    elif isinstance(raw, list):
        output = StageOutput(rows=raw, released=True)
    else:
        raise isolation.AudioIsolationError("audio_stage_failed", stage=stage)

    # 工程終了後の解放確認: 未解放ハンドルが残っていれば次工程を起動させない。
    if not output.released:
        raise isolation.AudioReleasePending(output.pending_reasons, stage=stage)
    release_report = isolation.clear_unreleased_handles()
    if not release_report.released:
        raise isolation.AudioReleasePending(release_report.pending_reasons, stage=stage)
    # 隔離処理で受信時に計上した分を除き、差し替えたランナーが報告した残りだけを加える。
    received = output_before - ctx.budget.output_left
    ctx.budget.spend(stage, max(0, output.output_bytes - received))
    return output


def _make_attempt_temp_dir(db, audio_id: int, attempt: int) -> Path:
    base = audio.root_for(db).parent / V2_TMP_DIR_NAME
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(base, 0o700)
    temp_dir = Path(tempfile.mkdtemp(prefix=f"job_{audio_id}_{attempt}_", dir=str(base)))
    os.chmod(temp_dir, 0o700)
    return temp_dir


def _cleanup_attempt_temp_dir(temp_dir: Path | None) -> None:
    if temp_dir is not None and os.path.lexists(temp_dir):
        with suppress(OSError):
            shutil.rmtree(temp_dir, ignore_errors=True)


def _remove_abandoned_temp_dirs(db) -> None:
    """異常終了で残った工程の一時領域を消す。台帳ロックの保持者以外は何もしない（実行中の領域かもしれない）。"""
    if "ledger" not in locks.held_lock_levels():
        return
    base = audio.root_for(db).parent / V2_TMP_DIR_NAME
    if base.is_symlink():
        return
    with suppress(OSError):
        for entry in base.glob("job_*"):
            if not entry.is_symlink():
                _cleanup_attempt_temp_dir(entry)


def run_job_v2(
    db,
    job: dict[str, Any],
    *,
    root: Path | str = HOME,
    stage_runner: Callable[[str, StageContext], Any] | None = None,
    host_lock_ctx: Any = None,
    resource_checker: Callable[[], Any] | None = None,
    stopped: Callable[[], bool] = lambda: False,
    now_fn: Callable[[], float] = time.time,
    criteria_path: Path | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
    max_defer_count: int | None = MAX_DEFER_COUNT,
) -> dict[str, Any]:
    """確保済み v2 ジョブを ``diarize -> 解放確認 -> asr -> 解放確認 -> align -> merge`` で逐次実行する。"""
    root_path = Path(root)
    audio_id = int(job["audio_id"])
    attempt = int(job["attempt"])
    transcript_version = int(job["transcript_version"])
    attempt_temp_dir: Path | None = None

    def _defer(code: str) -> dict[str, Any]:
        with locks.short_db_tx(db):
            return _defer_job_tx(
                db,
                audio_id=audio_id,
                transcript_version=transcript_version,
                expected_t_state="running",
                attempt=attempt,
                reason_code=code,
                now_ts=float(now_fn()),
                max_defer_count=max_defer_count,
            )

    def _fail(reason: str, *, diar_state: str | None = None) -> dict[str, Any]:
        with locks.short_db_tx(db):
            ok = _fail_job_tx(
                db,
                audio_id=audio_id,
                transcript_version=transcript_version,
                expected_t_state="running",
                attempt=attempt,
                now_ts=float(now_fn()),
                diarization_state=diar_state,
                audit_reason=reason,
            )
        return {
            "status": "failed" if ok else "stale",
            "audio_id": audio_id,
            "reason": reason,
            "diarization_state": diar_state,
        }

    def _resolve_fallback_none(now_ts: float) -> tuple[approval.ApprovalCheck, audio_registry.AudioCandidate] | None:
        fb_digest = job.get("fallback_none_config_digest")
        if not fb_digest:
            return None
        return verify_pinned_config(
            root_path,
            fb_digest,
            "none",
            criteria_path=criteria_path,
            now=now_ts,
            macos_version=macos_version,
            arch=arch,
        )

    # 推論開始前に DB トランザクションを握っていないことを保証する。
    locks.assert_no_db_transaction(db)

    try:
        lock_cm = (
            nullcontext()
            if host_lock_ctx is None
            else (host_lock_ctx() if callable(host_lock_ctx) else host_lock_ctx)
        )
        with lock_cm:
            defer_code = _check_resource_deferral(resource_checker)
            if defer_code is not None:
                return _defer(defer_code)

            if stopped():
                return _fail("stopped")

            now_ts = float(now_fn())
            ok, info = _check_job_preconditions(
                db,
                job,
                root=root_path,
                now_ts=now_ts,
                expected_t_state="running",
                criteria_path=criteria_path,
                macos_version=macos_version,
                arch=arch,
            )
            if not ok:
                if info.get("stale"):
                    return {"status": "stale", "audio_id": audio_id, "reason": info.get("reason")}
                return _fail(str(info.get("reason") or "precondition_failed"))

            audio_row = info["audio_row"]
            active_candidate = info["candidate"]
            total_samples = int(audio_row["samples"])

            def _read_chunk(offset: int, count: int) -> bytes:
                return audio.read_samples(db, audio_row, offset, count)

            # 全無音はチャンク走査のみで判定し、重い子プロセスを起動しない。
            scanned_samples, nonzero = isolation.scan_pcm(
                None, total_samples=total_samples, read_samples=_read_chunk,
            )
            if scanned_samples != total_samples:
                return _fail("pcm_size_mismatch")

            if not nonzero:
                with _job_write_tx(
                    db, job, root=root_path, now_fn=now_fn, expected_t_state="running",
                    criteria_path=criteria_path, macos_version=macos_version, arch=arch,
                ) as (save_now, save_ok, save_info):
                    if stopped():
                        _fail_job_tx(
                            db,
                            audio_id=audio_id,
                            transcript_version=transcript_version,
                            expected_t_state="running",
                            attempt=attempt,
                            now_ts=float(now_fn()),
                            audit_reason="stopped",
                        )
                        return {"status": "failed", "audio_id": audio_id, "reason": "stopped"}
                    if not save_ok:
                        if save_info.get("stale"):
                            return {"status": "stale", "audio_id": audio_id, "reason": save_info.get("reason")}
                        _fail_job_tx(
                            db,
                            audio_id=audio_id,
                            transcript_version=transcript_version,
                            expected_t_state="running",
                            attempt=attempt,
                            now_ts=save_now,
                            audit_reason=save_info.get("reason"),
                        )
                        return {"status": "failed", "audio_id": audio_id, "reason": save_info.get("reason")}
                    changed = db.execute(
                        "UPDATE visit_transcripts SET state='silent',version=version+1,segment_count=0,updated_at=? "
                        "WHERE audio_id=? AND version=? AND state='running'",
                        (save_now, audio_id, transcript_version),
                    ).rowcount
                    if not changed:
                        return {"status": "stale", "audio_id": audio_id, "reason": "stale_attempt"}
                    silent_diar_state = (
                        "withdrawn"
                        if (job["diarizer_mode"] != "none" and not save_info["diarization_ok"])
                        else "none"
                    )
                    db.execute(
                        "UPDATE visit_transcript_jobs "
                        "SET stage='done',diarization_state=?,deferred_reason=NULL,next_attempt_at=NULL,updated_at=? "
                        "WHERE audio_id=? AND attempt=?",
                        (silent_diar_state, save_now, audio_id, attempt),
                    )
                    _audit(db, audio_id, "silent", 0, attempt=attempt, diarization_state=silent_diar_state)
                return {
                    "status": "silent",
                    "audio_id": audio_id,
                    "transcript_version": transcript_version + 1,
                    "diarization_state": silent_diar_state,
                }

            attempt_temp_dir = _make_attempt_temp_dir(db, audio_id, attempt)
            # 全工程（やり直しの文字起こしを含む）で 1 つの期限と出力上限を分け合う。
            budget = isolation.StageBudget.start()

            use_fallback_none = False
            diar_outcome = "none" if job["diarizer_mode"] == "none" else "not_run"
            effective_config_digest = str(job["config_digest"])
            effective_diarizer_mode = str(job["diarizer_mode"])
            effective_candidate = active_candidate
            diarize_rows: list[dict[str, Any]] | None = None

            def _is_current_factory(
                fallback_flag: bool,
                *,
                require_diarization: bool = False,
            ) -> Callable[[], bool]:
                def _cur() -> bool:
                    if stopped():
                        return False
                    cur_ok, cur_info = _check_job_preconditions(
                        db,
                        job,
                        root=root_path,
                        now_ts=float(now_fn()),
                        expected_t_state="running",
                        criteria_path=criteria_path,
                        macos_version=macos_version,
                        arch=arch,
                        use_fallback_none=fallback_flag,
                        verify_hashes=False,
                    )
                    if not cur_ok:
                        return False
                    if require_diarization and not cur_info.get("diarization_ok"):
                        return False
                    return True
                return _cur

            # ---- 工程 1: diarize -> 解放確認 ----
            if job["diarizer_mode"] != "none":
                if not info["diarization_ok"]:
                    fb = _resolve_fallback_none(now_ts)
                    if fb is None:
                        return _fail("diarization_withdrawn_no_fallback", diar_state="withdrawn")
                    use_fallback_none = True
                    diar_outcome = "withdrawn"
                    effective_config_digest = fb[0].config_digest
                    effective_diarizer_mode = "none"
                    effective_candidate = fb[1]
                else:
                    defer_code = _check_resource_deferral(resource_checker)
                    if defer_code is not None:
                        return _defer(defer_code)
                    if not _update_stage_tx(db, job, "diarize", float(now_fn())):
                        return {"status": "stale", "audio_id": audio_id, "reason": "stale_attempt"}

                    diar_ctx = StageContext(
                        stage="diarize",
                        audio_id=audio_id,
                        attempt=attempt,
                        total_samples=total_samples,
                        config_digest=effective_config_digest,
                        diarizer_mode=effective_diarizer_mode,
                        candidate=effective_candidate,
                        read_samples=_read_chunk,
                        asr_rows=None,
                        diarize_rows=None,
                        temp_dir=attempt_temp_dir,
                        is_current=_is_current_factory(False, require_diarization=True),
                        launch_guard=lambda: store.transaction(db),
                        budget=budget,
                    )
                    try:
                        diar_out = _invoke_stage(
                            "diarize", diar_ctx, root=root_path, db=db, stage_runner=stage_runner,
                        )
                        diarize_rows = isolation.validate_diarize(
                            diar_out.rows, total_samples, allow_empty=False,
                        )
                        diar_outcome = "ready"
                    except locks.AudioDeferred as exc:
                        return _defer(exc.code)
                    except isolation.AudioReleasePending:
                        return _defer("audio_release_pending")
                    except Exception:
                        # 停止要求・録音同意失効・期限到達等は分離単独失敗ではない。
                        if stopped():
                            return _fail("stopped", diar_state="failed")
                        recheck_now = float(now_fn())
                        rec_ok, rec_info = _check_job_preconditions(
                            db,
                            job,
                            root=root_path,
                            now_ts=recheck_now,
                            expected_t_state="running",
                            criteria_path=criteria_path,
                            macos_version=macos_version,
                            arch=arch,
                        )
                        if not rec_ok:
                            if rec_info.get("stale"):
                                return {"status": "stale", "audio_id": audio_id, "reason": rec_info.get("reason")}
                            return _fail(str(rec_info.get("reason") or "precondition_failed"), diar_state="failed")

                        fb = _resolve_fallback_none(recheck_now)
                        if fb is None:
                            return _fail("diarize_failed_no_fallback", diar_state="failed")
                        use_fallback_none = True
                        diar_outcome = "withdrawn" if not rec_info["diarization_ok"] else "failed"
                        effective_config_digest = fb[0].config_digest
                        effective_diarizer_mode = "none"
                        effective_candidate = fb[1]
                        diarize_rows = None

            # ---- 工程 2: asr -> 解放確認 ----
            if stopped():
                return _fail("stopped")
            now_ts = float(now_fn())
            ok, info = _check_job_preconditions(
                db,
                job,
                root=root_path,
                now_ts=now_ts,
                expected_t_state="running",
                criteria_path=criteria_path,
                macos_version=macos_version,
                arch=arch,
                use_fallback_none=use_fallback_none,
            )
            if not ok:
                if info.get("stale"):
                    return {"status": "stale", "audio_id": audio_id, "reason": info.get("reason")}
                return _fail(str(info.get("reason") or "precondition_failed"))
            if diar_outcome == "ready" and not info["diarization_ok"]:
                diarize_rows = None
                fb = _resolve_fallback_none(now_ts)
                if fb is None:
                    return _fail("diarization_withdrawn_no_fallback", diar_state="withdrawn")
                use_fallback_none = True
                diar_outcome = "withdrawn"
                effective_config_digest = fb[0].config_digest
                effective_diarizer_mode = "none"
                effective_candidate = fb[1]

            defer_code = _check_resource_deferral(resource_checker)
            if defer_code is not None:
                return _defer(defer_code)
            if not _update_stage_tx(
                db, job, "asr", now_ts,
                diarization_state=(diar_outcome if diar_outcome in ("failed", "withdrawn") else None),
            ):
                return {"status": "stale", "audio_id": audio_id, "reason": "stale_attempt"}

            asr_ctx = StageContext(
                stage="asr",
                audio_id=audio_id,
                attempt=attempt,
                total_samples=total_samples,
                config_digest=effective_config_digest,
                diarizer_mode=effective_diarizer_mode,
                candidate=effective_candidate,
                read_samples=_read_chunk,
                asr_rows=None,
                diarize_rows=diarize_rows,
                temp_dir=attempt_temp_dir,
                is_current=_is_current_factory(use_fallback_none),
                launch_guard=lambda: store.transaction(db),
                budget=budget,
            )
            try:
                asr_out = _invoke_stage(
                    "asr", asr_ctx, root=root_path, db=db, stage_runner=stage_runner,
                )
                # 非ゼロ音声での空出力は必ず失敗させる（allow_empty=False）。
                asr_rows = isolation.validate_asr(asr_out.rows, total_samples, allow_empty=False)
                for row in asr_rows:
                    if not isolation.span_has_nonzero(
                        None,
                        int(row["start_sample"]),
                        int(row["end_sample"]),
                        total_samples=total_samples,
                        read_samples=_read_chunk,
                    ):
                        raise ValueError("invalid_fields")
            except locks.AudioDeferred as exc:
                return _defer(exc.code)
            except isolation.AudioReleasePending:
                return _defer("audio_release_pending")
            except Exception:
                return _fail("asr_failed", diar_state=(diar_outcome if diar_outcome in ("failed", "withdrawn") else None))

            # ---- 工程 3: align -> 解放確認 ----
            if stopped():
                return _fail("stopped")
            now_ts = float(now_fn())
            ok, info = _check_job_preconditions(
                db,
                job,
                root=root_path,
                now_ts=now_ts,
                expected_t_state="running",
                criteria_path=criteria_path,
                macos_version=macos_version,
                arch=arch,
                use_fallback_none=use_fallback_none,
            )
            if not ok:
                if info.get("stale"):
                    return {"status": "stale", "audio_id": audio_id, "reason": info.get("reason")}
                return _fail(str(info.get("reason") or "precondition_failed"))
            if diar_outcome == "ready" and not info["diarization_ok"]:
                diarize_rows = None
                fb = _resolve_fallback_none(now_ts)
                if fb is None:
                    return _fail("diarization_withdrawn_no_fallback", diar_state="withdrawn")
                prev_candidate = effective_candidate
                use_fallback_none = True
                diar_outcome = "withdrawn"
                effective_config_digest = fb[0].config_digest
                effective_diarizer_mode = "none"
                effective_candidate = fb[1]
                if not _asr_aligner_compatible(prev_candidate, effective_candidate):
                    # ASR 構成が異なる none フォールバックでは、元の ASR 出力を流用せず none 構成で再認識する。
                    defer_code = _check_resource_deferral(resource_checker)
                    if defer_code is not None:
                        return _defer(defer_code)
                    if not _update_stage_tx(db, job, "asr", now_ts, diarization_state="withdrawn"):
                        return {"status": "stale", "audio_id": audio_id, "reason": "stale_attempt"}
                    rerun_asr_ctx = StageContext(
                        stage="asr",
                        audio_id=audio_id,
                        attempt=attempt,
                        total_samples=total_samples,
                        config_digest=effective_config_digest,
                        diarizer_mode=effective_diarizer_mode,
                        candidate=effective_candidate,
                        read_samples=_read_chunk,
                        asr_rows=None,
                        diarize_rows=None,
                        temp_dir=attempt_temp_dir,
                        is_current=_is_current_factory(True),
                        launch_guard=lambda: store.transaction(db),
                        budget=budget,
                    )
                    try:
                        asr_out = _invoke_stage(
                            "asr", rerun_asr_ctx, root=root_path, db=db, stage_runner=stage_runner,
                        )
                        asr_rows = isolation.validate_asr(asr_out.rows, total_samples, allow_empty=False)
                        for row in asr_rows:
                            if not isolation.span_has_nonzero(
                                None,
                                int(row["start_sample"]),
                                int(row["end_sample"]),
                                total_samples=total_samples,
                                read_samples=_read_chunk,
                            ):
                                raise ValueError("invalid_fields")
                    except locks.AudioDeferred as exc:
                        return _defer(exc.code)
                    except isolation.AudioReleasePending:
                        return _defer("audio_release_pending")
                    except Exception:
                        return _fail("asr_failed", diar_state="withdrawn")

            defer_code = _check_resource_deferral(resource_checker)
            if defer_code is not None:
                return _defer(defer_code)
            if not _update_stage_tx(db, job, "align", now_ts):
                return {"status": "stale", "audio_id": audio_id, "reason": "stale_attempt"}

            align_rows: list[dict[str, Any]] = []
            align_configured = effective_candidate.aligner.get("method", "none") != "none"
            if align_configured or stage_runner is not None:
                align_ctx = StageContext(
                    stage="align",
                    audio_id=audio_id,
                    attempt=attempt,
                    total_samples=total_samples,
                    config_digest=effective_config_digest,
                    diarizer_mode=effective_diarizer_mode,
                    candidate=effective_candidate,
                    read_samples=_read_chunk,
                    asr_rows=asr_rows,
                    diarize_rows=diarize_rows,
                    temp_dir=attempt_temp_dir,
                    is_current=_is_current_factory(use_fallback_none),
                    launch_guard=lambda: store.transaction(db),
                    budget=budget,
                )
                try:
                    align_out = _invoke_stage(
                        "align", align_ctx, root=root_path, db=db, stage_runner=stage_runner,
                    )
                    align_rows = isolation.validate_align(
                        align_out.rows,
                        total_samples,
                        asr_rows=asr_rows,
                        allow_empty=True,
                    )
                except locks.AudioDeferred as exc:
                    return _defer(exc.code)
                except isolation.AudioReleasePending:
                    return _defer("audio_release_pending")
                except Exception as exc:
                    # 時刻補正の実行失敗・工程の時間切れだけは、時刻補正の無い承認構成があれば区間の文字を残す。
                    # 全体の期限切れ・成果物の破損・取消し・承認の失効は失敗のままにする。
                    fb = None
                    if (diar_outcome == "ready" and not stopped() and time.monotonic() < budget.deadline
                            and getattr(exc, "code", "") in ("audio_stage_failed", "audio_deadline_exceeded")):
                        now_ts = float(now_fn())
                        if _check_job_preconditions(
                            db, job, root=root_path, now_ts=now_ts, expected_t_state="running",
                            criteria_path=criteria_path, macos_version=macos_version, arch=arch,
                        )[0]:
                            fb = _resolve_fallback_none(now_ts)
                    if fb is None or not _can_show_by_segment(effective_candidate, fb[1]):
                        return _fail(
                            "align_failed",
                            diar_state=(diar_outcome if diar_outcome in ("failed", "withdrawn") else None),
                        )
                    # 例外で終わった工程は解放確認を通っていないので、確認できるまで区間表示へ進まない。
                    if not isolation.clear_unreleased_handles().released:
                        return _defer("audio_release_pending")
                    use_fallback_none = True
                    diar_outcome = "failed"
                    effective_config_digest = fb[0].config_digest
                    effective_diarizer_mode = "none"
                    effective_candidate = fb[1]
                    diarize_rows = None

            # ---- 工程 4: merge ----
            if stopped():
                return _fail("stopped")
            now_ts = float(now_fn())
            if not _update_stage_tx(db, job, "merge", now_ts):
                return {"status": "stale", "audio_id": audio_id, "reason": "stale_attempt"}

            segments, speaker_spans, merged_diar_state = _merge_stages(
                asr_rows,
                align_rows,
                diarize_rows if diar_outcome == "ready" else None,
                total_samples,
                effective_candidate.merge_rule,
                aligner_used=effective_candidate.aligner.get("method", "none") != "none",
            )
            if diar_outcome == "ready":
                final_diar_state = merged_diar_state
            else:
                final_diar_state = diar_outcome

            # ---- 工程 5: saving（単一の短い DB トランザクションで原子保存）----
            with _job_write_tx(
                db, job, root=root_path, now_fn=now_fn, expected_t_state="running",
                criteria_path=criteria_path, macos_version=macos_version, arch=arch,
                use_fallback_none=use_fallback_none, allow_fallback=final_diar_state in ("ready", "unknown"),
            ) as (save_now, save_ok, save_info):
                if stopped():
                    _fail_job_tx(
                        db,
                        audio_id=audio_id,
                        transcript_version=transcript_version,
                        expected_t_state="running",
                        attempt=attempt,
                        now_ts=save_now,
                        audit_reason="stopped",
                    )
                    return {"status": "failed", "audio_id": audio_id, "reason": "stopped"}

                if not save_ok:
                    if save_info.get("stale"):
                        return {"status": "stale", "audio_id": audio_id, "reason": save_info.get("reason")}
                    _fail_job_tx(
                        db,
                        audio_id=audio_id,
                        transcript_version=transcript_version,
                        expected_t_state="running",
                        attempt=attempt,
                        now_ts=save_now,
                        audit_reason=save_info.get("reason"),
                    )
                    return {"status": "failed", "audio_id": audio_id, "reason": save_info.get("reason")}

                # 保存直前の話者分離同意再確認（撤回と保存の競合で派生結果を 1 行も残さない）。
                save_diar_spans = False
                if final_diar_state in ("ready", "unknown"):
                    if not save_info["diarization_ok"]:
                        speaker_spans = []
                        fb = save_info.get("fallback")
                        if fb is None:
                            _fail_job_tx(
                                db,
                                audio_id=audio_id,
                                transcript_version=transcript_version,
                                expected_t_state="running",
                                attempt=attempt,
                                now_ts=save_now,
                                diarization_state="withdrawn",
                                audit_reason="diarization_withdrawn_before_save",
                            )
                            return {
                                "status": "failed",
                                "audio_id": audio_id,
                                "reason": "diarization_withdrawn_before_save",
                                "diarization_state": "withdrawn",
                            }
                        if not _asr_aligner_compatible(effective_candidate, fb[1]):
                            _fail_job_tx(
                                db,
                                audio_id=audio_id,
                                transcript_version=transcript_version,
                                expected_t_state="running",
                                attempt=attempt,
                                now_ts=save_now,
                                diarization_state="withdrawn",
                                audit_reason="diarization_withdrawn_asr_mismatch",
                            )
                            return {
                                "status": "failed",
                                "audio_id": audio_id,
                                "reason": "diarization_withdrawn_asr_mismatch",
                                "diarization_state": "withdrawn",
                            }
                        effective_config_digest = fb[0].config_digest
                        effective_diarizer_mode = "none"
                        final_diar_state = "withdrawn"
                        save_diar_spans = False
                    else:
                        save_diar_spans = bool(speaker_spans)

                db.execute(
                    "UPDATE visit_transcript_jobs SET stage='saving',updated_at=? WHERE audio_id=? AND attempt=?",
                    (save_now, audio_id, attempt),
                )
                changed = db.execute(
                    "UPDATE visit_transcripts "
                    "SET state='ready',version=version+1,model_digest=?,segment_count=?,updated_at=? "
                    "WHERE audio_id=? AND version=? AND state='running'",
                    (effective_config_digest, len(segments), save_now, audio_id, transcript_version),
                ).rowcount
                if not changed:
                    return {"status": "stale", "audio_id": audio_id, "reason": "stale_attempt"}

                new_transcript_version = transcript_version + 1
                db.executemany(
                    "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) "
                    "VALUES(?,?,?,?,?)",
                    [
                        (audio_id, seg["n"], seg["start_sample"], seg["end_sample"], seg["text"])
                        for seg in segments
                    ],
                )

                if save_diar_spans:
                    diarization_store.save_diarization_tx(
                        db,
                        audio_id=audio_id,
                        transcript_version=new_transcript_version,
                        config_digest=str(job["config_digest"]),
                        state="ready",
                        spans=speaker_spans,
                        diarization_consent_id=job["diarization_consent_id"],
                        registry=_core_registry(),
                        now=save_now,
                    )

                db.execute(
                    "UPDATE visit_transcript_jobs "
                    "SET stage='done',diarization_state=?,deferred_reason=NULL,next_attempt_at=NULL,updated_at=? "
                    "WHERE audio_id=? AND attempt=?",
                    (final_diar_state, save_now, audio_id, attempt),
                )
                _audit(
                    db, audio_id, "ready", len(segments),
                    attempt=attempt, diarization_state=final_diar_state,
                )

            return {
                "status": "ready",
                "audio_id": audio_id,
                "transcript_version": new_transcript_version,
                "segment_count": len(segments),
                "diarization_state": final_diar_state,
            }
    except locks.AudioDeferred as exc:
        return _defer(exc.code)
    except isolation.AudioReleasePending:
        return _defer("audio_release_pending")
    except Exception:
        # 例外に本文やパスが含まれ得るため外へ漏らさず安全に failed 化する。
        return _fail("pipeline_error")
    finally:
        _cleanup_attempt_temp_dir(attempt_temp_dir)
        with suppress(Exception):
            isolation.clear_unreleased_handles(force=True)


def _resolve_host_admission_config(runtime_home: Path) -> tuple[bool, Path | None, Path, int, bool]:
    """runtime_home の config.json と MCS_LLM_ADMISSION から admission 設定を読む。

    config.json が存在しつつ symlink・破損・非辞書の場合は readable=False でフェイルクローズする。
    """
    import llm_slot_schedule
    import local_llm

    data_dir = runtime_home / "data"
    default_slots = max(1, int(getattr(local_llm, "SLOT_COUNT", len(llm_slot_schedule.SLOTS))))
    cfg: dict[str, Any] = {}
    cfg_path = runtime_home / "config.json"
    if cfg_path.is_symlink():
        return False, None, data_dir, default_slots, False
    if cfg_path.exists():
        try:
            raw = safe_io.read_json_nofollow(str(cfg_path), 256 * 1024)
        except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
            return False, None, data_dir, default_slots, False
        if not isinstance(raw, dict):
            return False, None, data_dir, default_slots, False
        cfg = raw

    enabled, _source = local_llm.admission_setting(cfg)
    if not enabled:
        return False, None, data_dir, default_slots, True

    env_val = os.environ.get("MCS_LLM_ADMISSION") or ""
    if env_val in ("", "0", "1"):
        db_path = data_dir / "llm_admission.db"
    else:
        db_path = Path(env_val)
    return True, db_path, data_dir, default_slots, True


def _probe_llm_slot_locks(data_dir: Path, runtime_home: Path) -> dict[str, Any] | None:
    """admission 無効時に通常 LLM のロックを非破壊で観測する。

    現行処理の共有保持、旧版の専有、物理枠、リアルタイム待ちを区別して理由と占有数だけを返す。
    ディレクトリやロックファイルの不備と観測の不整合は None を返してフェイルクローズする。
    ``reason`` は idle / slots_occupied / slots_full / rt_waiting / legacy_exclusive。
    rt_waiting は新着の待ちあり、または新着の実行中で待ちの有無が分からない状態。
    """
    import llm_slot_schedule

    total_slots = len(llm_slot_schedule.SLOTS)
    occupied = 0
    legacy = rt_waiting = False
    seen: set[tuple[int, int]] = set()
    for directory in (runtime_home / "data", data_dir):
        try:
            info = os.lstat(directory)
        except FileNotFoundError:
            continue
        except OSError:
            return None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            return None
        if (info.st_dev, info.st_ino) in seen:
            continue
        seen.add((info.st_dev, info.st_ino))
        try:
            state = llm_slot_schedule.observe(directory)
        except OSError:
            return None
        legacy = legacy or state["legacy_exclusive"]
        rt_waiting = rt_waiting or state["rt_waiting"]
        # 別のディレクトリの同じ枠番号は別の要求として数える。
        occupied += len(state["occupied"])

    occupied = total_slots if legacy else min(total_slots, occupied)
    if legacy:
        reason = "legacy_exclusive"
    elif rt_waiting:
        reason = "rt_waiting"
    elif occupied >= total_slots:
        reason = "slots_full"
    else:
        reason = "slots_occupied" if occupied else "idle"
    return {
        "idle": reason == "idle",
        "busy": reason in ("legacy_exclusive", "rt_waiting", "slots_full"),
        "total_slots": total_slots,
        "occupied_slots": occupied,
        "rt_waiting": rt_waiting,
        "reason": reason,
    }


def default_host_lock_context(
    operation: str,
    *,
    data_dir: Path | str,
    runtime_home: Path | str,
    db=None,
):
    """本番 Worker・構成切替の既定ホスト排他コンテキストを返す。

    - admission 有効時: llm_admission.db を読み取り専用で検証し、未読取・閉鎖・待機ありは保留する。
    - admission 無効時: llm_slot_schedule.observe でロックを作成・変更せずに観測し、旧版の専有・空き枠・
      新着の待ち（実行中を含む）を確認できないときは保留する。
    """
    home_path = Path(runtime_home)
    data_path = Path(data_dir)
    admission_on, admission_db_path, admission_state_dir, admission_slots, readable = (
        _resolve_host_admission_config(home_path)
    )
    if not readable:
        return locks.acquire_audio_host_lock(
            operation,
            data_dir=data_path,
            runtime_home=home_path,
            admission_enabled=False,
            llm_probe=lambda: None,
            db=db,
        )
    if admission_on:
        return locks.acquire_audio_host_lock(
            operation,
            data_dir=data_path,
            runtime_home=home_path,
            admission_enabled=True,
            admission_db_path=admission_db_path,
            admission_state_dir=admission_state_dir,
            admission_slots=admission_slots,
            db=db,
        )
    return locks.acquire_audio_host_lock(
        operation,
        data_dir=data_path,
        runtime_home=home_path,
        admission_enabled=False,
        llm_probe=lambda: _probe_llm_slot_locks(data_path, home_path),
        db=db,
    )


def run_one_v2(
    db,
    *,
    root: Path | str = HOME,
    stage_runner: Callable[[str, StageContext], Any] | None = None,
    host_lock_ctx: Any = None,
    resource_checker: Callable[[], Any] | None = None,
    stopped: Callable[[], bool] = lambda: False,
    now_fn: Callable[[], float] = time.time,
    criteria_path: Path | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
    max_defer_count: int | None = MAX_DEFER_COUNT,
) -> dict[str, Any] | None:
    """ロック順 ``host -> ledger -> short_db_tx`` を守りながら v2 ジョブを 1 件実行する。"""
    if not _has_jobs_table(db):
        return None
    ledger_lock_path = audio.root_for(db).parent / V2_LEDGER_LOCK_NAME

    def _run_with_ledger(*, require_host: bool) -> dict[str, Any] | None:
        try:
            with locks.acquire_audio_ledger_lock(
                ledger_lock_path,
                operation="audio_job",
                require_host=require_host,
                db=db,
            ):
                job = claim_next_v2(
                    db,
                    root=root,
                    now_fn=now_fn,
                    criteria_path=criteria_path,
                    macos_version=macos_version,
                    arch=arch,
                )
                if job is None:
                    return None
                return run_job_v2(
                    db,
                    job,
                    root=root,
                    stage_runner=stage_runner,
                    host_lock_ctx=None,
                    resource_checker=resource_checker,
                    stopped=stopped,
                    now_fn=now_fn,
                    criteria_path=criteria_path,
                    macos_version=macos_version,
                    arch=arch,
                    max_defer_count=max_defer_count,
                )
        except locks.AudioDeferred:
            # 同一台帳で既に別ワーカーが処理中の場合は二重処理せず即座に戻る。
            return None

    baseline_swap: int | None = None
    if resource_checker is None and stage_runner is None:
        # ホスト排他の取得時と同じ検査を、本番の各工程の直前にも行う。
        def resource_checker() -> str | None:
            nonlocal baseline_swap
            snapshot = locks.observe_resources()
            deferral = locks.check_resources(snapshot, baseline_swap_bytes=baseline_swap)
            if baseline_swap is None and deferral is None:
                baseline_swap = snapshot.swap_bytes
            return deferral

    effective_host_lock = host_lock_ctx
    if effective_host_lock is None and stage_runner is None:
        # 本番 Worker の既定経路では必ずホスト排他と資源・LLM・OCR・更新確認を取得する。
        effective_host_lock = lambda: default_host_lock_context(  # noqa: E731
            "audio_job",
            data_dir=audio.root_for(db).parent,
            runtime_home=Path(root),
            db=db,
        )

    if effective_host_lock is None:
        return _run_with_ledger(require_host=False)

    try:
        lock_cm = effective_host_lock() if callable(effective_host_lock) else effective_host_lock
        with lock_cm as lease:
            if isinstance(lease, locks.HostLockLease) and lease.resources is not None:
                # swap の増加は、排他を取って処理を始めた時点から数える。
                baseline_swap = lease.resources.swap_bytes
            return _run_with_ledger(require_host="host" in locks.held_lock_levels())
    except locks.AudioDeferred as exc:
        # ホスト排他・資源待ち時は失敗カウントを増やさず対象ジョブを deferred へ更新する。
        try:
            with locks.acquire_audio_ledger_lock(
                ledger_lock_path, operation="audio_job", require_host=False, db=db,
            ):
                now_ts = float(now_fn())
                _remove_abandoned_temp_dirs(db)
                with locks.short_db_tx(db):
                    # 資源待ちの間も、実行者を失った処理は通常の引取りと同じ経路で回収する。
                    _recover_orphans_tx(db, now_ts)
                    due = _due_jobs(db, now_ts, limit=1)
                    if not due:
                        return None
                    row = due[0]
                    return _defer_job_tx(
                        db,
                        audio_id=int(row["audio_id"]),
                        transcript_version=int(row["transcript_version"]),
                        expected_t_state="queued",
                        attempt=int(row["attempt"]),
                        reason_code=exc.code,
                        now_ts=now_ts,
                        max_defer_count=max_defer_count,
                    )
        except locks.AudioDeferred:
            return None


def job_status_for_visit(db, visit_id: int) -> list[dict[str, Any]]:
    """患者範囲を確認した訪問の v2 ジョブ進捗一覧を返す（本文・ファイルパス非含有）。"""
    if not positive(visit_id):
        raise ValueError("invalid_fields")
    if not _has_jobs_table(db):
        return []
    rows = db.execute(
        "SELECT j.audio_id,j.stage,j.diarization_state,j.attempt,"
        "j.deferred_reason,j.next_attempt_at,j.has_gap "
        "FROM visit_transcript_jobs j "
        "JOIN visit_audio a ON a.audio_id=j.audio_id "
        "JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
        "WHERE a.visit_id=? "
        "ORDER BY j.audio_id",
        (visit_id,),
    ).fetchall()
    return [
        {
            "audio_id": int(r["audio_id"]),
            "stage": str(r["stage"]),
            "diarization_state": str(r["diarization_state"]),
            "attempt": int(r["attempt"]),
            "deferred_reason": r["deferred_reason"],
            "next_attempt_at": r["next_attempt_at"],
            "has_gap": bool(r["has_gap"]),
        }
        for r in rows
    ]
