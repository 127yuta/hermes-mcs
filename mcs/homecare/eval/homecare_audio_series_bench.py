"""同一の合成PCMで訪問録音の話者分離・全工程ベンチマークを逐次実行する。

本モジュールは診断・候補比較専用（``diagnostic_only = True``、``approval_eligible = False``）
であり、本番の現行参照（``active.json``）や既存の承認用 ``pending/``・``reports/``・
``receipts/`` を一切変更しない。

設計原則:
1. 固定合成台本（``homecare_audio_diarization_corpus``）から 1 実行につき 1 回だけ
   16kHz mono s16le の合成 PCM を生成し、任意音声ファイル入力を一切受け付けない。
2. 基準 ASR + align 出力を再利用する段階別分離比較（``mode = "diarization_stage"``）と、
   再利用しない全工程比較（``mode = "end_to_end"``）を明確に分離する。
3. 実行順序を ``none`` → ``pyannote_community_1`` → ``fluidaudio_standard`` →
   ``fluidaudio_short_turn`` → ASR 差替え候補 → 全体組合せの順で固定し、実測可能な
   候補だけを 1 件ずつ逐次実行する。基準 ASR が失敗した場合、依存する分離比較候補は
   ``excluded_reason = "baseline_asr_failed"`` で自動除外する。
4. 各回の前にホスト負荷・空き容量・停止要求・設定一致・PCM 一致・前工程解放を再確認し、
   復帰確認（``recovery_verified``）と集計保存成功（``summary_saved``）を分離記録する。
5. 実行 ID（``run_id``）ごとの耐久状態ファイル（``data/homecare_audio_runs/<run_id>/state.json``、
   ``0600``・原子更新）で処理中の中止やプロセス再起動を復元し、未完の測定を成功扱いしない。
6. 起動時および終了時の作業領域クリーンアップは自実行の ``run_id`` に属する作業物のみを
   照合して掃除し、他の ``run_id`` の作業領域には一切触れない。
7. 同一条件キー ``condition_key`` で比較軸と固定条件を分離し、初回（``cold``）と
   反復 3 回（``warm_repeats``）の中央値・最大・実 RTF・工程別所要時間・ホスト負荷を
   記録する。実測不能・欠測は ``None`` のまま保持し、0 に丸めない。
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
import copy
import fcntl
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import stat
import statistics
import time
from typing import Any

import error_codes
import homecare_audio_diarization_corpus as corpus
import homecare_audio_diarization_score as diar_score
import homecare_audio_locks as audio_locks
import homecare_audio_registry as audio_registry
from mcs_util import canonical, payload_hash, strict_json
import safe_io

SCHEMA_VERSION = 1
DIAGNOSTIC_ONLY = True
APPROVAL_ELIGIBLE = False

# 測定条件の名前。分割か統合の処理が変わったら変え、以前の測定と同じ条件として比べないようにする。
# 値は local_chat_audio_runs の計画と揃える。
DEFAULT_CHUNKING_VERSION = "chunk_v2"
DEFAULT_MERGE_VERSION = "overlap_weighted"

RUNS_DIR_REL = Path("data/homecare_audio_runs")
STATE_FILENAME = "state.json"
PLAN_FILENAME = "plan.json"
SUMMARY_FILENAME = "summary.json"
LOCK_FILENAME = "run.lock"
CANCEL_FILENAME = "cancel"
WORK_DIRNAME = "work"
WORK_MANIFEST_FILENAME = "work_manifest.json"
PCM_FILENAME = "session.pcm"

MODE_DIARIZATION_STAGE = "diarization_stage"
MODE_END_TO_END = "end_to_end"
VALID_MODES = frozenset({MODE_DIARIZATION_STAGE, MODE_END_TO_END})

TRIAL_KIND_COLD = "cold"
TRIAL_KIND_WARM = "warm"
VALID_TRIAL_KINDS = frozenset({TRIAL_KIND_COLD, TRIAL_KIND_WARM})

STAGE_GROUP_NONE = "diarization_none"
STAGE_GROUP_PYANNOTE = "diarization_pyannote_community_1"
STAGE_GROUP_FLUID_STANDARD = "diarization_fluidaudio_standard"
STAGE_GROUP_FLUID_SHORT_TURN = "diarization_fluidaudio_short_turn"
STAGE_GROUP_ASR_SWAP = "asr_swap"
STAGE_GROUP_FULL_COMBINATION = "full_combination"

STAGE_GROUP_ORDER: dict[str, int] = {
    STAGE_GROUP_NONE: 10,
    STAGE_GROUP_PYANNOTE: 20,
    STAGE_GROUP_FLUID_STANDARD: 30,
    STAGE_GROUP_FLUID_SHORT_TURN: 40,
    STAGE_GROUP_ASR_SWAP: 50,
    STAGE_GROUP_FULL_COMBINATION: 60,
}

DIARIZER_PROFILE_TO_GROUP: dict[str, str] = {
    "none": STAGE_GROUP_NONE,
    "pyannote_community_1": STAGE_GROUP_PYANNOTE,
    "fluidaudio_standard": STAGE_GROUP_FLUID_STANDARD,
    "fluidaudio_short_turn": STAGE_GROUP_FLUID_SHORT_TURN,
}

DIARIZER_PROFILE_SPECS = audio_registry.DIARIZER_PROFILE_SPECS

DIARIZATION_STAGE_GROUPS = frozenset(DIARIZER_PROFILE_TO_GROUP.values())
END_TO_END_STAGE_GROUPS = frozenset({STAGE_GROUP_ASR_SWAP, STAGE_GROUP_FULL_COMBINATION})

STAGE_TIMING_KEYS = ("asr", "align", "diarize", "merge", "score")

DEFAULT_WARM_REPEATS = 3
MAX_WARM_REPEATS = 10
MAX_CANDIDATES = 32
DEFAULT_MIN_FREE_BYTES = 512 * 1024 * 1024
MAX_PLAN_BYTES = 256 * 1024
MAX_STATE_BYTES = 2 * 1024 * 1024
MAX_SUMMARY_BYTES = 4 * 1024 * 1024
MAX_WORK_MANIFEST_BYTES = 64 * 1024

RUN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
TOKEN_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_URL_SCHEME_RE = re.compile(r"(?:https?|ftp|ssh|file)://", re.IGNORECASE)
_PATH_SEP_RE = re.compile(r"[/\\]")
_SECRET_OR_PATH_RE = re.compile(
    r"(?:^|\s)[/~]|[A-Za-z]:\\|\bhf_[A-Za-z0-9]{6,}|\bsk-[A-Za-z0-9]{6,}|"
    r"Bearer\s+\S+|\b(?:token|secret|api_key|password)\s*[:=]",
    re.IGNORECASE,
)

FORBIDDEN_PLAN_KEYS = frozenset({
    "audio_path", "audio_file", "wav_path", "wav_file", "pcm_path", "pcm_file",
    "input_path", "input_file", "file_path", "source_path", "media_path",
    "corpus_path", "custom_audio", "external_audio",
    "command", "cmd", "argv", "shell", "exec",
    "url", "download_url", "endpoint", "repo_url", "hf_url",
    "token", "secret", "api_key",
})

_ALLOWED_PLAN_KEYS = frozenset({
    "schema_version", "corpus_kind", "chunking_version", "merge_version",
    "device_profile", "warm_repeats", "min_free_bytes", "voice_spec",
    "baseline_asr", "candidates", "settings_digest", "plan_digest",
    "target_duration_seconds", "repeat_for_duration",
    "diagnostic_only", "approval_eligible",
})

_ALLOWED_CANDIDATE_KEYS = frozenset({
    "candidate_id", "display_name", "stage_group", "mode",
    "asr_profile", "aligner_profile", "diarizer_profile",
    "config_digest", "measurable", "unmeasurable_reason",
    "depends_on_baseline_asr", "reuses_baseline_asr",
})

_NON_TERMINAL_PHASES = frozenset({
    "synthesizing", "baseline_asr", "running", "recovering", "publishing",
})


def _safe_error_code(exc: BaseException, default: str = "audio_stage_failed") -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code in error_codes.KNOWN_ERROR_CODES:
        return code
    if isinstance(exc, ValueError) and exc.args and isinstance(exc.args[0], str):
        raw = exc.args[0]
        if raw in error_codes.KNOWN_ERROR_CODES:
            return raw
    return default


def _sanitize_error_code_str(raw: Any, default: str = "audio_stage_failed") -> str:
    """ランナーや状態由来のエラー文字列を既知エラーコードのみへ制限し、パス・秘密値の漏洩を防ぐ。"""
    if type(raw) is str and raw in error_codes.KNOWN_ERROR_CODES:
        return raw
    return default


def _has_unsafe_text(value: str) -> bool:
    if "\x00" in value or _URL_SCHEME_RE.search(value) or _PATH_SEP_RE.search(value) or _SECRET_OR_PATH_RE.search(value):
        return True
    return any(ord(ch) < 32 for ch in value)


def _is_finite_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _is_nonneg_number(value: Any) -> bool:
    return _is_finite_number(value) and value >= 0


def _is_nonneg_int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _sanitize_label(value: Any, *, max_len: int = 80) -> str:
    if type(value) is not str:
        return ""
    cleaned = " ".join(value.strip().split())
    if not cleaned or _has_unsafe_text(cleaned):
        return ""
    return cleaned[:max_len]


def _contains_forbidden_plan_input(obj: Any) -> bool:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str) or k.lower() in FORBIDDEN_PLAN_KEYS:
                return True
            if _contains_forbidden_plan_input(v):
                return True
    elif isinstance(obj, list):
        for item in obj:
            if _contains_forbidden_plan_input(item):
                return True
    elif isinstance(obj, str):
        if "\x00" in obj or _URL_SCHEME_RE.search(obj):
            return True
    return False


def validate_run_id(run_id: str) -> str:
    """実行 ID の形式を検証し、経路逸脱や不正文字を拒否する。"""
    if (
        type(run_id) is not str
        or not RUN_ID_RE.fullmatch(run_id)
        or ".." in run_id
        or run_id in (".", "..")
    ):
        raise ValueError("invalid_fields")
    return run_id


def _ensure_no_symlinks(root: Path, *parts: str) -> Path:
    cur = root
    if cur.is_symlink():
        raise ValueError("symlink_rejected")
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("symlink_rejected")
    return cur


def runs_root_dir(root: str | Path) -> Path:
    """音声ベンチマーク実行ディレクトリの親経路を返す。"""
    return Path(root) / RUNS_DIR_REL


def run_dir_for(root: str | Path, run_id: str) -> Path:
    """指定 ``run_id`` の専用ディレクトリを返す（symlink 拒否付き）。"""
    valid_id = validate_run_id(run_id)
    root_path = Path(root)
    return _ensure_no_symlinks(root_path, "data", "homecare_audio_runs", valid_id)


def _read_private_json_file(path: Path, limit: int) -> Any:
    if path.is_symlink() or path.parent.is_symlink():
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
    return strict_json(raw.decode("utf-8"))


def _write_private_json_atomic(path: Path, payload: dict[str, Any], limit: int) -> str:
    """0600 固定・symlink 拒否で JSON を原子的に書き出し、内容の SHA-256 を返す。"""
    raw = canonical(payload)
    if len(raw) > limit:
        raise ValueError("too_large")
    safe_io.make_private_dirs(path.parent)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("symlink_rejected")
    safe_io.atomic_write(str(path), lambda f: f.write(raw), mode=0o600, binary=True, makedirs=False)
    return hashlib.sha256(raw).hexdigest()


def _try_acquire_run_lock(run_dir: Path) -> int | None:
    safe_io.make_private_dirs(run_dir)
    if run_dir.is_symlink():
        raise ValueError("symlink_rejected")
    lock_path = run_dir / LOCK_FILENAME
    if lock_path.is_symlink():
        raise ValueError("symlink_rejected")
    fd = safe_io.open_lock_file(str(lock_path))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise


def _is_run_lock_held(run_dir: Path) -> bool:
    lock_path = run_dir / LOCK_FILENAME
    if not lock_path.exists() or lock_path.is_symlink():
        return False
    fd = safe_io.open_lock_file(str(lock_path))
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def compute_ground_truth_sha256(manifest: dict[str, Any]) -> str:
    """合成マニフェストの正解時刻表から固定 SHA-256 指紋を算出する。"""
    if not isinstance(manifest, dict):
        raise ValueError("invalid_fields")
    return payload_hash({
        "utterances": manifest.get("utterances", []),
        "unscored_regions": manifest.get("unscored_regions", []),
        "recomputed_stats": manifest.get("recomputed_stats", {}),
        "sample_rate": manifest.get("sample_rate"),
        "total_samples": manifest.get("total_samples"),
    })


def compute_condition_key(
    *,
    pcm_sha256: str,
    ground_truth_sha256: str,
    chunking_version: str,
    merge_version: str,
    device_profile: dict[str, Any] | str,
    trial_kind: str,
) -> str:
    """同一条件キー（PCM・正解・分割・統合版・固定機器条件・試行区分）を算出する。"""
    if (
        type(pcm_sha256) is not str or not SHA256_RE.fullmatch(pcm_sha256)
        or type(ground_truth_sha256) is not str or not SHA256_RE.fullmatch(ground_truth_sha256)
        or type(chunking_version) is not str or not TOKEN_RE.fullmatch(chunking_version.strip())
        or type(merge_version) is not str or not TOKEN_RE.fullmatch(merge_version.strip())
        or trial_kind not in VALID_TRIAL_KINDS
    ):
        raise ValueError("invalid_fields")
    norm_profile = _normalize_device_profile(device_profile)
    return payload_hash({
        "pcm_sha256": pcm_sha256,
        "ground_truth_sha256": ground_truth_sha256,
        "chunking_version": chunking_version.strip(),
        "merge_version": merge_version.strip(),
        "device_profile": norm_profile,
        "trial_kind": trial_kind,
    })


def check_condition_compatibility(
    cond_a: dict[str, Any],
    cond_b: dict[str, Any],
    *,
    trial_kind_a: str = TRIAL_KIND_WARM,
    trial_kind_b: str = TRIAL_KIND_WARM,
) -> dict[str, Any]:
    """2 つの固定条件と試行区分が同一条件キーで比較可能かを検証する。"""
    keys = ("pcm_sha256", "ground_truth_sha256", "chunking_version", "merge_version", "device_profile")
    mismatches: list[str] = []
    for k in keys:
        if cond_a.get(k) != cond_b.get(k):
            mismatches.append(k)
    if trial_kind_a != trial_kind_b:
        mismatches.append("trial_kind")
    key_a = compute_condition_key(
        pcm_sha256=cond_a["pcm_sha256"],
        ground_truth_sha256=cond_a["ground_truth_sha256"],
        chunking_version=cond_a["chunking_version"],
        merge_version=cond_a["merge_version"],
        device_profile=cond_a["device_profile"],
        trial_kind=trial_kind_a,
    )
    key_b = compute_condition_key(
        pcm_sha256=cond_b["pcm_sha256"],
        ground_truth_sha256=cond_b["ground_truth_sha256"],
        chunking_version=cond_b["chunking_version"],
        merge_version=cond_b["merge_version"],
        device_profile=cond_b["device_profile"],
        trial_kind=trial_kind_b,
    )
    return {
        "comparable": (key_a == key_b) and not mismatches,
        "condition_key_a": key_a,
        "condition_key_b": key_b,
        "mismatches": mismatches,
    }


def _normalize_device_profile(raw: Any) -> dict[str, Any] | str:
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned or len(cleaned) > 64 or _has_unsafe_text(cleaned):
            raise ValueError("bad_plan")
        return cleaned
    if type(raw) is not dict or not raw or len(raw) > 32:
        raise ValueError("bad_plan")
    out: dict[str, Any] = {}
    for k, v in sorted(raw.items()):
        if type(k) is not str or not TOKEN_RE.fullmatch(k):
            raise ValueError("bad_plan")
        if type(v) not in (int, float, bool, str):
            raise ValueError("bad_plan")
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError("bad_plan")
        if isinstance(v, str) and (not v.strip() or len(v) > 64 or _has_unsafe_text(v.strip())):
            raise ValueError("bad_plan")
        out[k] = v.strip() if isinstance(v, str) else v
    return out


def _profile_digest(cand: dict[str, Any]) -> str:
    """構成の識別値を指定しない候補に付ける、測定名だけから作る識別値。"""
    return payload_hash({key: cand[key] for key in (
        "candidate_id", "mode", "stage_group", "asr_profile", "aligner_profile", "diarizer_profile",
    )})


def _normalize_candidate(raw: Any) -> dict[str, Any]:
    if type(raw) is not dict or not set(raw.keys()) <= _ALLOWED_CANDIDATE_KEYS:
        raise ValueError("bad_plan")
    cid = raw.get("candidate_id")
    if type(cid) is not str or not TOKEN_RE.fullmatch(cid):
        raise ValueError("bad_plan")
    mode = raw.get("mode")
    if type(mode) is not str or mode not in VALID_MODES:
        raise ValueError("bad_plan")

    asr_profile = raw.get("asr_profile", "baseline_asr")
    aligner_profile = raw.get("aligner_profile", "baseline_aligner")
    diarizer_profile = raw.get("diarizer_profile", "none")
    for val in (asr_profile, aligner_profile, diarizer_profile):
        if type(val) is not str or not TOKEN_RE.fullmatch(val):
            raise ValueError("bad_plan")

    stage_group = raw.get("stage_group")
    if stage_group is None:
        if mode == MODE_DIARIZATION_STAGE:
            stage_group = DIARIZER_PROFILE_TO_GROUP.get(diarizer_profile)
        else:
            stage_group = STAGE_GROUP_FULL_COMBINATION
    if type(stage_group) is not str or stage_group not in STAGE_GROUP_ORDER:
        raise ValueError("bad_plan")

    if mode == MODE_DIARIZATION_STAGE:
        if stage_group not in DIARIZATION_STAGE_GROUPS:
            raise ValueError("bad_plan")
        depends_on_baseline = True
        reuses_baseline = True
    else:
        if stage_group not in END_TO_END_STAGE_GROUPS:
            raise ValueError("bad_plan")
        depends_on_baseline = False
        reuses_baseline = False

    if "depends_on_baseline_asr" in raw and bool(raw["depends_on_baseline_asr"]) != depends_on_baseline:
        raise ValueError("bad_plan")
    if "reuses_baseline_asr" in raw and bool(raw["reuses_baseline_asr"]) != reuses_baseline:
        raise ValueError("bad_plan")

    measurable = raw.get("measurable", True)
    if type(measurable) is not bool:
        raise ValueError("bad_plan")
    unmeasurable_reason = raw.get("unmeasurable_reason")
    if not measurable:
        if type(unmeasurable_reason) is not str or not TOKEN_RE.fullmatch(unmeasurable_reason):
            unmeasurable_reason = "candidate_unavailable"
    else:
        unmeasurable_reason = None

    raw_display = raw.get("display_name", cid)
    if type(raw_display) is not str or _has_unsafe_text(raw_display):
        raise ValueError("bad_plan")
    display_name = _sanitize_label(raw_display) or cid
    config_digest = raw.get("config_digest")
    if config_digest is None:
        config_digest = _profile_digest({
            "candidate_id": cid,
            "mode": mode,
            "stage_group": stage_group,
            "asr_profile": asr_profile,
            "aligner_profile": aligner_profile,
            "diarizer_profile": diarizer_profile,
        })
    elif type(config_digest) is not str or not SHA256_RE.fullmatch(config_digest):
        raise ValueError("bad_plan")

    return {
        "candidate_id": cid,
        "display_name": display_name,
        "stage_group": stage_group,
        "mode": mode,
        "asr_profile": asr_profile,
        "aligner_profile": aligner_profile,
        "diarizer_profile": diarizer_profile,
        "config_digest": config_digest,
        "measurable": measurable,
        "unmeasurable_reason": unmeasurable_reason,
        "depends_on_baseline_asr": depends_on_baseline,
        "reuses_baseline_asr": reuses_baseline,
    }


def order_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """候補を規定の逐次実行順へ整列する。

    順序: none -> pyannote_community_1 -> fluidaudio_standard ->
    fluidaudio_short_turn -> ASR 差替え候補 -> 全体組合せ。
    """
    indexed = list(enumerate(candidates))
    indexed.sort(key=lambda pair: (STAGE_GROUP_ORDER[pair[1]["stage_group"]], pair[0]))
    return [item for _, item in indexed]


def default_series_candidates() -> list[dict[str, Any]]:
    """規定順の標準候補セット（段階別分離 4 件 + ASR 差替え 1 件 + 全体組合せ 1 件）を返す。"""
    import homecare_audio_asr as audio_asr

    return [
        {
            "candidate_id": "none",
            "display_name": "分離なし（基準ASR再利用）",
            "stage_group": STAGE_GROUP_NONE,
            "mode": MODE_DIARIZATION_STAGE,
            "asr_profile": "baseline_asr",
            "aligner_profile": "baseline_aligner",
            "diarizer_profile": "none",
        },
        {
            "candidate_id": "pyannote_community_1",
            "display_name": "pyannote Community-1（基準ASR再利用）",
            "stage_group": STAGE_GROUP_PYANNOTE,
            "mode": MODE_DIARIZATION_STAGE,
            "asr_profile": "baseline_asr",
            "aligner_profile": "baseline_aligner",
            "diarizer_profile": "pyannote_community_1",
        },
        {
            "candidate_id": "fluidaudio_standard",
            "display_name": "FluidAudio 標準（基準ASR再利用）",
            "stage_group": STAGE_GROUP_FLUID_STANDARD,
            "mode": MODE_DIARIZATION_STAGE,
            "asr_profile": "baseline_asr",
            "aligner_profile": "baseline_aligner",
            "diarizer_profile": "fluidaudio_standard",
        },
        {
            "candidate_id": "fluidaudio_short_turn",
            "display_name": "FluidAudio 短発話精度優先（基準ASR再利用）",
            "stage_group": STAGE_GROUP_FLUID_SHORT_TURN,
            "mode": MODE_DIARIZATION_STAGE,
            "asr_profile": "baseline_asr",
            "aligner_profile": "baseline_aligner",
            "diarizer_profile": "fluidaudio_short_turn",
        },
        {
            "candidate_id": "asr_swap_qwen3",
            "display_name": "ASR 差替え候補（全工程）",
            "stage_group": STAGE_GROUP_ASR_SWAP,
            "mode": MODE_END_TO_END,
            "asr_profile": audio_asr.BASELINE_CANDIDATE_ID,
            "aligner_profile": audio_asr.ALIGNER_FIXED_SPEC["aligner_id"],
            "diarizer_profile": "none",
        },
        {
            "candidate_id": "full_combo_qwen3_fluidaudio",
            "display_name": "全体組合せ（全工程）",
            "stage_group": STAGE_GROUP_FULL_COMBINATION,
            "mode": MODE_END_TO_END,
            "asr_profile": audio_asr.BASELINE_CANDIDATE_ID,
            "aligner_profile": audio_asr.ALIGNER_FIXED_SPEC["aligner_id"],
            "diarizer_profile": "fluidaudio_short_turn",
        },
    ]


def engine_series_candidates(engine: str, *, diarizer_profiles: tuple[str, ...] = ("none",)) -> list[dict[str, Any]]:
    """指定した認識エンジンで全工程を実行する候補を返す。

    基準 ASR の結果は再利用せず、Qwen 固定の比較 ID（``default_series_candidates``）とは別の ID で記録する。
    ``engine`` は構成台帳の ASR の方式名。
    """
    import homecare_audio_asr as audio_asr

    if (
        type(engine) is not str or not TOKEN_RE.fullmatch(engine)
        or engine in ("baseline_asr", audio_asr.BASELINE_CANDIDATE_ID)
        or not diarizer_profiles
        or any(
            profile not in DIARIZER_PROFILE_TO_GROUP or not TOKEN_RE.fullmatch(f"e2e:{engine}:{profile}")
            for profile in diarizer_profiles
        )
    ):
        raise ValueError("bad_plan")
    return [
        {
            "candidate_id": f"e2e:{engine}:{profile}",
            "display_name": f"{engine} 全工程（話者分離 {profile}）",
            "stage_group": STAGE_GROUP_ASR_SWAP if profile == "none" else STAGE_GROUP_FULL_COMBINATION,
            "mode": MODE_END_TO_END,
            "asr_profile": engine,
            "aligner_profile": "baseline_aligner",
            "diarizer_profile": profile,
        }
        for profile in diarizer_profiles
    ]


def build_series_plan(
    *,
    candidates: list[dict[str, Any]],
    device_profile: dict[str, Any] | str,
    chunking_version: str = DEFAULT_CHUNKING_VERSION,
    merge_version: str = DEFAULT_MERGE_VERSION,
    warm_repeats: int = DEFAULT_WARM_REPEATS,
    voice_spec: dict[str, str] | list[str] | None = None,
    baseline_asr: dict[str, Any] | None = None,
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
    settings_digest: str | None = None,
    corpus_kind: str = corpus.CORPUS_KIND,
    target_duration_seconds: float | None = None,
    repeat_for_duration: bool = False,
) -> dict[str, Any]:
    """検証・整列済みの診断比較計画辞書を構築する（任意音声ファイル入力は一切不可）。"""
    raw = {
        "schema_version": SCHEMA_VERSION,
        "corpus_kind": corpus_kind,
        "chunking_version": chunking_version,
        "merge_version": merge_version,
        "device_profile": device_profile,
        "warm_repeats": warm_repeats,
        "min_free_bytes": min_free_bytes,
        "voice_spec": voice_spec,
        "baseline_asr": baseline_asr or {"asr_profile": "baseline_asr", "aligner_profile": "baseline_aligner"},
        "candidates": candidates,
        "target_duration_seconds": target_duration_seconds,
        "repeat_for_duration": repeat_for_duration,
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
    }
    if settings_digest is not None:
        raw["settings_digest"] = settings_digest
    return normalize_plan(raw)


def normalize_plan(raw: Any) -> dict[str, Any]:
    """計画 JSON を厳密検査し、規定順に整列した正規計画を返す。"""
    if type(raw) is not dict:
        raise ValueError("bad_plan")
    if _contains_forbidden_plan_input(raw):
        raise ValueError("bad_plan")
    if not set(raw.keys()) <= _ALLOWED_PLAN_KEYS:
        raise ValueError("bad_plan")
    if raw.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise ValueError("bad_plan")
    if raw.get("corpus_kind", corpus.CORPUS_KIND) != corpus.CORPUS_KIND:
        raise ValueError("bad_plan")
    if raw.get("diagnostic_only", True) is not True or raw.get("approval_eligible", False) is not False:
        raise ValueError("bad_plan")

    chunking_version = raw.get("chunking_version", DEFAULT_CHUNKING_VERSION)
    merge_version = raw.get("merge_version", DEFAULT_MERGE_VERSION)
    if (
        type(chunking_version) is not str or not TOKEN_RE.fullmatch(chunking_version.strip())
        or type(merge_version) is not str or not TOKEN_RE.fullmatch(merge_version.strip())
    ):
        raise ValueError("bad_plan")

    device_profile = _normalize_device_profile(raw.get("device_profile"))

    warm_repeats = raw.get("warm_repeats", DEFAULT_WARM_REPEATS)
    if type(warm_repeats) is not int or not (0 <= warm_repeats <= MAX_WARM_REPEATS):
        raise ValueError("bad_plan")

    min_free_bytes = raw.get("min_free_bytes", DEFAULT_MIN_FREE_BYTES)
    if type(min_free_bytes) is not int or min_free_bytes < 0:
        raise ValueError("bad_plan")

    target_dur = raw.get("target_duration_seconds")
    if target_dur is not None:
        if not _is_finite_number(target_dur) or target_dur <= 0 or target_dur > corpus.MAX_DURATION_SECONDS:
            raise ValueError("bad_plan")
        target_dur = float(target_dur)

    repeat_for_dur = raw.get("repeat_for_duration", False)
    if type(repeat_for_dur) is not bool:
        raise ValueError("bad_plan")

    raw_baseline = raw.get("baseline_asr") or {"asr_profile": "baseline_asr", "aligner_profile": "baseline_aligner"}
    if type(raw_baseline) is not dict:
        raise ValueError("bad_plan")
    base_asr_prof = raw_baseline.get("asr_profile", "baseline_asr")
    base_align_prof = raw_baseline.get("aligner_profile", "baseline_aligner")
    if (
        type(base_asr_prof) is not str or not TOKEN_RE.fullmatch(base_asr_prof)
        or type(base_align_prof) is not str or not TOKEN_RE.fullmatch(base_align_prof)
    ):
        raise ValueError("bad_plan")
    baseline_asr = {"asr_profile": base_asr_prof, "aligner_profile": base_align_prof}

    raw_voice_spec = raw.get("voice_spec")
    voice_spec: dict[str, str] | list[str] | None
    if raw_voice_spec is None:
        voice_spec = None
    elif isinstance(raw_voice_spec, dict):
        if any(type(k) is not str or type(v) is not str or not v.strip() for k, v in raw_voice_spec.items()):
            raise ValueError("bad_plan")
        voice_spec = {k: v.strip() for k, v in raw_voice_spec.items()}
    elif isinstance(raw_voice_spec, list):
        if any(type(v) is not str or not v.strip() for v in raw_voice_spec):
            raise ValueError("bad_plan")
        voice_spec = [v.strip() for v in raw_voice_spec]
    else:
        raise ValueError("bad_plan")

    raw_candidates = raw.get("candidates")
    if type(raw_candidates) is not list or not raw_candidates or len(raw_candidates) > MAX_CANDIDATES:
        raise ValueError("bad_plan")

    normalized_cands: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_candidates:
        cand = _normalize_candidate(item)
        if cand["candidate_id"] in seen_ids:
            raise ValueError("bad_plan")
        seen_ids.add(cand["candidate_id"])
        normalized_cands.append(cand)
    ordered_cands = order_candidates(normalized_cands)

    core_payload = {
        "schema_version": SCHEMA_VERSION,
        "corpus_kind": corpus.CORPUS_KIND,
        "chunking_version": chunking_version.strip(),
        "merge_version": merge_version.strip(),
        "device_profile": device_profile,
        "warm_repeats": warm_repeats,
        "min_free_bytes": min_free_bytes,
        "voice_spec": voice_spec,
        "baseline_asr": baseline_asr,
        "candidates": ordered_cands,
        "target_duration_seconds": target_dur,
        "repeat_for_duration": repeat_for_dur,
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
    }
    plan_digest = payload_hash(core_payload)
    if "plan_digest" in raw and raw["plan_digest"] != plan_digest:
        raise ValueError("bad_plan")

    settings_digest = raw.get("settings_digest")
    if settings_digest is None:
        settings_digest = plan_digest
    elif type(settings_digest) is not str or not SHA256_RE.fullmatch(settings_digest):
        raise ValueError("bad_plan")

    return {
        **core_payload,
        "plan_digest": plan_digest,
        "settings_digest": settings_digest,
    }


def write_plan(root: str | Path, run_id: str, plan: dict[str, Any]) -> dict[str, Any]:
    """検証済みの計画を ``data/homecare_audio_runs/<run_id>/plan.json`` へ保存する。"""
    normalized = normalize_plan(plan)
    run_dir = run_dir_for(root, run_id)
    plan_path = run_dir / PLAN_FILENAME
    _write_private_json_atomic(plan_path, normalized, MAX_PLAN_BYTES)
    return normalized


def read_plan(root: str | Path, run_id: str) -> dict[str, Any]:
    """保存済みの計画ファイルを読み込み、再検証して返す。"""
    run_dir = run_dir_for(root, run_id)
    plan_path = run_dir / PLAN_FILENAME
    try:
        raw = _read_private_json_file(plan_path, MAX_PLAN_BYTES)
    except FileNotFoundError as exc:
        raise ValueError("not_found") from exc
    return normalize_plan(raw)


def _cleanup_scoped_work_dir(run_dir: Path, expected_run_id: str) -> tuple[bool, int]:
    """指定 ``run_id`` の作業ディレクトリだけを照合し、安全に削除する。他実行分には一切触れない。"""
    work_dir = run_dir / WORK_DIRNAME
    if work_dir.is_symlink():
        return False, 0
    if not work_dir.exists():
        return True, 0
    if not work_dir.is_dir():
        return False, 0

    manifest_path = work_dir / WORK_MANIFEST_FILENAME
    if manifest_path.is_symlink():
        return False, 0
    if manifest_path.exists():
        try:
            wm = _read_private_json_file(manifest_path, MAX_WORK_MANIFEST_BYTES)
        except (OSError, ValueError, TypeError, RecursionError):
            return False, 0
        if not isinstance(wm, dict) or wm.get("run_id") != expected_run_id:
            return False, 0

    removed = 0
    try:
        for entry in sorted(work_dir.rglob("*"), key=lambda p: (len(p.parts), str(p)), reverse=True):
            if entry.is_symlink() or entry.is_file():
                entry.unlink()
                removed += 1
            elif entry.is_dir():
                entry.rmdir()
        work_dir.rmdir()
        safe_io.fsync_dir(run_dir)
    except OSError:
        return False, removed
    return True, removed


def _is_pgid_alive(pgid: int) -> bool:
    if type(pgid) is not int or pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_audio_host_lock_busy(root_path: Path) -> bool:
    lock_path = root_path / "data" / audio_locks.AUDIO_HOST_LOCK_NAME
    if not lock_path.exists() or lock_path.is_symlink():
        return False
    fd = safe_io.open_lock_file(str(lock_path))
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _try_acquire_audio_host_file_lock(root_path: Path) -> int | None:
    data_dir = root_path / "data"
    safe_io.make_private_dirs(data_dir)
    if data_dir.is_symlink():
        raise ValueError("symlink_rejected")
    lock_path = data_dir / audio_locks.AUDIO_HOST_LOCK_NAME
    if lock_path.is_symlink():
        raise ValueError("symlink_rejected")
    fd = safe_io.open_lock_file(str(lock_path))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise


def _default_release_verifier(
    *,
    root_path: Path | None = None,
    run_dir: Path | None = None,
    check_host_lock: bool = False,
) -> tuple[bool, str | None]:
    try:
        import homecare_audio_isolation as isolation
        with isolation._ACTIVE_LOCK:
            if isolation._ACTIVE_HANDLE is not None or isolation._UNRELEASED_HANDLES:
                return False, "audio_release_pending"
    except ImportError:
        pass
    if run_dir is not None:
        wm_path = run_dir / WORK_DIRNAME / WORK_MANIFEST_FILENAME
        if wm_path.exists() and not wm_path.is_symlink():
            try:
                wm = _read_private_json_file(wm_path, MAX_WORK_MANIFEST_BYTES)
            except (OSError, ValueError, TypeError, RecursionError):
                return False, "audio_release_pending"
            if isinstance(wm, dict):
                child_pgid = wm.get("child_pgid")
                if type(child_pgid) is int and child_pgid > 0 and child_pgid != os.getpgrp():
                    if _is_pgid_alive(child_pgid):
                        return False, "audio_release_pending"
    if check_host_lock and root_path is not None and _is_audio_host_lock_busy(root_path):
        return False, "audio_release_pending"
    return True, None


def _check_release(
    release_verifier: Callable[[], Any] | None,
    *,
    root_path: Path | None = None,
    run_dir: Path | None = None,
    check_host_lock: bool = False,
) -> tuple[bool, str | None]:
    try:
        if release_verifier is None:
            return _default_release_verifier(
                root_path=root_path,
                run_dir=run_dir,
                check_host_lock=check_host_lock,
            )
        res = release_verifier()
    except Exception:  # noqa: BLE001
        return False, "audio_release_pending"
    if isinstance(res, tuple) and len(res) >= 1:
        ok = bool(res[0])
        reason = (
            _sanitize_error_code_str(res[1], default="audio_release_pending")
            if len(res) > 1 and isinstance(res[1], str)
            else (None if ok else "audio_release_pending")
        )
        return ok, reason
    ok = bool(res)
    return ok, (None if ok else "audio_release_pending")


def build_default_runners(
    root: str | Path,
) -> tuple[Callable[[dict[str, Any]], dict[str, Any]], Callable[[dict[str, Any]], dict[str, Any]]]:
    """構成台帳の検証済み実体から標準の基準 ASR / 候補比較ランナーを構築する。

    対象候補の実体・実行物が導入されていない場合は ``{"ok": False, "error_code": "not_available"}`` を返し、
    本番承認領域（``active.json`` / ``reports/`` / ``receipts/``）には一切触れない。
    """
    import homecare_audio_isolation as isolation
    import homecare_audio_merge as audio_merge
    import homecare_audio_pipeline as audio_pipeline

    root_path = Path(root)

    def _available_candidates() -> list[Any]:
        inspection = audio_registry.inspect(root_path, verify_hashes=True)
        if inspection.registry_broken or not inspection.registry_present:
            return []
        return [cand for cand in inspection.candidates if cand.status == audio_registry.STATUS_AVAILABLE]

    def _matches_asr(cand, plan: dict[str, Any]) -> bool:
        return (
            plan.get("asr_profile", "baseline_asr") in ("baseline_asr", cand.asr.get("method"))
            and audio_registry.asr_quantization_matches(cand.asr)
            and plan.get("aligner_profile", "baseline_aligner") in ("baseline_aligner", cand.aligner.get("method", "none"))
        )

    def _find_candidate(plan: dict[str, Any]):
        """計画が指す構成だけを返す。別の構成の測定結果を、計画の候補の結果として残さない。"""
        available = _available_candidates()
        # 話者分離だけの測定では、候補の文字起こしと時刻補正を使わない。
        if plan["mode"] == MODE_END_TO_END:
            available = [cand for cand in available if _matches_asr(cand, plan)]
        digest = plan["config_digest"]
        if digest != _profile_digest(plan):
            # 台帳から作った個別設定は方式名と指紋で識別する。標準候補の名前で別設定を測定しない。
            return next((
                cand for cand in available if cand.config_digest == digest
                and audio_registry.diarizer_profile(cand.diarizer, allow_custom=True) == plan["diarizer_profile"]
            ), None)
        matches = [
            cand for cand in available
            if audio_registry.diarizer_profile(cand.diarizer) == plan["diarizer_profile"]
        ]
        return matches[0] if len(matches) == 1 else None

    def _run_stage_with_candidate(
        cand,
        stage: str,
        pcm_bytes: bytes,
        total_samples: int,
        *,
        budget: isolation.StageBudget,
        ctx: dict[str, Any],
        asr_rows: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        output = audio_pipeline.run_candidate_stage(
            root_path,
            stage,
            cand,
            total_samples=total_samples,
            budget=budget,
            temp_root=Path(ctx["work_dir"]),
            pcm_source=pcm_bytes,
            asr_rows=asr_rows,
            on_child=ctx.get("on_child"),
        )
        budget.check_deadline(stage)
        if stage == "asr":
            isolation.validate_asr(output.rows, total_samples, allow_empty=False)
        return output.rows

    def _baseline_asr_runner(ctx: dict[str, Any]) -> dict[str, Any]:
        base_cfg = ctx.get("baseline_asr") or {}
        cand = next((item for item in _available_candidates() if _matches_asr(item, base_cfg)), None)
        if cand is None:
            return {"ok": False, "error_code": "not_available"}
        pcm_bytes = ctx["pcm_bytes"]
        sample_rate = int(ctx["sample_rate"])
        total_samples = len(pcm_bytes) // corpus.SAMPLE_WIDTH
        t0 = time.monotonic()
        budget = isolation.StageBudget.start()
        try:
            asr_rows = _run_stage_with_candidate(cand, "asr", pcm_bytes, total_samples, budget=budget, ctx=ctx)
            t_asr = time.monotonic()
            align_rows: list[dict[str, Any]] = []
            if cand.aligner.get("method", "none") != "none":
                align_rows = _run_stage_with_candidate(
                    cand, "align", pcm_bytes, total_samples, budget=budget, ctx=ctx, asr_rows=asr_rows,
                )
            t_align = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error_code": _safe_error_code(exc, default="not_available")}

        asr_segments = [
            {
                "n": row["n"],
                "start_sample": row["start_sample"],
                "end_sample": row["end_sample"],
                "start_sec": row["start_sample"] / sample_rate,
                "end_sec": row["end_sample"] / sample_rate,
                "text": row["text"],
            }
            for row in asr_rows
        ]
        return {
            "ok": True,
            "asr_segments": asr_segments,
            "aligned_words": align_rows,
            "elapsed_seconds": max(0.0, t_align - t0),
            "stage_timings_seconds": {
                "asr": max(0.0, t_asr - t0),
                "align": max(0.0, t_align - t_asr),
            },
        }

    def _candidate_runner(ctx: dict[str, Any]) -> dict[str, Any]:
        cand_plan = ctx["candidate"]
        sample_rate = int(ctx["sample_rate"])
        pcm_bytes = ctx["pcm_bytes"]
        total_samples = len(pcm_bytes) // corpus.SAMPLE_WIDTH
        diar_profile = cand_plan["diarizer_profile"]
        mode = ctx["mode"]

        if mode == MODE_DIARIZATION_STAGE and diar_profile == "none":
            if cand_plan["config_digest"] != _profile_digest(cand_plan) and _find_candidate(cand_plan) is None:
                return {"ok": False, "error_code": "not_available"}
            base_out = ctx.get("baseline_asr_output")
            if not isinstance(base_out, dict):
                return {"ok": False, "error_code": "not_available"}
            hyp_segments = [
                {
                    "start_sec": float(seg["start_sec"]),
                    "end_sec": float(seg["end_sec"]),
                    "speaker": "S1",
                    "text": str(seg["text"]),
                }
                for seg in base_out.get("asr_segments", [])
            ]
            return {
                "ok": True,
                "hyp_segments": hyp_segments,
                "stage_timings_seconds": {"asr": None, "align": None, "diarize": 0.0, "merge": 0.0},
            }

        cand = _find_candidate(cand_plan)
        if cand is None:
            return {"ok": False, "error_code": "not_available"}

        t0 = time.monotonic()
        budget = isolation.StageBudget.start()
        timings: dict[str, float | None] = {"asr": None, "align": None, "diarize": None, "merge": None}
        try:
            if mode == MODE_DIARIZATION_STAGE:
                base_out = ctx.get("baseline_asr_output")
                if not isinstance(base_out, dict):
                    return {"ok": False, "error_code": "not_available"}
                asr_rows = [
                    {
                        "n": int(seg.get("n", idx)),
                        "start_sample": int(seg.get("start_sample", round(float(seg["start_sec"]) * sample_rate))),
                        "end_sample": int(seg.get("end_sample", round(float(seg["end_sec"]) * sample_rate))),
                        "text": str(seg["text"]),
                    }
                    for idx, seg in enumerate(base_out.get("asr_segments", []))
                ]
                align_rows = list(base_out.get("aligned_words") or [])
            else:
                t_a0 = time.monotonic()
                asr_rows = _run_stage_with_candidate(cand, "asr", pcm_bytes, total_samples, budget=budget, ctx=ctx)
                t_a1 = time.monotonic()
                timings["asr"] = max(0.0, t_a1 - t_a0)
                align_rows = []
                if cand.aligner.get("method", "none") != "none":
                    t_al0 = time.monotonic()
                    align_rows = _run_stage_with_candidate(
                        cand, "align", pcm_bytes, total_samples, budget=budget, ctx=ctx, asr_rows=asr_rows,
                    )
                    timings["align"] = max(0.0, time.monotonic() - t_al0)

            diar_rows: list[dict[str, Any]] | None = None
            if diar_profile != "none":
                t_d0 = time.monotonic()
                diar_rows = _run_stage_with_candidate(cand, "diarize", pcm_bytes, total_samples, budget=budget, ctx=ctx)
                timings["diarize"] = max(0.0, time.monotonic() - t_d0)

            t_m0 = time.monotonic()
            if diar_rows is None:
                hyp_segments = [
                    {
                        "start_sec": row["start_sample"] / sample_rate,
                        "end_sec": row["end_sample"] / sample_rate,
                        "speaker": "S1",
                        "text": row["text"],
                    }
                    for row in asr_rows
                ]
            else:
                merged = audio_merge.merge_by_rule(
                    asr_rows, align_rows, diar_rows, total_samples, cand.merge_rule,
                    aligner_used=cand.aligner.get("method", "none") != "none",
                )
                hyp_segments = merged.to_eval_segments()
            timings["merge"] = max(0.0, time.monotonic() - t_m0)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error_code": _safe_error_code(exc, default="not_available")}

        return {
            "ok": True,
            "hyp_segments": hyp_segments,
            "elapsed_seconds": max(0.0, time.monotonic() - t0),
            "stage_timings_seconds": timings,
        }

    return _baseline_asr_runner, _candidate_runner


def _normalize_host_load(raw: Any) -> dict[str, Any]:
    if isinstance(raw, audio_locks.ResourceSnapshot):
        return {
            "pressure": raw.pressure if type(raw.pressure) is int else None,
            "headroom_bytes": raw.headroom_bytes if _is_nonneg_int(raw.headroom_bytes) else None,
            "swap_bytes": raw.swap_bytes if _is_nonneg_int(raw.swap_bytes) else None,
            "peak_rss_bytes": None,
            "normal_business_latency_ms": None,
            "llm_busy": None,
            "ocr_busy": None,
            "update_pending": None,
            "unverifiable": False,
        }
    if not isinstance(raw, dict):
        return {
            "pressure": None,
            "headroom_bytes": None,
            "swap_bytes": None,
            "peak_rss_bytes": None,
            "normal_business_latency_ms": None,
            "llm_busy": None,
            "ocr_busy": None,
            "update_pending": None,
            "unverifiable": True,
        }

    def _opt_int(key: str) -> int | None:
        v = raw.get(key)
        return v if _is_nonneg_int(v) else None

    def _opt_float(key: str) -> float | None:
        v = raw.get(key)
        return float(v) if _is_nonneg_number(v) else None

    def _opt_bool(key: str) -> bool | None:
        v = raw.get(key)
        return v if type(v) is bool else None

    pressure = raw.get("pressure")
    if type(pressure) is not int or pressure not in (1, 2, 4):
        pressure = None
    return {
        "pressure": pressure,
        "headroom_bytes": _opt_int("headroom_bytes"),
        "swap_bytes": _opt_int("swap_bytes"),
        "peak_rss_bytes": _opt_int("peak_rss_bytes"),
        "normal_business_latency_ms": _opt_float("normal_business_latency_ms"),
        "llm_busy": _opt_bool("llm_busy"),
        "ocr_busy": _opt_bool("ocr_busy"),
        "update_pending": _opt_bool("update_pending"),
        "unverifiable": bool(raw.get("unverifiable", False)),
    }


def _evaluate_host_load_guard(
    sample: dict[str, Any],
    *,
    baseline_swap_bytes: int | None,
    min_headroom_bytes: int,
    max_pressure: int,
    max_swap_growth_bytes: int,
    strict_resource_guard: bool,
) -> str | None:
    if sample.get("unverifiable"):
        return audio_locks.DEFER_UNVERIFIABLE
    if sample.get("update_pending") is True:
        return audio_locks.DEFER_UPDATE
    if sample.get("ocr_busy") is True:
        return audio_locks.DEFER_OCR
    if sample.get("llm_busy") is True:
        return audio_locks.DEFER_LLM_BUSY

    pressure = sample.get("pressure")
    headroom = sample.get("headroom_bytes")
    swap = sample.get("swap_bytes")

    if strict_resource_guard and (pressure is None or headroom is None or swap is None):
        return audio_locks.DEFER_UNVERIFIABLE
    if pressure is not None and pressure > max_pressure:
        return audio_locks.DEFER_MEMORY
    if headroom is not None and headroom < min_headroom_bytes:
        return audio_locks.DEFER_MEMORY
    if baseline_swap_bytes is not None and swap is not None:
        if (swap - baseline_swap_bytes) > max_swap_growth_bytes:
            return audio_locks.DEFER_SWAP
    return None


def _sanitize_score(raw_score: dict[str, Any] | None) -> dict[str, Any] | None:
    """採点結果を数値・コードのみの公開表現へ射影する（会話本文・個別語句・パスを除外）。"""
    if not isinstance(raw_score, dict):
        return None
    der = raw_score.get("der") or {}
    t_cer = raw_score.get("text_cer") or {}
    cp_cer = raw_score.get("cp_cer") or {}
    dm_cer = raw_score.get("der_mapped_speaker_cer") or {}
    role_cer = raw_score.get("role_attributed_cer") or {}
    ov = raw_score.get("overlap") or {}
    unass = raw_score.get("unassigned") or {}
    crit = raw_score.get("critical_terms") or {}
    ts_off = raw_score.get("timestamp_offset") or {}
    strata = raw_score.get("strata") or {}
    judge = raw_score.get("judgment") or {}
    spk_cnt = raw_score.get("speaker_count") or {}

    return {
        "scoring_kind": raw_score.get("scoring_kind", "diarization_diagnostic"),
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval": None,
        "mapping_unit": raw_score.get("mapping_unit", "recording_once_1to1"),
        "speaker_count": {
            "ref_speaker_count": spk_cnt.get("ref_speaker_count"),
            "hyp_speaker_count": spk_cnt.get("hyp_speaker_count"),
            "speaker_count_error": spk_cnt.get("speaker_count_error"),
            "speaker_count_abs_error": spk_cnt.get("speaker_count_abs_error"),
        },
        "der": {
            "collar_seconds": der.get("collar_seconds"),
            "include_overlap": der.get("include_overlap"),
            "total_ref_seconds": der.get("total_ref_seconds"),
            "miss_seconds": der.get("miss_seconds"),
            "false_alarm_seconds": der.get("false_alarm_seconds"),
            "confusion_seconds": der.get("confusion_seconds"),
            "miss_rate": der.get("miss_rate"),
            "false_alarm_rate": der.get("false_alarm_rate"),
            "confusion_rate": der.get("confusion_rate"),
            "der": der.get("der"),
            "unscored_seconds": der.get("unscored_seconds"),
        },
        "text_cer": {
            "ref_chars": t_cer.get("ref_chars"),
            "hyp_chars": t_cer.get("hyp_chars"),
            "edits": t_cer.get("edits"),
            "substitutions": t_cer.get("substitutions"),
            "deletions": t_cer.get("deletions"),
            "insertions": t_cer.get("insertions"),
            "cer": t_cer.get("cer"),
        },
        "cp_cer": {
            "ref_chars": cp_cer.get("ref_chars"),
            "edits": cp_cer.get("edits"),
            "substitutions": cp_cer.get("substitutions"),
            "deletions": cp_cer.get("deletions"),
            "insertions": cp_cer.get("insertions"),
            "cer": cp_cer.get("cer"),
        },
        "der_mapped_speaker_cer": {
            "ref_chars": dm_cer.get("ref_chars"),
            "edits": dm_cer.get("edits"),
            "substitutions": dm_cer.get("substitutions"),
            "deletions": dm_cer.get("deletions"),
            "insertions": dm_cer.get("insertions"),
            "cer": dm_cer.get("cer"),
        },
        "role_attributed_cer": {
            "evaluated": role_cer.get("evaluated"),
            "ref_chars": role_cer.get("ref_chars"),
            "edits": role_cer.get("edits"),
            "substitutions": role_cer.get("substitutions"),
            "deletions": role_cer.get("deletions"),
            "insertions": role_cer.get("insertions"),
            "cer": role_cer.get("cer"),
        },
        "overlap": {
            "ref_overlap_seconds": ov.get("ref_overlap_seconds"),
            "hyp_overlap_seconds": ov.get("hyp_overlap_seconds"),
            "detected_overlap_seconds": ov.get("detected_overlap_seconds"),
            "precision": ov.get("precision"),
            "recall": ov.get("recall"),
            "f1": ov.get("f1"),
        },
        "unassigned": {
            "unassigned_seconds": unass.get("unassigned_seconds"),
            "hyp_total_speech_seconds": unass.get("hyp_total_speech_seconds"),
            "unassigned_time_rate": unass.get("unassigned_time_rate"),
            "unassigned_utterance_count": unass.get("unassigned_utterance_count"),
            "hyp_utterance_count": unass.get("hyp_utterance_count"),
            "unassigned_utterance_rate": unass.get("unassigned_utterance_rate"),
        },
        "critical_terms": {
            "total_critical": crit.get("total_critical"),
            "matched": crit.get("matched"),
            "misattributed": crit.get("misattributed"),
            "omitted": crit.get("omitted"),
            "unassigned": crit.get("unassigned"),
            "third_party_misattributed": crit.get("third_party_misattributed"),
            "misattribution_rate": crit.get("misattribution_rate"),
            "omission_rate": crit.get("omission_rate"),
            "unassigned_rate": crit.get("unassigned_rate"),
            "by_kind": copy.deepcopy(crit.get("by_kind") or {}),
            "independent_checks": dict(crit.get("independent_checks") or {}),
        },
        "timestamp_offset": {
            "matched_utterance_count": ts_off.get("matched_utterance_count"),
            "total_ref_utterance_count": ts_off.get("total_ref_utterance_count"),
            "mean_start_offset_sec": ts_off.get("mean_start_offset_sec"),
            "mean_end_offset_sec": ts_off.get("mean_end_offset_sec"),
            "mean_boundary_offset_sec": ts_off.get("mean_boundary_offset_sec"),
            "max_boundary_offset_sec": ts_off.get("max_boundary_offset_sec"),
        },
        "strata": copy.deepcopy(strata),
        "judgment": {
            "status": judge.get("status"),
            "hold_reasons": list(judge.get("hold_reasons") or []),
            "approval_eligible": APPROVAL_ELIGIBLE,
            "approval": None,
        },
    }


def _median_and_max(values: list[float | int | None]) -> dict[str, Any]:
    measured = [float(v) for v in values if v is not None and _is_finite_number(v)]
    if not measured:
        return {
            "measured_count": 0,
            "unmeasured_count": len(values),
            "median": None,
            "max": None,
            "values": [None for _ in values],
        }
    return {
        "measured_count": len(measured),
        "unmeasured_count": len(values) - len(measured),
        "median": statistics.median(measured),
        "max": max(measured),
        "values": [float(v) if v is not None and _is_finite_number(v) else None for v in values],
    }


def _aggregate_warm_trials(
    warm_trials: list[dict[str, Any]],
    *,
    planned_count: int,
    condition_key_warm: str | None,
) -> dict[str, Any]:
    completed = [t for t in warm_trials if t.get("status") == "completed"]
    elapsed_vals = [t.get("elapsed_seconds") for t in completed]
    rtf_vals = [t.get("real_rtf") for t in completed]

    stage_summary: dict[str, dict[str, Any]] = {}
    for stage in STAGE_TIMING_KEYS:
        vals = [(t.get("stage_timings_seconds") or {}).get(stage) for t in completed]
        stats = _median_and_max(vals)
        stage_summary[stage] = {
            "measured_count": stats["measured_count"],
            "unmeasured_count": stats["unmeasured_count"],
            "median": stats["median"],
            "max": stats["max"],
        }

    pressures = [
        (t.get("host_load") or {}).get("memory_pressure")
        for t in completed
        if (t.get("host_load") or {}).get("memory_pressure") is not None
    ]
    headrooms = [
        (t.get("host_load") or {}).get("headroom_bytes")
        for t in completed
        if (t.get("host_load") or {}).get("headroom_bytes") is not None
    ]
    peak_rss = [
        (t.get("host_load") or {}).get("peak_rss_bytes")
        for t in completed
        if (t.get("host_load") or {}).get("peak_rss_bytes") is not None
    ]
    swap_growths = [
        (t.get("host_load") or {}).get("swap_growth_bytes")
        for t in completed
        if (t.get("host_load") or {}).get("swap_growth_bytes") is not None
    ]
    latencies = [(t.get("host_load") or {}).get("normal_business_latency_ms") for t in completed]
    lat_stats = _median_and_max(latencies)

    return {
        "planned_count": planned_count,
        "completed_count": len(completed),
        "unmeasured_count": max(0, planned_count - len(completed)),
        "condition_key": condition_key_warm,
        "elapsed_seconds": _median_and_max(elapsed_vals),
        "real_rtf": _median_and_max(rtf_vals),
        "stage_timings_seconds": stage_summary,
        "host_load": {
            "memory_pressure_max": max(pressures) if pressures else None,
            "headroom_bytes_min": min(headrooms) if headrooms else None,
            "peak_rss_bytes_max": max(peak_rss) if peak_rss else None,
            "swap_growth_bytes_max": max(swap_growths) if swap_growths else None,
            "normal_business_latency_ms": {
                "measured_count": lat_stats["measured_count"],
                "unmeasured_count": lat_stats["unmeasured_count"],
                "median": lat_stats["median"],
                "max": lat_stats["max"],
            },
        },
        "trials": warm_trials,
    }


def request_cancel(root: str | Path, run_id: str) -> dict[str, Any]:
    """指定 ``run_id`` へ停止要求マーカー（0600）を書き込む。他プロセスを PID で直接終了させない。"""
    valid_id = validate_run_id(run_id)
    run_dir = run_dir_for(root, valid_id)
    if not run_dir.exists():
        raise ValueError("not_found")
    cancel_path = run_dir / CANCEL_FILENAME
    if cancel_path.is_symlink():
        raise ValueError("symlink_rejected")
    payload = {"run_id": valid_id, "requested_at": time.time()}
    _write_private_json_atomic(cancel_path, payload, 4096)

    alive = _is_run_lock_held(run_dir)
    phase = "unknown"
    state_path = run_dir / STATE_FILENAME
    if state_path.exists() and not state_path.is_symlink():
        with suppress(OSError, ValueError, TypeError, RecursionError):
            st = _read_private_json_file(state_path, MAX_STATE_BYTES)
            if isinstance(st, dict):
                phase = str(st.get("phase", "unknown"))
    return {
        "ok": True,
        "run_id": valid_id,
        "cancel_requested": True,
        "phase": phase,
        "alive": alive,
    }


def reconcile_run(
    root: str | Path,
    run_id: str,
    *,
    release_verifier: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """指定 ``run_id`` の耐久状態を点検し、強制終了・再起動後の孤立作業物だけを照合・復元する。

    他 ``run_id`` のディレクトリ・作業物には一切触れない。未完の測定は絶対に成功扱いしない。
    """
    valid_id = validate_run_id(run_id)
    run_dir = run_dir_for(root, valid_id)
    state_path = run_dir / STATE_FILENAME
    if not state_path.exists():
        raise ValueError("not_found")

    state = _read_private_json_file(state_path, MAX_STATE_BYTES)
    if not isinstance(state, dict) or state.get("run_id") != valid_id:
        raise ValueError("bad_status")

    alive = _is_run_lock_held(run_dir)
    if alive:
        return {**state, "alive": True}

    lock_fd = _try_acquire_run_lock(run_dir)
    if lock_fd is None:
        return {**state, "alive": True}

    try:
        # ロック取得後に最新の state.json を読み直して競合を防ぐ。
        state = _read_private_json_file(state_path, MAX_STATE_BYTES)
        if not isinstance(state, dict) or state.get("run_id") != valid_id:
            raise ValueError("bad_status")

        now = time.time()
        work_dir = run_dir / WORK_DIRNAME
        work_present = work_dir.exists() or work_dir.is_symlink()
        phase = state.get("phase")

        if phase in _NON_TERMINAL_PHASES:
            rel_ok, _rel_reason = _check_release(
                release_verifier, root_path=Path(root), run_dir=run_dir, check_host_lock=True,
            )
            # 残った子を次の確認でも見つけられるよう、解放を確かめるまで作業領域を消さない。
            cleaned_ok, removed_count = _cleanup_scoped_work_dir(run_dir, valid_id) if rel_ok else (False, 0)
            recovered = cleaned_ok and rel_ok

            for cand in state.get("candidates") or []:
                if isinstance(cand, dict) and cand.get("status") in ("running", "pending"):
                    cand["status"] = "interrupted"
                    if not cand.get("error_code"):
                        cand["error_code"] = "audio_stage_eof"

            state["phase"] = "finished"
            state["outcome"] = "interrupted"
            state["succeeded"] = False
            state["interrupted"] = True
            state["error_code"] = _sanitize_error_code_str(state.get("error_code") or "audio_stage_eof")
            state["recovery_verified"] = recovered
            state["recovery_required"] = not recovered
            state["orphan_cleanup_performed"] = bool(work_present and rel_ok)
            state["cleaned_artifacts_count"] = int(state.get("cleaned_artifacts_count", 0)) + removed_count
            state["updated_at"] = now
            state["finished_at"] = state.get("finished_at") or now
            if state.get("summary_saved") is not True:
                state["summary_saved"] = False
            _write_private_json_atomic(state_path, state, MAX_STATE_BYTES)
        elif work_present or state.get("recovery_required") is True:
            # 終了済み run の残存作業物掃除と復元待ち（recovery_required）の再評価を行う。
            rel_ok, _rel_reason = _check_release(
                release_verifier, root_path=Path(root), run_dir=run_dir, check_host_lock=True,
            )
            cleaned_ok, removed_count = (
                (True, 0) if not work_present
                else _cleanup_scoped_work_dir(run_dir, valid_id) if rel_ok else (False, 0)
            )
            recovered = cleaned_ok and rel_ok
            if work_present and cleaned_ok:
                state["orphan_cleanup_performed"] = True
                state["cleaned_artifacts_count"] = int(state.get("cleaned_artifacts_count", 0)) + removed_count
            if state.get("recovery_required") is True or not recovered:
                state["recovery_verified"] = recovered
                state["recovery_required"] = not recovered
            state["updated_at"] = now
            _write_private_json_atomic(state_path, state, MAX_STATE_BYTES)

        return {**state, "alive": False}
    finally:
        with suppress(OSError):
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        with suppress(OSError):
            os.close(lock_fd)


def get_run_status(
    root: str | Path,
    run_id: str,
    *,
    reconcile: bool = True,
    release_verifier: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """指定 ``run_id`` の現在状態（必要なら復元後）を返す。"""
    if reconcile:
        return reconcile_run(root, run_id, release_verifier=release_verifier)
    valid_id = validate_run_id(run_id)
    run_dir = run_dir_for(root, valid_id)
    state_path = run_dir / STATE_FILENAME
    if not state_path.exists():
        raise ValueError("not_found")
    state = _read_private_json_file(state_path, MAX_STATE_BYTES)
    if not isinstance(state, dict) or state.get("run_id") != valid_id:
        raise ValueError("bad_status")
    return {**state, "alive": _is_run_lock_held(run_dir)}


def read_summary(root: str | Path, run_id: str) -> dict[str, Any]:
    """保存済みの診断集計 ``summary.json`` を読み取る。"""
    valid_id = validate_run_id(run_id)
    run_dir = run_dir_for(root, valid_id)
    summary_path = run_dir / SUMMARY_FILENAME
    try:
        data = _read_private_json_file(summary_path, MAX_SUMMARY_BYTES)
    except FileNotFoundError as exc:
        raise ValueError("not_found") from exc
    if not isinstance(data, dict) or data.get("run_id") != valid_id:
        raise ValueError("bad_status")
    return data


def _build_initial_state(run_id: str, plan: dict[str, Any], now: float) -> dict[str, Any]:
    warm_repeats = plan["warm_repeats"]
    trials_per_cand = 1 + warm_repeats
    cand_rows: list[dict[str, Any]] = []
    planned_trials = 0
    for pos, cand in enumerate(plan["candidates"]):
        is_measurable = bool(cand["measurable"])
        row_planned = trials_per_cand if is_measurable else 0
        planned_trials += row_planned
        cand_rows.append({
            "position": pos,
            "candidate_id": cand["candidate_id"],
            "display_name": cand["display_name"],
            "stage_group": cand["stage_group"],
            "mode": cand["mode"],
            "reuses_baseline_asr": cand["reuses_baseline_asr"],
            "depends_on_baseline_asr": cand["depends_on_baseline_asr"],
            "asr_profile": cand["asr_profile"],
            "aligner_profile": cand["aligner_profile"],
            "diarizer_profile": cand["diarizer_profile"],
            "config_digest": cand["config_digest"],
            "status": "pending" if is_measurable else "excluded",
            "excluded_reason": None if is_measurable else (cand["unmeasurable_reason"] or "candidate_unavailable"),
            "error_code": None,
            "completed_trials": 0,
            "planned_trials": row_planned,
            "condition_key_cold": None,
            "condition_key_warm": None,
        })

    requires_baseline = any(c["measurable"] and c["depends_on_baseline_asr"] for c in plan["candidates"])
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval": None,
        "phase": "synthesizing",
        "outcome": None,
        "succeeded": False,
        "error_code": None,
        "plan_digest": plan["plan_digest"],
        "settings_digest": plan["settings_digest"],
        "created_at": now,
        "started_at": now,
        "updated_at": now,
        "finished_at": None,
        "cancel_requested": False,
        "interrupted": False,
        "recovery_verified": False,
        "recovery_required": False,
        "summary_saved": False,
        "summary_error_code": None,
        "summary_sha256": None,
        "orphan_cleanup_performed": False,
        "cleaned_artifacts_count": 0,
        "synthesis": {
            "status": "pending",
            "synthesis_count": 0,
            "corpus_kind": corpus.CORPUS_KIND,
            "corpus_sha256": None,
            "pcm_sha256": None,
            "ground_truth_sha256": None,
            "condition_fingerprint": None,
            "duration_seconds": None,
            "sample_rate": corpus.SAMPLE_RATE,
            "unique_case_count": None,
            "error_code": None,
            "unexecuted_reason": None,
        },
        "baseline_asr": {
            "required": requires_baseline,
            "status": "pending" if requires_baseline else "not_required",
            "asr_profile": plan["baseline_asr"]["asr_profile"],
            "aligner_profile": plan["baseline_asr"]["aligner_profile"],
            "output_sha256": None,
            "elapsed_seconds": None,
            "stage_timings_seconds": {"asr": None, "align": None},
            "error_code": None,
        },
        "fixed_conditions": {
            "corpus_kind": corpus.CORPUS_KIND,
            "corpus_sha256": None,
            "pcm_sha256": None,
            "ground_truth_sha256": None,
            "chunking_version": plan["chunking_version"],
            "merge_version": plan["merge_version"],
            "device_profile": copy.deepcopy(plan["device_profile"]),
            "warm_repeats": warm_repeats,
            "duration_seconds": None,
            "sample_rate": corpus.SAMPLE_RATE,
        },
        "progress": {
            "current_position": 0,
            "total_candidates": len(cand_rows),
            "current_candidate_id": None,
            "current_mode": None,
            "current_stage": "synthesize",
            "current_trial_kind": None,
            "current_repeat_index": None,
            "completed_candidates": 0,
            "excluded_candidates": sum(1 for c in cand_rows if c["status"] == "excluded"),
            "failed_candidates": 0,
            "completed_trials": 0,
            "planned_trials": planned_trials,
        },
        "candidates": cand_rows,
    }


def _synthesize_single_pcm(
    *,
    plan: dict[str, Any],
    work_dir: Path,
    pcm_synthesizer: Callable[[dict[str, Any], str, dict[str, Any], dict[str, Any]], dict[str, Any]] | None,
    render_fn: Callable[[str, str], bytes] | None,
    installed_voices: Any,
    voice_versions: dict[str, str] | None,
    allow_system_say: bool,
) -> tuple[bytes | None, dict[str, Any] | None, str, str | None, str | None]:
    """固定合成台本から 1 実行につき 1 回だけ合成 PCM を生成する。"""
    corpus_data, corpus_digest = corpus.load_diarization_corpus()
    synth_opts = {
        "target_duration_seconds": plan.get("target_duration_seconds"),
        "repeat_for_duration": bool(plan.get("repeat_for_duration", False)),
    }

    if pcm_synthesizer is not None:
        voice_assignment: dict[str, Any] = {
            "ok": True,
            "status": "ready",
            "qualified_three_speaker": True,
            "role_voices": plan.get("voice_spec") if isinstance(plan.get("voice_spec"), dict) else {
                "薬剤師": "StubStaff",
                "本人": "StubPatient",
                "家族": "StubFamily",
            },
        }
        built = pcm_synthesizer(copy.deepcopy(corpus_data), corpus_digest, voice_assignment, synth_opts)
        if not isinstance(built, dict) or not isinstance(built.get("pcm"), (bytes, bytearray)) or not isinstance(built.get("manifest"), dict):
            return None, None, corpus_digest, "audio_stage_failed", None
        pcm_bytes = bytes(built["pcm"])
        manifest = built["manifest"]
    else:
        voice_spec = plan.get("voice_spec")
        if voice_spec is None and not allow_system_say:
            return None, None, corpus_digest, None, "missing_role_assignment"
        voice_check = corpus.validate_three_voices(
            voice_spec,
            installed_voices=installed_voices,
            allow_system_say=allow_system_say,
            voice_versions=voice_versions,
        )
        if not voice_check.get("ok"):
            return None, None, corpus_digest, None, str(voice_check.get("reason") or "voice_list_unavailable")

        if render_fn is not None:
            active_render = render_fn
        elif allow_system_say:
            def active_render(voice: str, text: str) -> bytes:
                return corpus.render_with_system_say(work_dir, voice, text)
        else:
            return None, None, corpus_digest, None, "voice_list_unavailable"

        built = corpus.assemble_session(
            corpus_data["cases"],
            voice_check,
            active_render,
            script_sha256=corpus_digest,
            target_duration_seconds=plan.get("target_duration_seconds"),
            repeat_for_duration=bool(plan.get("repeat_for_duration", False)),
        )
        pcm_bytes = bytes(built["pcm"])
        manifest = built["manifest"]

    if not pcm_bytes or len(pcm_bytes) % corpus.SAMPLE_WIDTH != 0:
        return None, None, corpus_digest, "odd_pcm_byte_length", None
    if len(pcm_bytes) > corpus.MAX_OUTPUT_BYTES:
        return None, None, corpus_digest, "size_limit_exceeded", None
    sample_rate = int(manifest.get("sample_rate") or corpus.SAMPLE_RATE)
    total_samples = len(pcm_bytes) // corpus.SAMPLE_WIDTH
    if sample_rate <= 0 or total_samples / sample_rate > corpus.MAX_DURATION_SECONDS:
        return None, None, corpus_digest, "duration_limit_exceeded", None
    declared_pcm_sha = (manifest.get("fingerprints") or {}).get("pcm_sha256")
    if isinstance(declared_pcm_sha, str) and declared_pcm_sha != hashlib.sha256(pcm_bytes).hexdigest():
        return None, None, corpus_digest, "audio_entity_changed", None

    return pcm_bytes, manifest, corpus_digest, None, None


def _verify_pcm_file(pcm_path: Path, expected_sha256: str) -> bytes | None:
    if pcm_path.is_symlink() or not pcm_path.exists():
        return None
    try:
        fd = os.open(pcm_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with safe_io.fdopen_owned(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > corpus.MAX_OUTPUT_BYTES:
                return None
            raw = safe_io.read_bounded(stream, info.st_size, corpus.MAX_OUTPUT_BYTES)
    except OSError:
        return None
    if len(raw) > corpus.MAX_OUTPUT_BYTES:
        return None
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        return None
    return raw


def run_series(
    root: str | Path,
    run_id: str,
    plan: dict[str, Any] | None = None,
    *,
    pcm_synthesizer: Callable[[dict[str, Any], str, dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    render_fn: Callable[[str, str], bytes] | None = None,
    installed_voices: Any = None,
    voice_versions: dict[str, str] | None = None,
    allow_system_say: bool = False,
    baseline_asr_runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    candidate_runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    load_observer: Callable[[], Any] | None = None,
    disk_free_fn: Callable[[Path], int | None] | None = None,
    release_verifier: Callable[[], Any] | None = None,
    settings_verifier: Callable[[str], bool] | None = None,
    cancel_checker: Callable[[], bool] | None = None,
    summary_writer: Callable[[Path, dict[str, Any]], str | None] | None = None,
    before_trial_hook: Callable[[dict[str, Any], str, int, Path], None] | None = None,
    host_lock_ctx: Any = None,
    acquire_host_lock: bool | None = None,
    strict_resource_guard: bool | None = None,
    min_headroom_bytes: int = audio_locks.MIN_AUDIO_HEADROOM_BYTES,
    max_pressure: int = audio_locks.MAX_PRESSURE_LEVEL,
    max_swap_growth_bytes: int = audio_locks.MAX_SWAP_GROWTH_BYTES,
) -> dict[str, Any]:
    """同一合成 PCM で段階別分離比較と全工程比較を規定順に逐次実行する。

    - 1 実行につき合成 PCM 生成は 1 回のみ。
    - ``active.json`` や承認用 ``pending/``・``reports/``・``receipts/`` は一切変更しない。
    - ``recovery_verified`` と ``summary_saved`` を分離記録し、未完の測定は成功扱いしない。
    """
    valid_id = validate_run_id(run_id)
    root_path = Path(root)
    run_dir = run_dir_for(root_path, valid_id)
    safe_io.make_private_dirs(run_dir)

    use_full_host_lock = (
        acquire_host_lock is True
        or (
            acquire_host_lock is None
            and host_lock_ctx is None
            and pcm_synthesizer is None
            and baseline_asr_runner is None
            and candidate_runner is None
            and load_observer is None
        )
    )
    effective_strict_guard = (
        strict_resource_guard
        if strict_resource_guard is not None
        else bool(use_full_host_lock or host_lock_ctx is not None)
    )

    # 標準ランナー未指定時は構成台帳ベースのデフォルトランナーを接続する。
    if baseline_asr_runner is None or candidate_runner is None:
        default_base, default_cand = build_default_runners(root_path)
        if baseline_asr_runner is None:
            baseline_asr_runner = default_base
        if candidate_runner is None:
            candidate_runner = default_cand

    lock_fd = _try_acquire_run_lock(run_dir)
    if lock_fd is None:
        raise ValueError("run_busy")

    host_lock_fd: int | None = None
    entered_host_cm: Any = None
    host_defer_code: str | None = None

    if host_lock_ctx is not None:
        try:
            entered_host_cm = host_lock_ctx() if callable(host_lock_ctx) else host_lock_ctx
            entered_host_cm.__enter__()
        except audio_locks.AudioDeferred as exc:
            entered_host_cm = None
            host_defer_code = exc.code
        except BaseException:
            entered_host_cm = None
            with suppress(OSError):
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)
            raise
    elif use_full_host_lock:
        try:
            entered_host_cm = audio_locks.acquire_audio_host_lock(
                "audio_compare",
                data_dir=root_path / "data",
                runtime_home=root_path,
                min_headroom_bytes=min_headroom_bytes,
                max_pressure=max_pressure,
                max_swap_growth_bytes=max_swap_growth_bytes,
            )
            entered_host_cm.__enter__()
        except audio_locks.AudioDeferred as exc:
            entered_host_cm = None
            host_defer_code = exc.code
        except BaseException:
            entered_host_cm = None
            with suppress(OSError):
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)
            raise
    else:
        # スタブ実行でも異なる run_id 間の同時実行をホスト単位で排他する。
        try:
            host_lock_fd = _try_acquire_audio_host_file_lock(root_path)
        except BaseException:
            with suppress(OSError):
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)
            raise
        if host_lock_fd is None:
            host_defer_code = audio_locks.DEFER_BUSY

    def _release_locks() -> None:
        nonlocal entered_host_cm, host_lock_fd
        if entered_host_cm is not None:
            with suppress(Exception):
                entered_host_cm.__exit__(None, None, None)
            entered_host_cm = None
        if host_lock_fd is not None:
            with suppress(OSError):
                fcntl.flock(host_lock_fd, fcntl.LOCK_UN)
            with suppress(OSError):
                os.close(host_lock_fd)
            host_lock_fd = None
        with suppress(OSError):
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        with suppress(OSError):
            os.close(lock_fd)

    state_path = run_dir / STATE_FILENAME
    plan_path = run_dir / PLAN_FILENAME
    summary_path = run_dir / SUMMARY_FILENAME
    cancel_path = run_dir / CANCEL_FILENAME
    work_dir = run_dir / WORK_DIRNAME

    # 既存の耐久状態がある場合、完了済み・中断済みの履歴へ新規測定を絶対に混ぜない。
    if state_path.exists() or state_path.is_symlink():
        try:
            existing_state = _read_private_json_file(state_path, MAX_STATE_BYTES)
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            _release_locks()
            raise ValueError("bad_status") from exc
        existing_phase = existing_state.get("phase") if isinstance(existing_state, dict) else None
        if existing_phase in _NON_TERMINAL_PHASES:
            # ロックを一度解放して reconcile_run で自 run のみ中断復元してから拒否する。
            _release_locks()
            reconcile_run(root_path, valid_id, release_verifier=release_verifier)
            raise ValueError("stale_plan")
        if existing_phase != "planned":
            _release_locks()
            raise ValueError("bad_phase")

    # 計画の確定（渡された計画を保存、または既存 plan.json と照合）。
    try:
        if plan is not None:
            resolved_plan = normalize_plan(plan)
            if plan_path.exists():
                existing_plan = read_plan(root_path, valid_id)
                if existing_plan["plan_digest"] != resolved_plan["plan_digest"]:
                    raise ValueError("stale_plan")
            else:
                _write_private_json_atomic(plan_path, resolved_plan, MAX_PLAN_BYTES)
        else:
            resolved_plan = read_plan(root_path, valid_id)
    except BaseException:
        _release_locks()
        raise

    now = time.time()
    state = _build_initial_state(valid_id, resolved_plan, now)

    # 起動時クリーンアップ: 自 run_id に属する残存作業物のみ照合・掃除する（他 run_id には触れない）。
    if work_dir.exists() or work_dir.is_symlink():
        cleaned_ok, removed_count = _cleanup_scoped_work_dir(run_dir, valid_id)
        if not cleaned_ok:
            _release_locks()
            raise ValueError("bad_plan")
        state["orphan_cleanup_performed"] = True
        state["cleaned_artifacts_count"] = removed_count

    def _save_state() -> None:
        state["updated_at"] = time.time()
        _write_private_json_atomic(state_path, state, MAX_STATE_BYTES)

    def _record_work(child_pgid: int | None = None) -> None:
        """作業領域の持ち主と、いま動いている隔離子プロセスを記録する。強制終了後の復帰確認が読む。"""
        _write_private_json_atomic(
            work_dir / WORK_MANIFEST_FILENAME,
            {
                "run_id": valid_id,
                "pid": os.getpid(),
                "pgid": os.getpgrp(),
                "child_pgid": child_pgid,
                "created_at": now,
                "pcm_sha256": pcm_sha256,
            },
            MAX_WORK_MANIFEST_BYTES,
        )

    def _is_cancelled() -> bool:
        if cancel_path.exists():
            return True
        if cancel_checker is not None:
            try:
                if cancel_checker():
                    return True
            except Exception:  # noqa: BLE001
                return True
        return False

    def _observe_host() -> dict[str, Any]:
        if load_observer is not None:
            try:
                return _normalize_host_load(load_observer())
            except Exception:  # noqa: BLE001
                return _normalize_host_load(None)
        return _normalize_host_load(audio_locks.observe_resources())

    def _check_disk_free() -> tuple[bool, int | None]:
        fn = (lambda p: shutil.disk_usage(p).free) if disk_free_fn is None else disk_free_fn
        try:
            free_bytes = fn(run_dir)
        except OSError:
            return False, None
        if not _is_nonneg_int(free_bytes):
            return False, None
        return free_bytes >= resolved_plan["min_free_bytes"], free_bytes

    def _check_preconditions(
        *,
        pcm_path: Path | None,
        expected_pcm_sha256: str | None,
        baseline_swap_bytes: int | None,
    ) -> tuple[str | None, str | None, dict[str, Any] | None, bytes | None]:
        """各回前の必須再確認: 停止要求・設定一致・PCM一致・空き容量・負荷・前工程解放。"""
        if _is_cancelled():
            state["cancel_requested"] = True
            return "cancelled", "audio_cancelled", None, None

        if settings_verifier is not None:
            try:
                if not settings_verifier(resolved_plan["settings_digest"]):
                    return "aborted", "settings_changed", None, None
            except Exception:  # noqa: BLE001
                return "aborted", "settings_changed", None, None

        verified_pcm: bytes | None = None
        if pcm_path is not None and expected_pcm_sha256 is not None:
            verified_pcm = _verify_pcm_file(pcm_path, expected_pcm_sha256)
            if verified_pcm is None:
                return "aborted", "audio_entity_changed", None, None

        disk_ok, _free = _check_disk_free()
        if not disk_ok:
            return "failed", "disk_full", None, None

        rel_ok, rel_code = _check_release(release_verifier, root_path=root_path, run_dir=run_dir)
        if not rel_ok:
            return "deferred", rel_code or "audio_release_pending", None, None

        host_sample = _observe_host()
        load_defer = _evaluate_host_load_guard(
            host_sample,
            baseline_swap_bytes=baseline_swap_bytes,
            min_headroom_bytes=min_headroom_bytes,
            max_pressure=max_pressure,
            max_swap_growth_bytes=max_swap_growth_bytes,
            strict_resource_guard=effective_strict_guard,
        )
        if load_defer is not None:
            return "deferred", load_defer, host_sample, None

        return None, None, host_sample, verified_pcm

    try:
        _save_state()
    except BaseException:
        _release_locks()
        raise

    candidate_summaries: list[dict[str, Any]] = []
    manifest: dict[str, Any] | None = None
    pcm_sha256: str | None = None
    ground_truth_sha256: str | None = None
    duration_seconds: float | None = None
    sample_rate: int = corpus.SAMPLE_RATE
    baseline_asr_output: dict[str, Any] | None = None
    baseline_swap_bytes: int | None = None
    run_stop_outcome: str | None = None
    run_stop_error: str | None = None
    any_candidate_failed = False
    baseline_asr_failed = False

    try:
        # 1. 作業領域作成と作業マニフェスト記録
        safe_io.make_private_dirs(work_dir)
        _record_work()

        # ホスト排他取得失敗時は即座に保留とする。
        if host_defer_code is not None:
            pre_outcome, pre_err, pre_host = "deferred", _sanitize_error_code_str(host_defer_code), None
        else:
            # 合成前の事前確認（停止要求・設定・容量・負荷・前工程解放）
            pre_outcome, pre_err, pre_host, _ = _check_preconditions(
                pcm_path=None,
                expected_pcm_sha256=None,
                baseline_swap_bytes=None,
            )
        if pre_host is not None and pre_host.get("swap_bytes") is not None:
            baseline_swap_bytes = pre_host["swap_bytes"]

        if pre_outcome is not None:
            run_stop_outcome = pre_outcome
            run_stop_error = pre_err
            state["synthesis"]["status"] = "unexecuted"
            state["synthesis"]["error_code"] = pre_err
        else:
            # 2. 固定合成台本から 1 実行につき 1 回だけ合成 PCM を生成する
            state["phase"] = "synthesizing"
            state["synthesis"]["status"] = "running"
            _save_state()

            try:
                pcm_bytes, manifest, corpus_digest, synth_err, unexec_reason = _synthesize_single_pcm(
                    plan=resolved_plan,
                    work_dir=work_dir,
                    pcm_synthesizer=pcm_synthesizer,
                    render_fn=render_fn,
                    installed_voices=installed_voices,
                    voice_versions=voice_versions,
                    allow_system_say=allow_system_say,
                )
            except Exception as exc:  # noqa: BLE001
                pcm_bytes = None
                manifest = None
                corpus_digest = None
                synth_err = _safe_error_code(exc)
                unexec_reason = None
            state["synthesis"]["corpus_sha256"] = corpus_digest
            state["fixed_conditions"]["corpus_sha256"] = corpus_digest

            if pcm_bytes is None or manifest is None:
                state["synthesis"]["status"] = "unexecuted" if unexec_reason else "failed"
                state["synthesis"]["error_code"] = synth_err
                state["synthesis"]["unexecuted_reason"] = unexec_reason
                run_stop_outcome = "unexecuted" if unexec_reason else "failed"
                run_stop_error = synth_err or "not_available"
            else:
                state["synthesis"]["synthesis_count"] = 1
                pcm_sha256 = hashlib.sha256(pcm_bytes).hexdigest()
                ground_truth_sha256 = compute_ground_truth_sha256(manifest)
                sample_rate = int(manifest.get("sample_rate") or corpus.SAMPLE_RATE)
                duration_seconds = (len(pcm_bytes) // corpus.SAMPLE_WIDTH) / sample_rate

                pcm_path = work_dir / PCM_FILENAME
                safe_io.atomic_write(str(pcm_path), lambda f: f.write(pcm_bytes), mode=0o600, binary=True, makedirs=False)
                _record_work()

                state["synthesis"].update({
                    "status": "completed",
                    "pcm_sha256": pcm_sha256,
                    "ground_truth_sha256": ground_truth_sha256,
                    "condition_fingerprint": (manifest.get("fingerprints") or {}).get("condition_fingerprint"),
                    "duration_seconds": duration_seconds,
                    "sample_rate": sample_rate,
                    "unique_case_count": manifest.get("unique_case_count"),
                })
                state["fixed_conditions"].update({
                    "pcm_sha256": pcm_sha256,
                    "ground_truth_sha256": ground_truth_sha256,
                    "duration_seconds": duration_seconds,
                    "sample_rate": sample_rate,
                })
                _save_state()

                # 3. 段階別分離比較の基準 ASR + align を 1 回だけ実行（必要時）
                if state["baseline_asr"]["required"]:
                    pre_outcome, pre_err, _pre_host, verified_pcm = _check_preconditions(
                        pcm_path=pcm_path,
                        expected_pcm_sha256=pcm_sha256,
                        baseline_swap_bytes=baseline_swap_bytes,
                    )
                    if pre_outcome is not None or verified_pcm is None:
                        run_stop_outcome = pre_outcome or "aborted"
                        run_stop_error = pre_err or "audio_entity_changed"
                        state["baseline_asr"]["status"] = "failed"
                        state["baseline_asr"]["error_code"] = run_stop_error
                    else:
                        state["phase"] = "baseline_asr"
                        state["progress"]["current_stage"] = "baseline_asr"
                        state["baseline_asr"]["status"] = "running"
                        _save_state()

                        t0 = time.monotonic()
                        try:
                            if baseline_asr_runner is None:
                                raise ValueError("not_available")
                            base_res = baseline_asr_runner({
                                "run_id": valid_id,
                                "pcm_bytes": verified_pcm,
                                "pcm_sha256": pcm_sha256,
                                "sample_rate": sample_rate,
                                "duration_seconds": duration_seconds,
                                "baseline_asr": copy.deepcopy(resolved_plan["baseline_asr"]),
                                "chunking_version": resolved_plan["chunking_version"],
                                "device_profile": copy.deepcopy(resolved_plan["device_profile"]),
                                "work_dir": work_dir,
                                "on_child": _record_work,
                            })
                            t1 = time.monotonic()
                            if not isinstance(base_res, dict) or base_res.get("ok") is not True:
                                base_code = _sanitize_error_code_str(
                                    base_res.get("error_code") if isinstance(base_res, dict) else None
                                )
                                baseline_asr_failed = True
                                state["baseline_asr"]["status"] = "failed"
                                state["baseline_asr"]["error_code"] = base_code
                            else:
                                asr_segments = base_res.get("asr_segments")
                                if not isinstance(asr_segments, list):
                                    baseline_asr_failed = True
                                    state["baseline_asr"]["status"] = "failed"
                                    state["baseline_asr"]["error_code"] = "result_invalid"
                                else:
                                    raw_elapsed = base_res.get("elapsed_seconds", t1 - t0)
                                    base_elapsed = float(raw_elapsed) if _is_nonneg_number(raw_elapsed) else None
                                    raw_timings = base_res.get("stage_timings_seconds") or {}
                                    base_timings = {
                                        "asr": float(raw_timings["asr"]) if _is_nonneg_number(raw_timings.get("asr")) else None,
                                        "align": float(raw_timings["align"]) if _is_nonneg_number(raw_timings.get("align")) else None,
                                    }
                                    out_hash = base_res.get("output_sha256")
                                    if type(out_hash) is not str or not SHA256_RE.fullmatch(out_hash):
                                        out_hash = payload_hash({
                                            "asr_segments": asr_segments,
                                            "aligned_words": base_res.get("aligned_words", []),
                                        })
                                    baseline_asr_output = {
                                        "asr_profile": resolved_plan["baseline_asr"]["asr_profile"],
                                        "aligner_profile": resolved_plan["baseline_asr"]["aligner_profile"],
                                        "asr_segments": copy.deepcopy(asr_segments),
                                        "aligned_words": copy.deepcopy(base_res.get("aligned_words", [])),
                                        "output_sha256": out_hash,
                                    }
                                    state["baseline_asr"].update({
                                        "status": "completed",
                                        "output_sha256": out_hash,
                                        "elapsed_seconds": base_elapsed,
                                        "stage_timings_seconds": base_timings,
                                        "error_code": None,
                                    })
                        except Exception as exc:  # noqa: BLE001
                            baseline_asr_failed = True
                            state["baseline_asr"]["status"] = "failed"
                            state["baseline_asr"]["error_code"] = _safe_error_code(exc)
                        _save_state()

                # 4. 規定順で各候補を 1 件ずつ逐次実行
                if run_stop_outcome is None:
                    state["phase"] = "running"
                    ref_segments = list(manifest.get("utterances") or [])
                    unscored_regions = list(manifest.get("unscored_regions") or [])
                    warm_repeats = resolved_plan["warm_repeats"]

                    for pos, cand in enumerate(resolved_plan["candidates"]):
                        st_row = state["candidates"][pos]
                        ck_cold = compute_condition_key(
                            pcm_sha256=pcm_sha256,
                            ground_truth_sha256=ground_truth_sha256,
                            chunking_version=resolved_plan["chunking_version"],
                            merge_version=resolved_plan["merge_version"],
                            device_profile=resolved_plan["device_profile"],
                            trial_kind=TRIAL_KIND_COLD,
                        )
                        ck_warm = compute_condition_key(
                            pcm_sha256=pcm_sha256,
                            ground_truth_sha256=ground_truth_sha256,
                            chunking_version=resolved_plan["chunking_version"],
                            merge_version=resolved_plan["merge_version"],
                            device_profile=resolved_plan["device_profile"],
                            trial_kind=TRIAL_KIND_WARM,
                        )
                        st_row["condition_key_cold"] = ck_cold
                        st_row["condition_key_warm"] = ck_warm

                        # 既に実行中止が決定している場合、残り候補は未実行のまま閉じる。
                        if run_stop_outcome is not None:
                            if st_row["status"] == "pending":
                                st_row["status"] = run_stop_outcome
                                st_row["error_code"] = run_stop_error
                            candidate_summaries.append(_build_candidate_summary(
                                pos=pos,
                                cand=cand,
                                st_row=st_row,
                                ck_cold=ck_cold,
                                ck_warm=ck_warm,
                                warm_repeats=warm_repeats,
                                duration_seconds=duration_seconds,
                                baseline_asr_output_sha256=None,
                                cold_trial=None,
                                warm_trials=[],
                            ))
                            continue

                        # 実測不可候補の除外
                        if not cand["measurable"]:
                            st_row["status"] = "excluded"
                            st_row["excluded_reason"] = cand["unmeasurable_reason"] or "candidate_unavailable"
                            candidate_summaries.append(_build_candidate_summary(
                                pos=pos,
                                cand=cand,
                                st_row=st_row,
                                ck_cold=ck_cold,
                                ck_warm=ck_warm,
                                warm_repeats=warm_repeats,
                                duration_seconds=duration_seconds,
                                baseline_asr_output_sha256=None,
                                cold_trial=None,
                                warm_trials=[],
                            ))
                            continue

                        # 基準 ASR 失敗時、依存する分離比較候補は自動除外する
                        if baseline_asr_failed and cand["depends_on_baseline_asr"]:
                            st_row["status"] = "excluded"
                            st_row["excluded_reason"] = "baseline_asr_failed"
                            st_row["planned_trials"] = 0
                            state["progress"]["excluded_candidates"] += 1
                            _save_state()
                            candidate_summaries.append(_build_candidate_summary(
                                pos=pos,
                                cand=cand,
                                st_row=st_row,
                                ck_cold=ck_cold,
                                ck_warm=ck_warm,
                                warm_repeats=warm_repeats,
                                duration_seconds=duration_seconds,
                                baseline_asr_output_sha256=None,
                                cold_trial=None,
                                warm_trials=[],
                            ))
                            continue

                        # この候補の試行列: 初回 cold + 反復 warm_repeats 回
                        trial_plan: list[tuple[str, int, str]] = [(TRIAL_KIND_COLD, 0, ck_cold)]
                        for rep in range(1, warm_repeats + 1):
                            trial_plan.append((TRIAL_KIND_WARM, rep, ck_warm))

                        st_row["status"] = "running"
                        state["progress"].update({
                            "current_position": pos,
                            "current_candidate_id": cand["candidate_id"],
                            "current_mode": cand["mode"],
                            "current_stage": cand["stage_group"],
                        })
                        _save_state()

                        cold_trial: dict[str, Any] | None = None
                        warm_trials: list[dict[str, Any]] = []
                        cand_failed = False
                        cand_error_code: str | None = None

                        for trial_kind, repeat_index, trial_ck in trial_plan:
                            state["progress"]["current_trial_kind"] = trial_kind
                            state["progress"]["current_repeat_index"] = repeat_index
                            _save_state()

                            if before_trial_hook is not None:
                                before_trial_hook(cand, trial_kind, repeat_index, work_dir)

                            pre_outcome, pre_err, host_before, verified_pcm = _check_preconditions(
                                pcm_path=pcm_path,
                                expected_pcm_sha256=pcm_sha256,
                                baseline_swap_bytes=baseline_swap_bytes,
                            )
                            if pre_outcome is not None or verified_pcm is None:
                                run_stop_outcome = pre_outcome or "aborted"
                                run_stop_error = pre_err or "audio_entity_changed"
                                st_row["status"] = run_stop_outcome
                                st_row["error_code"] = run_stop_error
                                break

                            t_start = time.monotonic()
                            trial_record: dict[str, Any]
                            try:
                                if candidate_runner is None:
                                    raise ValueError("not_available")
                                reused_payload = (
                                    copy.deepcopy(baseline_asr_output)
                                    if cand["mode"] == MODE_DIARIZATION_STAGE
                                    else None
                                )
                                res = candidate_runner({
                                    "run_id": valid_id,
                                    "candidate": copy.deepcopy(cand),
                                    "mode": cand["mode"],
                                    "trial_kind": trial_kind,
                                    "repeat_index": repeat_index,
                                    "condition_key": trial_ck,
                                    "pcm_bytes": verified_pcm,
                                    "pcm_sha256": pcm_sha256,
                                    "sample_rate": sample_rate,
                                    "duration_seconds": duration_seconds,
                                    "baseline_asr_output": reused_payload,
                                    "chunking_version": resolved_plan["chunking_version"],
                                    "merge_version": resolved_plan["merge_version"],
                                    "device_profile": copy.deepcopy(resolved_plan["device_profile"]),
                                    "work_dir": work_dir,
                                    "on_child": _record_work,
                                })
                                t_end = time.monotonic()
                                host_after = _observe_host()

                                if not isinstance(res, dict) or res.get("ok") is not True:
                                    err_code = _sanitize_error_code_str(
                                        res.get("error_code") if isinstance(res, dict) else None
                                    )
                                    cand_failed = True
                                    cand_error_code = err_code
                                    trial_record = _make_failed_trial(
                                        trial_kind=trial_kind,
                                        repeat_index=repeat_index,
                                        condition_key=trial_ck,
                                        error_code=err_code,
                                        host_before=host_before,
                                        host_after=host_after,
                                    )
                                else:
                                    hyp_segments = res.get("hyp_segments")
                                    if not isinstance(hyp_segments, list):
                                        cand_failed = True
                                        cand_error_code = "result_invalid"
                                        trial_record = _make_failed_trial(
                                            trial_kind=trial_kind,
                                            repeat_index=repeat_index,
                                            condition_key=trial_ck,
                                            error_code="result_invalid",
                                            host_before=host_before,
                                            host_after=host_after,
                                        )
                                    else:
                                        if "elapsed_seconds" in res:
                                            raw_el = res["elapsed_seconds"]
                                            elapsed_sec = float(raw_el) if _is_nonneg_number(raw_el) else None
                                        else:
                                            elapsed_sec = max(0.0, t_end - t_start)

                                        real_rtf = (
                                            (elapsed_sec / duration_seconds)
                                            if (elapsed_sec is not None and duration_seconds is not None and duration_seconds > 0)
                                            else None
                                        )

                                        score_t0 = time.monotonic()
                                        raw_score = diar_score.score_diarization_recording(
                                            ref_segments,
                                            hyp_segments,
                                            unscored_regions=unscored_regions,
                                        )
                                        score_t1 = time.monotonic()
                                        sanitized_score = _sanitize_score(raw_score)

                                        raw_timings = res.get("stage_timings_seconds")
                                        stage_timings: dict[str, float | None] = {}
                                        for sk in STAGE_TIMING_KEYS:
                                            if isinstance(raw_timings, dict) and sk in raw_timings:
                                                v = raw_timings[sk]
                                                stage_timings[sk] = float(v) if _is_nonneg_number(v) else None
                                            elif sk == "score":
                                                stage_timings[sk] = max(0.0, score_t1 - score_t0)
                                            else:
                                                stage_timings[sk] = None

                                        res_load = res.get("host_load") if isinstance(res.get("host_load"), dict) else {}
                                        trial_host = _combine_host_load(host_before, host_after, res_load)

                                        out_sha = res.get("output_sha256")
                                        if type(out_sha) is not str or not SHA256_RE.fullmatch(out_sha):
                                            out_sha = payload_hash(hyp_segments)

                                        trial_record = {
                                            "trial_kind": trial_kind,
                                            "repeat_index": repeat_index,
                                            "condition_key": trial_ck,
                                            "status": "completed",
                                            "error_code": None,
                                            "elapsed_seconds": elapsed_sec,
                                            "real_rtf": real_rtf,
                                            "stage_timings_seconds": stage_timings,
                                            "host_load": trial_host,
                                            "output_sha256": out_sha,
                                            "score": sanitized_score,
                                        }
                            except Exception as exc:  # noqa: BLE001
                                cand_failed = True
                                cand_error_code = _safe_error_code(exc)
                                trial_record = _make_failed_trial(
                                    trial_kind=trial_kind,
                                    repeat_index=repeat_index,
                                    condition_key=trial_ck,
                                    error_code=cand_error_code,
                                    host_before=host_before,
                                    host_after=None,
                                )

                            if trial_kind == TRIAL_KIND_COLD:
                                cold_trial = trial_record
                            else:
                                warm_trials.append(trial_record)

                            if trial_record["status"] == "completed":
                                st_row["completed_trials"] += 1
                                state["progress"]["completed_trials"] += 1
                            else:
                                break
                            _save_state()

                        # 候補の最終状態確定（未完の試行がある候補は絶対に completed にしない）
                        if run_stop_outcome is not None:
                            pass
                        elif cand_failed or st_row["completed_trials"] < st_row["planned_trials"]:
                            any_candidate_failed = True
                            st_row["status"] = "failed"
                            st_row["error_code"] = cand_error_code or "audio_stage_failed"
                            state["progress"]["failed_candidates"] += 1
                        else:
                            st_row["status"] = "completed"
                            st_row["error_code"] = None
                            state["progress"]["completed_candidates"] += 1
                        _save_state()

                        candidate_summaries.append(_build_candidate_summary(
                            pos=pos,
                            cand=cand,
                            st_row=st_row,
                            ck_cold=ck_cold,
                            ck_warm=ck_warm,
                            warm_repeats=warm_repeats,
                            duration_seconds=duration_seconds,
                            baseline_asr_output_sha256=(
                                baseline_asr_output["output_sha256"]
                                if (cand["mode"] == MODE_DIARIZATION_STAGE and baseline_asr_output is not None)
                                else None
                            ),
                            cold_trial=cold_trial,
                            warm_trials=warm_trials,
                        ))
    except BaseException as exc:
        run_stop_outcome = "aborted"
        run_stop_error = _safe_error_code(exc)
        raise
    finally:
        # 5. 復帰確認（作業領域の掃除と前工程解放確認）を summary 保存より先に独立記録する
        state["phase"] = "recovering"
        state["progress"].update({
            "current_candidate_id": None,
            "current_mode": None,
            "current_stage": "recover",
            "current_trial_kind": None,
            "current_repeat_index": None,
        })
        rel_ok, rel_code = _check_release(release_verifier, root_path=root_path, run_dir=run_dir)
        cleaned_ok, removed_count = _cleanup_scoped_work_dir(run_dir, valid_id) if rel_ok else (False, 0)
        recovery_ok = cleaned_ok and rel_ok
        state["recovery_verified"] = recovery_ok
        state["recovery_required"] = not recovery_ok
        state["cleaned_artifacts_count"] = int(state.get("cleaned_artifacts_count", 0)) + removed_count
        if not recovery_ok and run_stop_error is None:
            run_stop_error = rel_code or "audio_release_pending"

        # 途中終了時の残り pending 候補を未完状態へ確定し、サマリ配列も候補順に揃える
        for pos, st_row in enumerate(state["candidates"]):
            if st_row["status"] in ("pending", "running"):
                st_row["status"] = run_stop_outcome or "aborted"
                if not st_row.get("error_code"):
                    st_row["error_code"] = run_stop_error
            if pos >= len(candidate_summaries):
                cand = resolved_plan["candidates"][pos]
                candidate_summaries.append(_build_candidate_summary(
                    pos=pos,
                    cand=cand,
                    st_row=st_row,
                    ck_cold=st_row.get("condition_key_cold"),
                    ck_warm=st_row.get("condition_key_warm"),
                    warm_repeats=resolved_plan["warm_repeats"],
                    duration_seconds=duration_seconds,
                    baseline_asr_output_sha256=None,
                    cold_trial=None,
                    warm_trials=[],
                ))

        # 実行結果の判定（未完・失敗・復帰未確認は絶対に completed にしない）
        completed_cands = sum(1 for c in state["candidates"] if c["status"] == "completed")
        if run_stop_outcome is not None:
            final_outcome = run_stop_outcome
            final_error = run_stop_error
        elif not recovery_ok:
            final_outcome = "aborted"
            final_error = run_stop_error or "audio_release_pending"
        elif baseline_asr_failed or any_candidate_failed:
            final_outcome = "partial_failed" if completed_cands > 0 else "failed"
            final_error = state["baseline_asr"].get("error_code") if baseline_asr_failed else "audio_stage_failed"
        elif completed_cands == 0:
            final_outcome = "unexecuted"
            final_error = "not_available"
        else:
            final_outcome = "completed"
            final_error = None

        state["outcome"] = final_outcome
        state["error_code"] = final_error
        state["phase"] = "publishing"
        with suppress(OSError, ValueError):
            _save_state()

        # 6. 集計保存（recovery_verified とは独立に成功・失敗を記録）
        summary_payload = {
            "schema_version": SCHEMA_VERSION,
            "run_id": valid_id,
            "diagnostic_only": DIAGNOSTIC_ONLY,
            "approval_eligible": APPROVAL_ELIGIBLE,
            "approval": None,
            "plan_digest": resolved_plan["plan_digest"],
            "settings_digest": resolved_plan["settings_digest"],
            "recorded_at": time.time(),
            "outcome": final_outcome,
            "error_code": final_error,
            "recovery_verified": recovery_ok,
            "synthesis_count": state["synthesis"]["synthesis_count"],
            "fixed_conditions": copy.deepcopy(state["fixed_conditions"]),
            "baseline_asr": copy.deepcopy(state["baseline_asr"]),
            "modes": {
                MODE_DIARIZATION_STAGE: [
                    c["candidate_id"] for c in resolved_plan["candidates"] if c["mode"] == MODE_DIARIZATION_STAGE
                ],
                MODE_END_TO_END: [
                    c["candidate_id"] for c in resolved_plan["candidates"] if c["mode"] == MODE_END_TO_END
                ],
            },
            "candidates": candidate_summaries,
        }

        try:
            if summary_writer is not None:
                written_sha = summary_writer(summary_path, summary_payload)
                if type(written_sha) is not str or not SHA256_RE.fullmatch(written_sha):
                    written_sha = payload_hash(summary_payload)
            else:
                written_sha = _write_private_json_atomic(summary_path, summary_payload, MAX_SUMMARY_BYTES)
            state["summary_saved"] = True
            state["summary_error_code"] = None
            state["summary_sha256"] = written_sha
        except Exception as exc:  # noqa: BLE001
            state["summary_saved"] = False
            state["summary_error_code"] = _safe_error_code(exc, default="llm_run_write_failed")
            state["summary_sha256"] = None
            if state["outcome"] == "completed":
                state["outcome"] = "summary_write_failed"
                state["error_code"] = state["summary_error_code"]

        state["phase"] = "finished"
        state["finished_at"] = time.time()
        state["succeeded"] = bool(
            state["phase"] == "finished"
            and state["outcome"] == "completed"
            and state["recovery_verified"] is True
            and state["summary_saved"] is True
        )
        with suppress(OSError, ValueError):
            _save_state()

        _release_locks()

    return {
        "state": state,
        "summary": summary_payload if state["summary_saved"] else None,
    }


def _combine_host_load(
    host_before: dict[str, Any] | None,
    host_after: dict[str, Any] | None,
    runner_load: dict[str, Any],
) -> dict[str, Any]:
    hb = host_before or {}
    ha = host_after or {}

    pressures = [p for p in (hb.get("pressure"), ha.get("pressure"), runner_load.get("pressure"))
                 if type(p) is int and p in (1, 2, 4)]
    headrooms = [h for h in (hb.get("headroom_bytes"), ha.get("headroom_bytes"), runner_load.get("headroom_bytes"))
                 if _is_nonneg_int(h)]
    rss_vals = [r for r in (hb.get("peak_rss_bytes"), ha.get("peak_rss_bytes"), runner_load.get("peak_rss_bytes"))
                if _is_nonneg_int(r)]
    lat_vals = [
        float(v)
        for v in (
            runner_load.get("normal_business_latency_ms"),
            ha.get("normal_business_latency_ms"),
            hb.get("normal_business_latency_ms"),
        )
        if _is_nonneg_number(v)
    ]

    swap_before = hb.get("swap_bytes") if _is_nonneg_int(hb.get("swap_bytes")) else None
    swap_after = ha.get("swap_bytes") if _is_nonneg_int(ha.get("swap_bytes")) else None
    swap_growth = (swap_after - swap_before) if (swap_before is not None and swap_after is not None) else None

    return {
        "memory_pressure": max(pressures) if pressures else None,
        "headroom_bytes": min(headrooms) if headrooms else None,
        "peak_rss_bytes": max(rss_vals) if rss_vals else None,
        "swap_bytes_before": swap_before,
        "swap_bytes_after": swap_after,
        "swap_growth_bytes": swap_growth,
        "normal_business_latency_ms": max(lat_vals) if lat_vals else None,
    }


def _make_failed_trial(
    *,
    trial_kind: str,
    repeat_index: int,
    condition_key: str,
    error_code: str,
    host_before: dict[str, Any] | None,
    host_after: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "trial_kind": trial_kind,
        "repeat_index": repeat_index,
        "condition_key": condition_key,
        "status": "failed",
        "error_code": error_code,
        "elapsed_seconds": None,
        "real_rtf": None,
        "stage_timings_seconds": {sk: None for sk in STAGE_TIMING_KEYS},
        "host_load": _combine_host_load(host_before, host_after, {}),
        "output_sha256": None,
        "score": None,
    }


def _build_candidate_summary(
    *,
    pos: int,
    cand: dict[str, Any],
    st_row: dict[str, Any],
    ck_cold: str | None,
    ck_warm: str | None,
    warm_repeats: int,
    duration_seconds: float | None,
    baseline_asr_output_sha256: str | None,
    cold_trial: dict[str, Any] | None,
    warm_trials: list[dict[str, Any]],
) -> dict[str, Any]:
    warm_agg = _aggregate_warm_trials(
        warm_trials,
        planned_count=warm_repeats if cand["measurable"] and st_row["excluded_reason"] is None else 0,
        condition_key_warm=ck_warm,
    )
    warm_rtf_median = warm_agg["real_rtf"]["median"]
    projected_30m = (warm_rtf_median * 1800.0) if warm_rtf_median is not None else None

    completed_warm = [t for t in warm_trials if t.get("status") == "completed"]
    rep_score = None
    if completed_warm:
        rep_score = completed_warm[-1].get("score")
    elif cold_trial is not None and cold_trial.get("status") == "completed":
        rep_score = cold_trial.get("score")

    return {
        "position": pos,
        "comparison_axis": {
            "candidate_id": cand["candidate_id"],
            "display_name": cand["display_name"],
            "stage_group": cand["stage_group"],
            "mode": cand["mode"],
            "reuses_baseline_asr": cand["reuses_baseline_asr"],
            "depends_on_baseline_asr": cand["depends_on_baseline_asr"],
            "asr_profile": cand["asr_profile"],
            "aligner_profile": cand["aligner_profile"],
            "diarizer_profile": cand["diarizer_profile"],
            "config_digest": cand["config_digest"],
        },
        "asr_source": "baseline_reused" if cand["reuses_baseline_asr"] else "full_pipeline",
        "status": st_row["status"],
        "excluded_reason": st_row.get("excluded_reason"),
        "error_code": st_row.get("error_code"),
        "condition_keys": {
            "cold": ck_cold,
            "warm": ck_warm,
        },
        "baseline_asr_output_sha256": baseline_asr_output_sha256,
        "duration_basis": {
            "actual_duration_seconds": duration_seconds,
            "projected_30m_seconds_warm_median": projected_30m,
            "projected_30m_is_estimate": True,
        },
        "cold": cold_trial,
        "warm_repeats": warm_agg,
        "representative_score": rep_score,
    }


def _safe_public_code(raw: Any) -> str | None:
    if raw is None:
        return None
    return _sanitize_error_code_str(raw)


def _safe_public_device_profile(raw: Any) -> dict[str, Any] | str | None:
    if raw is None:
        return None
    try:
        return _normalize_device_profile(raw)
    except ValueError:
        return None


def public_status_view(state: dict[str, Any]) -> dict[str, Any]:
    """CLI・画面向けの安全な公開状態辞書を返す（会話本文・ファイルパス・秘密値非含有）。"""
    raw_synth = state.get("synthesis") or {}
    raw_base = state.get("baseline_asr") or {}
    raw_fixed = state.get("fixed_conditions") or {}
    raw_prog = state.get("progress") or {}
    raw_cands = state.get("candidates") or []

    safe_cands = []
    for item in raw_cands:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("candidate_id") or "")
        safe_cands.append({
            "position": item.get("position"),
            "candidate_id": cid if TOKEN_RE.fullmatch(cid) else "",
            "display_name": _sanitize_label(item.get("display_name", cid)) or (cid if TOKEN_RE.fullmatch(cid) else ""),
            "stage_group": item.get("stage_group"),
            "mode": item.get("mode"),
            "reuses_baseline_asr": bool(item.get("reuses_baseline_asr", False)),
            "depends_on_baseline_asr": bool(item.get("depends_on_baseline_asr", False)),
            "asr_profile": item.get("asr_profile"),
            "aligner_profile": item.get("aligner_profile"),
            "diarizer_profile": item.get("diarizer_profile"),
            "config_digest": item.get("config_digest"),
            "status": item.get("status"),
            "excluded_reason": _safe_public_code(item.get("excluded_reason")),
            "error_code": _safe_public_code(item.get("error_code")),
            "completed_trials": int(item.get("completed_trials", 0)),
            "planned_trials": int(item.get("planned_trials", 0)),
            "condition_key_cold": item.get("condition_key_cold"),
            "condition_key_warm": item.get("condition_key_warm"),
        })

    return {
        "schema_version": state.get("schema_version", SCHEMA_VERSION),
        "run_id": state.get("run_id"),
        "diagnostic_only": DIAGNOSTIC_ONLY,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval": None,
        "phase": state.get("phase"),
        "outcome": state.get("outcome"),
        "succeeded": bool(state.get("succeeded", False)),
        "error_code": _safe_public_code(state.get("error_code")),
        "plan_digest": state.get("plan_digest"),
        "settings_digest": state.get("settings_digest"),
        "created_at": state.get("created_at"),
        "started_at": state.get("started_at"),
        "updated_at": state.get("updated_at"),
        "finished_at": state.get("finished_at"),
        "alive": bool(state.get("alive", False)),
        "cancel_requested": bool(state.get("cancel_requested", False)),
        "interrupted": bool(state.get("interrupted", False)),
        "recovery_verified": bool(state.get("recovery_verified", False)),
        "recovery_required": bool(state.get("recovery_required", False)),
        "summary_saved": bool(state.get("summary_saved", False)),
        "summary_error_code": _safe_public_code(state.get("summary_error_code")),
        "summary_sha256": state.get("summary_sha256"),
        "orphan_cleanup_performed": bool(state.get("orphan_cleanup_performed", False)),
        "cleaned_artifacts_count": int(state.get("cleaned_artifacts_count", 0)),
        "synthesis": {
            "status": raw_synth.get("status"),
            "synthesis_count": int(raw_synth.get("synthesis_count", 0)),
            "corpus_kind": raw_synth.get("corpus_kind"),
            "corpus_sha256": raw_synth.get("corpus_sha256"),
            "pcm_sha256": raw_synth.get("pcm_sha256"),
            "ground_truth_sha256": raw_synth.get("ground_truth_sha256"),
            "condition_fingerprint": raw_synth.get("condition_fingerprint"),
            "duration_seconds": raw_synth.get("duration_seconds"),
            "sample_rate": raw_synth.get("sample_rate"),
            "unique_case_count": raw_synth.get("unique_case_count"),
            "error_code": _safe_public_code(raw_synth.get("error_code")),
            "unexecuted_reason": raw_synth.get("unexecuted_reason"),
        },
        "baseline_asr": {
            "required": bool(raw_base.get("required", False)),
            "status": raw_base.get("status"),
            "asr_profile": raw_base.get("asr_profile"),
            "aligner_profile": raw_base.get("aligner_profile"),
            "output_sha256": raw_base.get("output_sha256"),
            "elapsed_seconds": raw_base.get("elapsed_seconds"),
            "stage_timings_seconds": copy.deepcopy(raw_base.get("stage_timings_seconds") or {}),
            "error_code": _safe_public_code(raw_base.get("error_code")),
        },
        "fixed_conditions": {
            "corpus_kind": raw_fixed.get("corpus_kind"),
            "corpus_sha256": raw_fixed.get("corpus_sha256"),
            "pcm_sha256": raw_fixed.get("pcm_sha256"),
            "ground_truth_sha256": raw_fixed.get("ground_truth_sha256"),
            "chunking_version": raw_fixed.get("chunking_version"),
            "merge_version": raw_fixed.get("merge_version"),
            "device_profile": _safe_public_device_profile(raw_fixed.get("device_profile")),
            "warm_repeats": raw_fixed.get("warm_repeats"),
            "duration_seconds": raw_fixed.get("duration_seconds"),
            "sample_rate": raw_fixed.get("sample_rate"),
        },
        "progress": copy.deepcopy(raw_prog),
        "candidates": safe_cands,
    }
