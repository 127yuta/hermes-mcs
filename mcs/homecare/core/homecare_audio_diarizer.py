"""pyannote Community-1 と FluidAudio Offline のローカル話者分離アダプターと共通出力スキーマを提供する。

両アダプターは互いに独立して動作し、同一の共通出力スキーマ（``DiarizationOutput``）を返す。
録音内の匿名話者番号（``S1``, ``S2``, ...）と 16kHz 半開区間 ``[start_sample, end_sample)`` および
同時発話フラグ（``overlap``）のみを扱い、音声波形・声の特徴量・埋め込み・認証トークン・絶対パスを
出力や証跡へ一切残さない。ネットワーク通信や未承認の機器フォールバックも行わない。
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
from typing import Any

import homecare_audio_isolation as iso
from mcs_util import payload_hash

SAMPLE_RATE = iso.SAMPLE_RATE
SAMPLE_BYTES = iso.SAMPLE_BYTES
MAX_SAMPLES = iso.MAX_SAMPLES

DIARIZATION_STATUSES = frozenset({"ok", "silent", "unavailable", "failed", "cancelled", "not_run"})

PYANNOTE_ADAPTER = "pyannote_local"
FLUIDAUDIO_ADAPTER = "fluidaudio_diarizer"
NO_DIARIZER_ADAPTER = "none"

PYANNOTE_MODEL_ID = "pyannote/speaker-diarization-community-1"
PYANNOTE_CONFIG_MPS = "pyannote_community_1_mps"
PYANNOTE_CONFIG_CPU = "pyannote_community_1_cpu"

FLUIDAUDIO_CONFIG_STANDARD = "fluidaudio_offline_standard"
FLUIDAUDIO_CONFIG_SHORT_TURN = "fluidaudio_offline_short_turn"

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,80}$")
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CANONICAL_SPEAKER_RE = re.compile(r"^S[1-9][0-9]{0,2}$")
_ABS_PATH_RE = re.compile(r"(?:^|[\s'\"(=])/(?:Users|private|var|tmp|opt|etc|Volumes|System|Library)/")

# 子プロセスへ絶対に渡さない環境変数（認証情報・プロキシ等）。
FORBIDDEN_CHILD_ENV_KEYS = frozenset({
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
    "HUGGINGFACE_HUB_TOKEN",
    "HUGGINGFACE_TOKEN",
    "PYANNOTE_TOKEN",
    "PYANNOTE_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GOOGLE_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
})

# 音響特徴・埋め込み・生音声・認証情報・ファイルパスを示す禁止キー。
FORBIDDEN_OUTPUT_KEYS = frozenset({
    "embedding",
    "embeddings",
    "speaker_embedding",
    "speaker_embeddings",
    "voiceprint",
    "voiceprints",
    "acoustic_features",
    "features",
    "mfcc",
    "fbank",
    "xvector",
    "ivector",
    "pcm",
    "audio",
    "audio_bytes",
    "waveform",
    "wav",
    "token",
    "hf_token",
    "auth_token",
    "secret",
    "api_key",
    "file_path",
    "abs_path",
    "audio_path",
    "temp_path",
    "workdir",
    "weights_path",
    "model_path",
    "stderr",
})

UNAVAILABLE_REASONS = frozenset({
    "diarization_not_run",
    "license_terms_unacknowledged",
    "weights_missing",
    "model_missing",
    "artifact_hash_mismatch",
    "artifact_permissions",
    "artifact_symlink_rejected",
    "network_required_environment",
    "mps_unavailable_no_unapproved_fallback",
    "exclusive_only_not_allowed",
    "cancelled",
    "timeout",
    "release_failed",
    "initial_cache_unavailable",
    "overlap_default_changed",
    "implicit_sdk_default_rejected",
    "streaming_mode_not_supported",
    "mmap_cleanup_failed",
    "mmap_setup_failed",
    "output_invalid",
    "non_anonymous_speaker_rejected",
    "worker_failed",
    "platform_unsupported",
})


class DiarizationError(RuntimeError):
    """内容・パス・認証情報を一切含まない話者分離の詳細エラー。"""

    def __init__(self, code: str, *, adapter: str | None = None):
        safe_code = code if isinstance(code, str) and _REASON_RE.fullmatch(code) else "worker_failed"
        super().__init__(safe_code)
        self.code = safe_code
        self.adapter = adapter


@dataclass(frozen=True)
class DiarizationSegment:
    """1 録音区間内の匿名話者区間。重複区間を ``overlap`` で保持する。"""

    speaker_label: str
    start_sample: int
    end_sample: int
    overlap: bool = False
    confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "speaker_label": self.speaker_label,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
            "overlap": self.overlap,
        }
        if self.confidence is not None:
            out["confidence"] = self.confidence
        return out

    def to_v2_row(self) -> dict[str, Any]:
        """``homecare_audio_isolation.validate_diarize`` 互換の行辞書を返す。"""
        row: dict[str, Any] = {
            "speaker_label": self.speaker_label,
            "start_sample": self.start_sample,
            "end_sample": self.end_sample,
        }
        if self.confidence is not None:
            row["confidence"] = self.confidence
        return row


@dataclass(frozen=True)
class DeviceObservability:
    """ローカル事前配置・コンパイル・計算機器別の観測可否と実測値。未計測は ``None``。"""

    requested_device: str
    actual_device: str | None = None
    predeployed: bool = False
    compiled_locally: bool | None = None
    cpu_observed: bool | None = None
    gpu_observed: bool | None = None
    ane_observed: bool | None = None
    cpu_seconds: float | None = None
    gpu_seconds: float | None = None
    ane_seconds: float | None = None
    ane_confirmed: bool = False
    observability_level: str = "unmeasured"

    def public(self) -> dict[str, Any]:
        """未計測の機器別実績を 0 に丸めず ``None`` のまま返す公開辞書。"""
        return {
            "requested_device": self.requested_device,
            "actual_device": self.actual_device,
            "predeployed": self.predeployed,
            "compiled_locally": self.compiled_locally,
            "cpu_observed": self.cpu_observed,
            "gpu_observed": self.gpu_observed,
            "ane_observed": self.ane_observed,
            "cpu_seconds": self.cpu_seconds,
            "gpu_seconds": self.gpu_seconds,
            "ane_seconds": self.ane_seconds,
            "ane_confirmed": self.ane_confirmed,
            "observability_level": self.observability_level,
        }


@dataclass(frozen=True)
class DiarizationOutput:
    """pyannote Community-1 と FluidAudio Offline で完全共通の話者分離出力スキーマ。"""

    adapter: str
    config_name: str
    config_digest: str
    status: str
    segments: tuple[DiarizationSegment, ...]
    total_samples: int
    device_requested: str
    device_actual: str | None
    fallback_occurred: bool
    load_seconds: float | None
    run_seconds: float | None
    release_seconds: float | None
    unavailable_reason: str | None
    cleanup_verified: bool = True
    sample_rate: int = SAMPLE_RATE
    interrupted: bool = False
    device_observability: DeviceObservability | None = None

    @property
    def speaker_count(self) -> int:
        return len({seg.speaker_label for seg in self.segments})

    @property
    def has_overlap(self) -> bool:
        return any(seg.overlap for seg in self.segments)

    def to_v2_rows(self) -> list[dict[str, Any]]:
        """工程別隔離プロトコル v2 互換の行一覧を返す。"""
        return [seg.to_v2_row() for seg in self.segments]

    def evidence(self) -> dict[str, Any]:
        """音声・埋め込み・認証情報・絶対パスを一切含まない固定スキーマの証跡辞書。"""
        return {
            "adapter": self.adapter,
            "config_name": self.config_name,
            "config_digest": self.config_digest,
            "status": self.status,
            "total_samples": self.total_samples,
            "sample_rate": self.sample_rate,
            "segment_count": len(self.segments),
            "speaker_count": self.speaker_count,
            "has_overlap": self.has_overlap,
            "interrupted": self.interrupted,
            "device_requested": self.device_requested,
            "device_actual": self.device_actual,
            "fallback_occurred": self.fallback_occurred,
            "load_seconds": self.load_seconds,
            "run_seconds": self.run_seconds,
            "release_seconds": self.release_seconds,
            "unavailable_reason": self.unavailable_reason,
            "cleanup_verified": self.cleanup_verified,
            "device_observability": (
                self.device_observability.public() if self.device_observability is not None else None
            ),
            "segments": [seg.to_dict() for seg in self.segments],
        }


def _is_int(value: Any) -> bool:
    return type(value) is int


def _valid_nonneg_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or type(value) not in (int, float):
        return None
    fval = float(value)
    if not math.isfinite(fval) or fval < 0.0:
        return None
    return fval


def _clean_reason(raw: Any, default: str = "worker_failed") -> str:
    if isinstance(raw, str) and raw in UNAVAILABLE_REASONS:
        return raw
    if isinstance(raw, str) and _REASON_RE.fullmatch(raw):
        return raw
    return default


def _sanitize_device_label(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower()
    if cleaned in ("cpu", "mps", "gpu", "ane", "metal", "coreml", "coreml_auto", "unknown", "none"):
        return cleaned
    return None


def contains_forbidden_evidence(obj: Any) -> bool:
    """出力や証跡に禁止キー（埋め込み・認証情報・生音声・パス）や絶対パスが含まれるか検査する。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in FORBIDDEN_OUTPUT_KEYS:
                return True
            if contains_forbidden_evidence(v):
                return True
        return False
    if isinstance(obj, (list, tuple)):
        return any(contains_forbidden_evidence(item) for item in obj)
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return True
    if isinstance(obj, str):
        if _ABS_PATH_RE.search(obj):
            return True
        if obj.startswith("hf_") and len(obj) >= 12:
            return True
        return False
    return False


def build_offline_diarizer_env(
    workdir: Path | str,
    *,
    device: str = "cpu",
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """認証トークン非伝達・オフライン固定・テレメトリ無効の最小子プロセス環境を構築する。"""
    wd = str(Path(workdir))
    env: dict[str, str] = {
        "TMPDIR": wd,
        "HOME": wd,
        "XDG_CACHE_HOME": wd,
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "PYANNOTE_METRICS_ENABLED": "0",
        "NO_PROXY": "*",
        "LC_ALL": "C",
    }
    if device == "mps":
        # 未承認の CPU 自動フォールバックを抑止する。
        env["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"
    if extra_env:
        for key, value in extra_env.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("invalid_fields")
            if key in FORBIDDEN_CHILD_ENV_KEYS or key.upper() in FORBIDDEN_CHILD_ENV_KEYS:
                continue
            if "TOKEN" in key.upper() or "SECRET" in key.upper() or "API_KEY" in key.upper():
                continue
            if "PROXY" in key.upper() and key.upper() != "NO_PROXY":
                continue
            env[key] = value
    # 最後に安全設定を強制上書きする。
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    env["DO_NOT_TRACK"] = "1"
    env["PYANNOTE_METRICS_ENABLED"] = "0"
    env["NO_PROXY"] = "*"
    if device == "mps":
        env["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"
    return env


def _verify_local_file(
    path: Path,
    *,
    expected_sha256: str | None = None,
    require_executable: bool = False,
) -> tuple[bool, str]:
    """ローカル配置物を symlink 禁止・権限確認・任意 SHA-256 で検証する。"""
    if not isinstance(path, Path) or not path.is_absolute():
        return False, "weights_missing"
    if path.is_symlink() or path.parent.is_symlink():
        return False, "artifact_symlink_rejected"
    if not path.exists():
        return False, "weights_missing"
    try:
        info = os.lstat(path)
    except OSError:
        return False, "weights_missing"
    if stat.S_ISLNK(info.st_mode):
        return False, "artifact_symlink_rejected"
    if info.st_uid != os.getuid() or (info.st_mode & 0o022):
        return False, "artifact_permissions"
    if stat.S_ISDIR(info.st_mode):
        if require_executable:
            return False, "artifact_permissions"
        if expected_sha256 is not None:
            # ディレクトリ配置物は相対ファイル一覧と内容の決定論ハッシュで照合する。
            digest = _directory_digest(path)
            if digest is None:
                return False, "artifact_symlink_rejected"
            if digest != expected_sha256:
                return False, "artifact_hash_mismatch"
        return True, ""
    if not stat.S_ISREG(info.st_mode):
        return False, "artifact_permissions"
    if require_executable and not (info.st_mode & stat.S_IXUSR):
        return False, "artifact_permissions"
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not _HEX64_RE.fullmatch(expected_sha256):
            return False, "artifact_hash_mismatch"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            return False, "weights_missing"
        if actual != expected_sha256:
            return False, "artifact_hash_mismatch"
    return True, ""


def _directory_digest(root: Path) -> str | None:
    h = hashlib.sha256()
    entries: list[Path] = []
    for cur, dirs, files in os.walk(root, followlinks=False):
        cur_p = Path(cur)
        dirs.sort()
        files.sort()
        for d in dirs:
            if (cur_p / d).is_symlink():
                return None
        for f in files:
            fp = cur_p / f
            if fp.is_symlink():
                return None
            entries.append(fp)
    for fp in entries:
        rel = fp.relative_to(root).as_posix().encode("utf-8")
        h.update(rel)
        h.update(b"\x00")
        try:
            fd = os.open(fp, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
        except OSError:
            return None
        h.update(b"\x00")
    return h.hexdigest()


def canonicalize_and_mark_segments(
    raw_segments: Any,
    total_samples: int,
    *,
    allow_empty: bool = False,
) -> tuple[DiarizationSegment, ...]:
    """ワーカー出力を検証し、録音内匿名 ID（``S1``, ``S2``, ...）付与と重複判定を行う。

    別録音区間とは一切状態を共有せず、毎回初出順に ``S1`` から採番する。
    埋め込み・特徴量・氏名・職種ラベルは一切保持せず、匿名形式以外は拒否する。
    """
    if not _is_int(total_samples) or not (1 <= total_samples <= MAX_SAMPLES):
        raise ValueError("invalid_fields")
    if not isinstance(raw_segments, (list, tuple)):
        raise DiarizationError("output_invalid")
    if not raw_segments:
        if allow_empty:
            return ()
        raise DiarizationError("output_invalid")
    if len(raw_segments) > iso.STAGE_LIMITS["diarize"].max_rows:
        raise DiarizationError("output_invalid")

    parsed: list[tuple[int, int, str, float | None]] = []
    for item in raw_segments:
        if not isinstance(item, dict):
            raise DiarizationError("output_invalid")
        raw_label = item.get("speaker_label")
        if raw_label is None and "speaker" in item:
            raw_label = item.get("speaker")
        if not isinstance(raw_label, str) or not iso.ANONYMOUS_SPEAKER_RE.fullmatch(raw_label):
            raise DiarizationError("non_anonymous_speaker_rejected")
        start_s = item.get("start_sample")
        end_s = item.get("end_sample")
        if (
            not _is_int(start_s)
            or not _is_int(end_s)
            or not (0 <= start_s < end_s <= total_samples)
        ):
            raise DiarizationError("output_invalid")
        conf_raw = item.get("confidence")
        conf: float | None = None
        if conf_raw is not None:
            if isinstance(conf_raw, bool) or type(conf_raw) not in (int, float):
                raise DiarizationError("output_invalid")
            conf_f = float(conf_raw)
            if not math.isfinite(conf_f) or not (0.0 <= conf_f <= 1.0):
                raise DiarizationError("output_invalid")
            conf = conf_f
        parsed.append((start_s, end_s, raw_label, conf))

    # 時系列（開始・終了・元ラベル）でソートし、録音内で初出順に S1, S2, ... を振る。
    parsed.sort(key=lambda row: (row[0], row[1], row[2]))
    label_map: dict[str, str] = {}
    mapped: list[tuple[int, int, str, float | None]] = []
    for start_s, end_s, raw_label, conf in parsed:
        canon = label_map.get(raw_label)
        if canon is None:
            next_num = len(label_map) + 1
            if next_num > 999:
                raise DiarizationError("output_invalid")
            canon = f"S{next_num}"
            label_map[raw_label] = canon
        mapped.append((start_s, end_s, canon, conf))

    # 異なる話者同士の時間重なり（max(s1, s2) < min(e1, e2)）を O(D * K_active) スイープで検出する。
    overlaps = [False] * len(mapped)
    active: list[tuple[int, int, str]] = []  # (end_sample, index, speaker_label)
    for idx, (start_s, end_s, spk, _conf) in enumerate(mapped):
        still_active: list[tuple[int, int, str]] = []
        for a_end, a_idx, a_spk in active:
            if a_end > start_s:
                still_active.append((a_end, a_idx, a_spk))
                if a_spk != spk:
                    overlaps[idx] = True
                    overlaps[a_idx] = True
        still_active.append((end_s, idx, spk))
        active = still_active

    result = tuple(
        DiarizationSegment(
            speaker_label=spk,
            start_sample=start_s,
            end_sample=end_s,
            overlap=overlaps[idx],
            confidence=conf,
        )
        for idx, (start_s, end_s, spk, conf) in enumerate(mapped)
    )
    return result


def run_without_diarization(
    total_samples: int,
    *,
    reason: str = "diarization_not_run",
    interrupted: bool = False,
) -> DiarizationOutput:
    """話者分離が利用不能または未設定でも分離なし試験を成立させる共通出力を返す。"""
    if not _is_int(total_samples) or not (1 <= total_samples <= MAX_SAMPLES):
        raise ValueError("invalid_fields")
    digest = payload_hash({"adapter": NO_DIARIZER_ADAPTER, "config_name": "none", "version": 1})
    return DiarizationOutput(
        adapter=NO_DIARIZER_ADAPTER,
        config_name="none",
        config_digest=digest,
        status="not_run",
        segments=(),
        total_samples=total_samples,
        device_requested="none",
        device_actual=None,
        fallback_occurred=False,
        load_seconds=None,
        run_seconds=None,
        release_seconds=None,
        unavailable_reason=_clean_reason(reason, default="diarization_not_run"),
        cleanup_verified=True,
        interrupted=bool(interrupted),
        device_observability=None,
    )


def _scan_input_pcm(
    pcm_source: Any,
    total_samples: int,
    *,
    read_samples: Callable[[int, int], bytes] | None = None,
) -> bool:
    """PCM を一括複製せず走査し、非無音かどうかを返す。"""
    if not _is_int(total_samples) or not (1 <= total_samples <= MAX_SAMPLES):
        raise ValueError("invalid_fields")
    scanned, nonzero = iso.scan_pcm(pcm_source, total_samples=total_samples, read_samples=read_samples)
    if scanned != total_samples:
        raise ValueError("invalid_fields")
    return nonzero


# ---- VA09 (#1668): pyannote Community-1 オフライン話者分離アダプター ----

@dataclass(frozen=True)
class PyannoteConfig:
    """pyannote Community-1 のオフライン固定構成。MPS と CPU は必ず別構成・別ハッシュで管理する。"""

    config_name: str
    device: str
    weights_sha256: str
    model_id: str = PYANNOTE_MODEL_ID
    runtime_version: str = "community-1-offline"
    num_speakers: int | None = None
    min_speakers: int | None = None
    max_speakers: int | None = None
    output_track: str = "speaker_diarization"
    preserve_overlap: bool = True
    license_acknowledged: bool = True

    def __post_init__(self) -> None:
        if self.device not in ("mps", "cpu"):
            raise ValueError("invalid_fields")
        if not isinstance(self.config_name, str) or not _TOKEN_RE.fullmatch(self.config_name):
            raise ValueError("invalid_fields")
        if not isinstance(self.weights_sha256, str) or not _HEX64_RE.fullmatch(self.weights_sha256):
            raise ValueError("invalid_fields")
        if not isinstance(self.model_id, str) or not _TOKEN_RE.fullmatch(self.model_id):
            raise ValueError("invalid_fields")
        if not isinstance(self.runtime_version, str) or not _TOKEN_RE.fullmatch(self.runtime_version):
            raise ValueError("invalid_fields")
        if self.num_speakers is not None and (not _is_int(self.num_speakers) or not (1 <= self.num_speakers <= 16)):
            raise ValueError("invalid_fields")
        if self.min_speakers is not None and (not _is_int(self.min_speakers) or not (1 <= self.min_speakers <= 16)):
            raise ValueError("invalid_fields")
        if self.max_speakers is not None and (not _is_int(self.max_speakers) or not (1 <= self.max_speakers <= 16)):
            raise ValueError("invalid_fields")
        if (
            self.min_speakers is not None
            and self.max_speakers is not None
            and self.min_speakers > self.max_speakers
        ):
            raise ValueError("invalid_fields")
        if not isinstance(self.preserve_overlap, bool):
            raise ValueError("invalid_fields")
        if not isinstance(self.license_acknowledged, bool):
            raise ValueError("invalid_fields")

    @property
    def config_digest(self) -> str:
        """MPS/CPU・重みハッシュ・話者数設定・重複保持を含む固定指紋。"""
        return payload_hash({
            "adapter": PYANNOTE_ADAPTER,
            "config_name": self.config_name,
            "model_id": self.model_id,
            "runtime_version": self.runtime_version,
            "device": self.device,
            "weights_sha256": self.weights_sha256,
            "num_speakers": self.num_speakers,
            "min_speakers": self.min_speakers,
            "max_speakers": self.max_speakers,
            "output_track": self.output_track,
            "preserve_overlap": self.preserve_overlap,
            "allow_unapproved_cpu_fallback": False,
        })

    def registry_diarizer_block(self) -> dict[str, Any]:
        """``homecare_audio_registry`` の ``diarizer`` フィールド互換の辞書を返す。"""
        thresholds: dict[str, Any] = {
            "device": self.device,
            "preserve_overlap": self.preserve_overlap,
            "output_track": self.output_track,
        }
        if self.num_speakers is not None:
            thresholds["num_speakers"] = self.num_speakers
        if self.min_speakers is not None:
            thresholds["min_speakers"] = self.min_speakers
        if self.max_speakers is not None:
            thresholds["max_speakers"] = self.max_speakers
        return {
            "method": PYANNOTE_ADAPTER,
            "runtime_version": self.runtime_version,
            "thresholds": thresholds,
        }


def pyannote_mps_config(
    *,
    weights_sha256: str,
    num_speakers: int | None = None,
    min_speakers: int | None = None,
    max_speakers: int | None = None,
    license_acknowledged: bool = True,
    runtime_version: str = "community-1-offline",
) -> PyannoteConfig:
    """pyannote Community-1 MPS 構成（未承認 CPU フォールバック禁止）を生成する。"""
    return PyannoteConfig(
        config_name=PYANNOTE_CONFIG_MPS,
        device="mps",
        weights_sha256=weights_sha256,
        runtime_version=runtime_version,
        num_speakers=num_speakers,
        min_speakers=min_speakers,
        max_speakers=max_speakers,
        output_track="speaker_diarization",
        preserve_overlap=True,
        license_acknowledged=license_acknowledged,
    )


def pyannote_cpu_config(
    *,
    weights_sha256: str,
    num_speakers: int | None = None,
    min_speakers: int | None = None,
    max_speakers: int | None = None,
    license_acknowledged: bool = True,
    runtime_version: str = "community-1-offline",
) -> PyannoteConfig:
    """pyannote Community-1 CPU 構成（MPS と別構成・別ハッシュ）を生成する。"""
    return PyannoteConfig(
        config_name=PYANNOTE_CONFIG_CPU,
        device="cpu",
        weights_sha256=weights_sha256,
        runtime_version=runtime_version,
        num_speakers=num_speakers,
        min_speakers=min_speakers,
        max_speakers=max_speakers,
        output_track="speaker_diarization",
        preserve_overlap=True,
        license_acknowledged=license_acknowledged,
    )


class PyannoteDiarizerAdapter:
    """pyannote Community-1 のオフライン話者分離アダプター（#1668）。

    ローカル固定重みから 1 録音区間全体を処理し、``speaker_diarization`` の重複区間を保持する。
    MPS 構成では未承認 CPU フォールバックを一切許可せず、認証トークン非伝達・テレメトリ無効・
    埋め込み非保存・解放確認を強制する。
    """

    def __init__(
        self,
        config: PyannoteConfig,
        *,
        weights_path: Path | str | None = None,
        verify_weights_hash: bool = True,
        mps_available: bool | Callable[[], bool] | None = None,
        network_required: bool = False,
        worker: Callable[..., dict[str, Any]] | None = None,
        release_hook: Callable[[Path], bool] | None = None,
        temp_root: Path | str | None = None,
    ) -> None:
        if not isinstance(config, PyannoteConfig):
            raise ValueError("invalid_fields")
        self.config = config
        self.weights_path = Path(weights_path) if weights_path is not None else None
        self.verify_weights_hash = bool(verify_weights_hash)
        self._mps_available = mps_available
        self._network_required = bool(network_required)
        self._worker = worker
        self._release_hook = release_hook
        self._temp_root = Path(temp_root) if temp_root is not None else None

    def _unavailable(
        self,
        total_samples: int,
        reason: str,
        *,
        status: str = "unavailable",
        device_actual: str | None = None,
        fallback_occurred: bool = False,
        load_seconds: float | None = None,
        run_seconds: float | None = None,
        release_seconds: float | None = None,
        cleanup_verified: bool = True,
        interrupted: bool = False,
        obs: DeviceObservability | None = None,
    ) -> DiarizationOutput:
        return DiarizationOutput(
            adapter=PYANNOTE_ADAPTER,
            config_name=self.config.config_name,
            config_digest=self.config.config_digest,
            status=status,
            segments=(),
            total_samples=total_samples,
            device_requested=self.config.device,
            device_actual=device_actual,
            fallback_occurred=fallback_occurred,
            load_seconds=load_seconds,
            run_seconds=run_seconds,
            release_seconds=release_seconds,
            unavailable_reason=_clean_reason(reason),
            cleanup_verified=cleanup_verified,
            interrupted=interrupted,
            device_observability=obs,
        )

    def _check_mps(self) -> bool:
        if self._mps_available is None:
            return True
        if callable(self._mps_available):
            return bool(self._mps_available())
        return bool(self._mps_available)

    def diarize(
        self,
        pcm_source: Any,
        total_samples: int,
        *,
        read_samples: Callable[[int, int], bytes] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        interrupted: bool = False,
    ) -> DiarizationOutput:
        """1 録音区間全体の PCM に対してオフライン話者分離を実行する。"""
        nonzero = _scan_input_pcm(pcm_source, total_samples, read_samples=read_samples)

        if cancel_check is not None and cancel_check():
            return self._unavailable(
                total_samples, "cancelled", status="cancelled", interrupted=interrupted,
            )

        if not self.config.license_acknowledged:
            return self._unavailable(
                total_samples, "license_terms_unacknowledged", interrupted=interrupted,
            )

        if self.config.output_track != "speaker_diarization" or not self.config.preserve_overlap:
            return self._unavailable(
                total_samples, "exclusive_only_not_allowed", status="failed", interrupted=interrupted,
            )

        if self._network_required:
            return self._unavailable(
                total_samples, "network_required_environment", interrupted=interrupted,
            )

        if self.weights_path is None:
            return self._unavailable(total_samples, "weights_missing", interrupted=interrupted)
        ok_weights, weight_err = _verify_local_file(
            self.weights_path,
            expected_sha256=self.config.weights_sha256 if self.verify_weights_hash else None,
        )
        if not ok_weights:
            return self._unavailable(total_samples, weight_err, interrupted=interrupted)

        if self.config.device == "mps" and not self._check_mps():
            return self._unavailable(
                total_samples,
                "mps_unavailable_no_unapproved_fallback",
                device_actual=None,
                fallback_occurred=False,
                interrupted=interrupted,
                obs=DeviceObservability(
                    requested_device="mps",
                    actual_device=None,
                    predeployed=True,
                    observability_level="unmeasured",
                ),
            )

        if not nonzero:
            return DiarizationOutput(
                adapter=PYANNOTE_ADAPTER,
                config_name=self.config.config_name,
                config_digest=self.config.config_digest,
                status="silent",
                segments=(),
                total_samples=total_samples,
                device_requested=self.config.device,
                device_actual=None,
                fallback_occurred=False,
                load_seconds=None,
                run_seconds=None,
                release_seconds=None,
                unavailable_reason=None,
                cleanup_verified=True,
                interrupted=interrupted,
                device_observability=DeviceObservability(
                    requested_device=self.config.device,
                    actual_device=None,
                    predeployed=True,
                    observability_level="unmeasured",
                ),
            )

        if self._worker is None:
            return self._unavailable(total_samples, "worker_failed", interrupted=interrupted)

        parent = (
            self._temp_root.resolve()
            if self._temp_root is not None
            else Path(tempfile.gettempdir()).resolve()
        )
        parent.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="hc-pyannote-", dir=str(parent)))
        os.chmod(workdir, 0o700)

        env = build_offline_diarizer_env(workdir, device=self.config.device)
        load_s: float | None = None
        run_s: float | None = None
        release_s: float | None = None
        reply: dict[str, Any] | None = None
        worker_error: str | None = None
        worker_status = "failed"
        cleanup_ok = True

        t0 = time.monotonic()
        try:
            if cancel_check is not None and cancel_check():
                worker_error = "cancelled"
                worker_status = "cancelled"
            else:
                request = {
                    "config_name": self.config.config_name,
                    "config_digest": self.config.config_digest,
                    "device": self.config.device,
                    "num_speakers": self.config.num_speakers,
                    "min_speakers": self.config.min_speakers,
                    "max_speakers": self.config.max_speakers,
                    "output_track": self.config.output_track,
                    "preserve_overlap": self.config.preserve_overlap,
                    "total_samples": total_samples,
                    "sample_rate": SAMPLE_RATE,
                    "interrupted": interrupted,
                    "persist_embeddings": False,
                }
                reply = self._worker(
                    pcm_source=pcm_source,
                    total_samples=total_samples,
                    read_samples=read_samples,
                    request=request,
                    env=env,
                    workdir=workdir,
                    cancel_check=cancel_check,
                )
        except TimeoutError:
            worker_error = "timeout"
            worker_status = "failed"
        except DiarizationError as exc:
            worker_error = exc.code
            worker_status = "cancelled" if exc.code == "cancelled" else "failed"
        except OSError:
            worker_error = "worker_failed"
            worker_status = "failed"
        finally:
            t_rel = time.monotonic()
            hook_ok = True
            if self._release_hook is not None:
                try:
                    hook_ok = bool(self._release_hook(workdir))
                except Exception:
                    hook_ok = False
            try:
                if workdir.exists():
                    shutil.rmtree(workdir)
                dir_gone = not workdir.exists()
            except OSError:
                dir_gone = False
            cleanup_ok = hook_ok and dir_gone
            release_s = max(0.0, time.monotonic() - t_rel)

        if cancel_check is not None and cancel_check():
            return self._unavailable(
                total_samples,
                "cancelled",
                status="cancelled",
                release_seconds=release_s,
                cleanup_verified=cleanup_ok,
                interrupted=interrupted,
            )

        if worker_error is not None:
            return self._unavailable(
                total_samples,
                worker_error,
                status=worker_status,
                release_seconds=release_s,
                cleanup_verified=cleanup_ok,
                interrupted=interrupted,
            )

        if type(reply) is not dict:
            return self._unavailable(
                total_samples,
                "output_invalid",
                status="failed",
                release_seconds=release_s,
                cleanup_verified=cleanup_ok,
                interrupted=interrupted,
            )

        load_s = _valid_nonneg_float(reply.get("load_seconds"))
        run_s = _valid_nonneg_float(reply.get("run_seconds"))
        if run_s is None:
            run_s = max(0.0, time.monotonic() - t0)
        worker_rel = _valid_nonneg_float(reply.get("release_seconds"))
        if worker_rel is not None:
            release_s = worker_rel

        if reply.get("release_failed") is True or not cleanup_ok:
            return self._unavailable(
                total_samples,
                "release_failed",
                status="failed",
                load_seconds=load_s,
                run_seconds=run_s,
                release_seconds=release_s,
                cleanup_verified=False,
                interrupted=interrupted,
            )

        err_code = reply.get("error")
        if err_code:
            mapped_err = _map_pyannote_error(err_code)
            err_status = (
                "cancelled"
                if mapped_err == "cancelled"
                else "unavailable"
                if mapped_err in (
                    "weights_missing",
                    "network_required_environment",
                    "mps_unavailable_no_unapproved_fallback",
                    "license_terms_unacknowledged",
                )
                else "failed"
            )
            return self._unavailable(
                total_samples,
                mapped_err,
                status=err_status,
                load_seconds=load_s,
                run_seconds=run_s,
                release_seconds=release_s,
                cleanup_verified=cleanup_ok,
                interrupted=interrupted,
            )

        device_actual = _sanitize_device_label(reply.get("device_actual"))
        reported_fallback = bool(reply.get("fallback_occurred", False))

        # MPS 構成で CPU へ勝手にフォールバックされた場合は必ず拒否する。
        if self.config.device == "mps" and (device_actual != "mps" or reported_fallback):
            return self._unavailable(
                total_samples,
                "mps_unavailable_no_unapproved_fallback",
                status="unavailable",
                device_actual=device_actual,
                fallback_occurred=True if (device_actual == "cpu" or reported_fallback) else False,
                load_seconds=load_s,
                run_seconds=run_s,
                release_seconds=release_s,
                cleanup_verified=cleanup_ok,
                interrupted=interrupted,
            )

        if self.config.device == "cpu" and device_actual is None:
            device_actual = "cpu"

        # exclusive 出力のみを正解扱いすることを禁止し、必ず speaker_diarization を採用する。
        if reply.get("exclusive_only") is True or reply.get("output_track") == "exclusive":
            return self._unavailable(
                total_samples,
                "exclusive_only_not_allowed",
                status="failed",
                device_actual=device_actual,
                load_seconds=load_s,
                run_seconds=run_s,
                release_seconds=release_s,
                cleanup_verified=cleanup_ok,
                interrupted=interrupted,
            )

        if "speaker_diarization" in reply:
            raw_segments = reply["speaker_diarization"]
        elif "segments" in reply:
            raw_segments = reply["segments"]
        elif "exclusive" in reply:
            return self._unavailable(
                total_samples,
                "exclusive_only_not_allowed",
                status="failed",
                device_actual=device_actual,
                load_seconds=load_s,
                run_seconds=run_s,
                release_seconds=release_s,
                cleanup_verified=cleanup_ok,
                interrupted=interrupted,
            )
        else:
            raw_segments = None

        try:
            segments = canonicalize_and_mark_segments(raw_segments, total_samples, allow_empty=False)
        except DiarizationError as exc:
            return self._unavailable(
                total_samples,
                exc.code,
                status="failed",
                device_actual=device_actual,
                load_seconds=load_s,
                run_seconds=run_s,
                release_seconds=release_s,
                cleanup_verified=cleanup_ok,
                interrupted=interrupted,
            )

        obs = DeviceObservability(
            requested_device=self.config.device,
            actual_device=device_actual,
            predeployed=True,
            compiled_locally=None,
            cpu_observed=(device_actual == "cpu") if device_actual is not None else None,
            gpu_observed=(device_actual == "mps") if device_actual is not None else None,
            ane_observed=None,
            cpu_seconds=run_s if device_actual == "cpu" else None,
            gpu_seconds=run_s if device_actual == "mps" else None,
            ane_seconds=None,
            ane_confirmed=False,
            observability_level="reported" if device_actual is not None else "unmeasured",
        )
        return DiarizationOutput(
            adapter=PYANNOTE_ADAPTER,
            config_name=self.config.config_name,
            config_digest=self.config.config_digest,
            status="ok",
            segments=segments,
            total_samples=total_samples,
            device_requested=self.config.device,
            device_actual=device_actual,
            fallback_occurred=False,
            load_seconds=load_s,
            run_seconds=run_s,
            release_seconds=release_s,
            unavailable_reason=None,
            cleanup_verified=cleanup_ok,
            interrupted=interrupted,
            device_observability=obs,
        )


def _map_pyannote_error(code: Any) -> str:
    if not isinstance(code, str):
        return "worker_failed"
    mapping = {
        "weights_missing": "weights_missing",
        "model_missing": "weights_missing",
        "network_required": "network_required_environment",
        "network_required_environment": "network_required_environment",
        "offline_download_blocked": "network_required_environment",
        "mps_unavailable": "mps_unavailable_no_unapproved_fallback",
        "mps_unavailable_no_unapproved_fallback": "mps_unavailable_no_unapproved_fallback",
        "cancelled": "cancelled",
        "timeout": "timeout",
        "release_failed": "release_failed",
        "exclusive_only": "exclusive_only_not_allowed",
        "exclusive_only_not_allowed": "exclusive_only_not_allowed",
        "license_terms_unacknowledged": "license_terms_unacknowledged",
    }
    return mapping.get(code, _clean_reason(code))


# ---- VA10 (#1669): FluidAudio Offline（Swift/Core ML）話者分離アダプター ----

@dataclass(frozen=True)
class FluidAudioConfig:
    """FluidAudio Offline の固定構成。標準設定と短発話設定を明示パラメータで別ハッシュ化する。"""

    config_name: str
    build_sha256: str
    model_sha256: str
    step_ratio: float
    min_duration_s: float
    preserve_overlap: bool = True
    mode: str = "offline"
    sdk_version: str = "fluidaudio-offline-pinned"
    use_mmap_input: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.config_name, str) or not _TOKEN_RE.fullmatch(self.config_name):
            raise ValueError("invalid_fields")
        if not isinstance(self.build_sha256, str) or not _HEX64_RE.fullmatch(self.build_sha256):
            raise ValueError("invalid_fields")
        if not isinstance(self.model_sha256, str) or not _HEX64_RE.fullmatch(self.model_sha256):
            raise ValueError("invalid_fields")
        if not isinstance(self.sdk_version, str) or not _TOKEN_RE.fullmatch(self.sdk_version):
            raise ValueError("invalid_fields")
        if isinstance(self.step_ratio, bool) or type(self.step_ratio) not in (int, float):
            raise ValueError("invalid_fields")
        if not math.isfinite(self.step_ratio) or not (0.0 < float(self.step_ratio) <= 1.0):
            raise ValueError("invalid_fields")
        if isinstance(self.min_duration_s, bool) or type(self.min_duration_s) not in (int, float):
            raise ValueError("invalid_fields")
        if not math.isfinite(self.min_duration_s) or float(self.min_duration_s) < 0.0:
            raise ValueError("invalid_fields")
        if not isinstance(self.preserve_overlap, bool):
            raise ValueError("invalid_fields")
        if not isinstance(self.use_mmap_input, bool):
            raise ValueError("invalid_fields")
        if not isinstance(self.mode, str) or self.mode not in ("offline", "streaming"):
            raise ValueError("invalid_fields")

    @property
    def config_digest(self) -> str:
        """ビルド・モデル・stepRatio・min_duration_s・重複保持を固定した SHA-256 指紋。"""
        return payload_hash({
            "adapter": FLUIDAUDIO_ADAPTER,
            "config_name": self.config_name,
            "sdk_version": self.sdk_version,
            "mode": self.mode,
            "build_sha256": self.build_sha256,
            "model_sha256": self.model_sha256,
            "step_ratio": round(float(self.step_ratio), 6),
            "min_duration_s": round(float(self.min_duration_s), 6),
            "preserve_overlap": self.preserve_overlap,
            "use_mmap_input": self.use_mmap_input,
        })

    def registry_diarizer_block(self) -> dict[str, Any]:
        """``homecare_audio_registry`` の ``diarizer`` フィールド互換の辞書を返す。"""
        return {
            "method": FLUIDAUDIO_ADAPTER,
            "runtime_version": self.sdk_version,
            "thresholds": {
                "mode": self.mode,
                "step_ratio": round(float(self.step_ratio), 6),
                "min_duration_s": round(float(self.min_duration_s), 6),
                "preserve_overlap": self.preserve_overlap,
            },
        }


def fluidaudio_standard_config(
    *,
    build_sha256: str,
    model_sha256: str,
    sdk_version: str = "fluidaudio-offline-pinned",
    use_mmap_input: bool = False,
) -> FluidAudioConfig:
    """FluidAudio Offline 標準設定（stepRatio=0.2, min_duration_s=1.0, preserve_overlap=True）。"""
    return FluidAudioConfig(
        config_name=FLUIDAUDIO_CONFIG_STANDARD,
        build_sha256=build_sha256,
        model_sha256=model_sha256,
        step_ratio=0.2,
        min_duration_s=1.0,
        preserve_overlap=True,
        mode="offline",
        sdk_version=sdk_version,
        use_mmap_input=use_mmap_input,
    )


def fluidaudio_short_turn_config(
    *,
    build_sha256: str,
    model_sha256: str,
    sdk_version: str = "fluidaudio-offline-pinned",
    use_mmap_input: bool = False,
) -> FluidAudioConfig:
    """FluidAudio Offline 短発話設定（stepRatio=0.1, min_duration_s=0.0, preserve_overlap=True）。"""
    return FluidAudioConfig(
        config_name=FLUIDAUDIO_CONFIG_SHORT_TURN,
        build_sha256=build_sha256,
        model_sha256=model_sha256,
        step_ratio=0.1,
        min_duration_s=0.0,
        preserve_overlap=True,
        mode="offline",
        sdk_version=sdk_version,
        use_mmap_input=use_mmap_input,
    )


class FluidAudioOfflineAdapter:
    """FluidAudio Offline（Swift/Core ML）話者分離アダプター（#1669）。

    pyannote 実装に一切依存せず単独動作し、同一の ``DiarizationOutput`` スキーマを返す。
    旧 SDK の暗黙既定や重複出力の既定変更を検出して拒否し、ANE 使用を推定で断定しない。
    追加の平文音声ファイルは恒常作成せず、mmap 入力が必要な場合は 0700 隔離内で作成・検証掃除する。
    """

    def __init__(
        self,
        config: FluidAudioConfig,
        *,
        binary_path: Path | str | None = None,
        model_path: Path | str | None = None,
        verify_hashes: bool = True,
        worker: Callable[..., dict[str, Any]] | None = None,
        temp_root: Path | str | None = None,
        cleanup_hook: Callable[[Path], bool] | None = None,
    ) -> None:
        if not isinstance(config, FluidAudioConfig):
            raise ValueError("invalid_fields")
        self.config = config
        self.binary_path = Path(binary_path) if binary_path is not None else None
        self.model_path = Path(model_path) if model_path is not None else None
        self.verify_hashes = bool(verify_hashes)
        self._worker = worker
        self._temp_root = Path(temp_root) if temp_root is not None else None
        self._cleanup_hook = cleanup_hook

    def _unavailable(
        self,
        total_samples: int,
        reason: str,
        *,
        status: str = "unavailable",
        device_actual: str | None = None,
        load_seconds: float | None = None,
        run_seconds: float | None = None,
        release_seconds: float | None = None,
        cleanup_verified: bool = True,
        interrupted: bool = False,
        obs: DeviceObservability | None = None,
    ) -> DiarizationOutput:
        return DiarizationOutput(
            adapter=FLUIDAUDIO_ADAPTER,
            config_name=self.config.config_name,
            config_digest=self.config.config_digest,
            status=status,
            segments=(),
            total_samples=total_samples,
            device_requested="coreml_auto",
            device_actual=device_actual,
            fallback_occurred=False,
            load_seconds=load_seconds,
            run_seconds=run_seconds,
            release_seconds=release_seconds,
            unavailable_reason=_clean_reason(reason),
            cleanup_verified=cleanup_verified,
            interrupted=interrupted,
            device_observability=obs,
        )

    def diarize(
        self,
        pcm_source: Any,
        total_samples: int,
        *,
        read_samples: Callable[[int, int], bytes] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        interrupted: bool = False,
    ) -> DiarizationOutput:
        """1 録音区間全体の PCM に対して FluidAudio Offline 話者分離を実行する。"""
        nonzero = _scan_input_pcm(pcm_source, total_samples, read_samples=read_samples)

        if cancel_check is not None and cancel_check():
            return self._unavailable(
                total_samples, "cancelled", status="cancelled", interrupted=interrupted,
            )

        # ストリーミング方式とは明確に区別し、Offline 以外は拒否する。
        if self.config.mode != "offline":
            return self._unavailable(
                total_samples, "streaming_mode_not_supported", interrupted=interrupted,
            )

        if not self.config.preserve_overlap:
            return self._unavailable(
                total_samples, "overlap_default_changed", interrupted=interrupted,
            )

        # 固定ビルドと事前配置 Core ML モデルのローカル検証。
        if self.binary_path is None or self.model_path is None:
            return self._unavailable(total_samples, "model_missing", interrupted=interrupted)

        ok_bin, bin_err = _verify_local_file(
            self.binary_path,
            expected_sha256=self.config.build_sha256 if self.verify_hashes else None,
            require_executable=True,
        )
        if not ok_bin:
            return self._unavailable(
                total_samples,
                "model_missing" if bin_err == "weights_missing" else bin_err,
                interrupted=interrupted,
            )

        ok_model, model_err = _verify_local_file(
            self.model_path,
            expected_sha256=self.config.model_sha256 if self.verify_hashes else None,
        )
        if not ok_model:
            return self._unavailable(
                total_samples,
                "model_missing" if model_err == "weights_missing" else model_err,
                interrupted=interrupted,
            )

        if not nonzero:
            return DiarizationOutput(
                adapter=FLUIDAUDIO_ADAPTER,
                config_name=self.config.config_name,
                config_digest=self.config.config_digest,
                status="silent",
                segments=(),
                total_samples=total_samples,
                device_requested="coreml_auto",
                device_actual=None,
                fallback_occurred=False,
                load_seconds=None,
                run_seconds=None,
                release_seconds=None,
                unavailable_reason=None,
                cleanup_verified=True,
                interrupted=interrupted,
                device_observability=DeviceObservability(
                    requested_device="coreml_auto",
                    actual_device=None,
                    predeployed=True,
                    compiled_locally=None,
                    observability_level="unmeasured",
                ),
            )

        if self._worker is None:
            return self._unavailable(total_samples, "worker_failed", interrupted=interrupted)

        parent = (
            self._temp_root.resolve()
            if self._temp_root is not None
            else Path(tempfile.gettempdir()).resolve()
        )
        parent.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="hc-fluidaudio-", dir=str(parent)))
        os.chmod(workdir, 0o700)

        env = build_offline_diarizer_env(workdir, device="coreml_auto")
        mmap_file: Path | None = None
        reply: dict[str, Any] | None = None
        worker_error: str | None = None
        worker_status = "unavailable"
        cleanup_ok = True
        release_s: float | None = None
        t0 = time.monotonic()

        try:
            if cancel_check is not None and cancel_check():
                worker_error = "cancelled"
                worker_status = "cancelled"
            else:
                if self.config.use_mmap_input:
                    # 入力制約で一時ファイル/mmap が必要な場合も 0700 隔離ディレクトリ内のみに作成する。
                    mmap_file = workdir / "input.pcm.tmp"
                    try:
                        fd = os.open(mmap_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                        with os.fdopen(fd, "wb") as handle:
                            for chunk in iso.iter_pcm_chunks(
                                pcm_source, total_samples=total_samples, read_samples=read_samples,
                            ):
                                handle.write(chunk)
                    except OSError:
                        worker_error = "mmap_setup_failed"
                        worker_status = "unavailable"

                if worker_error is None:
                    request = {
                        "config_name": self.config.config_name,
                        "config_digest": self.config.config_digest,
                        "sdk_version": self.config.sdk_version,
                        "mode": self.config.mode,
                        "step_ratio": self.config.step_ratio,
                        "min_duration_s": self.config.min_duration_s,
                        "preserve_overlap": self.config.preserve_overlap,
                        "explicit_parameters": True,
                        "total_samples": total_samples,
                        "sample_rate": SAMPLE_RATE,
                        "interrupted": interrupted,
                        "use_mmap_input": self.config.use_mmap_input,
                        "persist_embeddings": False,
                    }
                    reply = self._worker(
                        pcm_source=pcm_source if mmap_file is None else None,
                        mmap_path=mmap_file,
                        total_samples=total_samples,
                        read_samples=read_samples if mmap_file is None else None,
                        request=request,
                        env=env,
                        workdir=workdir,
                        cancel_check=cancel_check,
                    )
        except TimeoutError:
            worker_error = "timeout"
            worker_status = "failed"
        except DiarizationError as exc:
            worker_error = exc.code
            worker_status = "cancelled" if exc.code == "cancelled" else "unavailable"
        except OSError:
            worker_error = "worker_failed"
            worker_status = "unavailable"
        finally:
            t_rel = time.monotonic()
            hook_ok = True
            if self._cleanup_hook is not None:
                try:
                    hook_ok = bool(self._cleanup_hook(workdir))
                except Exception:
                    hook_ok = False
            mmap_gone = True
            if mmap_file is not None:
                with suppress(OSError):
                    if mmap_file.exists():
                        mmap_file.unlink()
                mmap_gone = not mmap_file.exists()
            dir_gone = True
            try:
                if workdir.exists():
                    shutil.rmtree(workdir)
                dir_gone = not workdir.exists()
            except OSError:
                dir_gone = False
            cleanup_ok = hook_ok and mmap_gone and dir_gone
            release_s = max(0.0, time.monotonic() - t_rel)

        if not cleanup_ok:
            return self._unavailable(
                total_samples,
                "mmap_cleanup_failed" if self.config.use_mmap_input else "release_failed",
                status="unavailable",
                release_seconds=release_s,
                cleanup_verified=False,
                interrupted=interrupted,
            )

        if cancel_check is not None and cancel_check():
            return self._unavailable(
                total_samples,
                "cancelled",
                status="cancelled",
                release_seconds=release_s,
                cleanup_verified=True,
                interrupted=interrupted,
            )

        if worker_error is not None:
            return self._unavailable(
                total_samples,
                worker_error,
                status=worker_status,
                release_seconds=release_s,
                cleanup_verified=True,
                interrupted=interrupted,
            )

        if type(reply) is not dict:
            return self._unavailable(
                total_samples,
                "output_invalid",
                status="failed",
                release_seconds=release_s,
                cleanup_verified=True,
                interrupted=interrupted,
            )

        load_s = _valid_nonneg_float(reply.get("load_seconds"))
        run_s = _valid_nonneg_float(reply.get("run_seconds"))
        if run_s is None:
            run_s = max(0.0, time.monotonic() - t0)
        worker_rel = _valid_nonneg_float(reply.get("release_seconds"))
        if worker_rel is not None:
            release_s = worker_rel

        err_code = reply.get("error")
        if err_code:
            mapped_err = _map_fluidaudio_error(err_code)
            err_status = "cancelled" if mapped_err == "cancelled" else "unavailable"
            return self._unavailable(
                total_samples,
                mapped_err,
                status=err_status,
                load_seconds=load_s,
                run_seconds=run_s,
                release_seconds=release_s,
                cleanup_verified=True,
                interrupted=interrupted,
            )

        # 旧 SDK の暗黙既定や重複出力の既定変更による成績混入を厳密に拒否する。
        param_err = _validate_fluidaudio_applied_params(self.config, reply)
        if param_err is not None:
            return self._unavailable(
                total_samples,
                param_err,
                status="unavailable",
                load_seconds=load_s,
                run_seconds=run_s,
                release_seconds=release_s,
                cleanup_verified=True,
                interrupted=interrupted,
            )

        obs, device_actual = _build_fluidaudio_observability(reply)

        raw_segments = reply.get("segments")
        try:
            segments = canonicalize_and_mark_segments(raw_segments, total_samples, allow_empty=False)
        except DiarizationError as exc:
            return self._unavailable(
                total_samples,
                exc.code,
                status="failed",
                device_actual=device_actual,
                load_seconds=load_s,
                run_seconds=run_s,
                release_seconds=release_s,
                cleanup_verified=True,
                interrupted=interrupted,
                obs=obs,
            )

        return DiarizationOutput(
            adapter=FLUIDAUDIO_ADAPTER,
            config_name=self.config.config_name,
            config_digest=self.config.config_digest,
            status="ok",
            segments=segments,
            total_samples=total_samples,
            device_requested="coreml_auto",
            device_actual=device_actual,
            fallback_occurred=False,
            load_seconds=load_s,
            run_seconds=run_s,
            release_seconds=release_s,
            unavailable_reason=None,
            cleanup_verified=True,
            interrupted=interrupted,
            device_observability=obs,
        )


def _map_fluidaudio_error(code: Any) -> str:
    if not isinstance(code, str):
        return "worker_failed"
    mapping = {
        "initial_cache_unavailable": "initial_cache_unavailable",
        "cache_unwritable": "initial_cache_unavailable",
        "coreml_cache_unavailable": "initial_cache_unavailable",
        "model_missing": "model_missing",
        "weights_missing": "model_missing",
        "overlap_default_changed": "overlap_default_changed",
        "implicit_sdk_default_rejected": "implicit_sdk_default_rejected",
        "cancelled": "cancelled",
        "timeout": "timeout",
        "streaming_mode_not_supported": "streaming_mode_not_supported",
    }
    return mapping.get(code, _clean_reason(code))


def _validate_fluidaudio_applied_params(config: FluidAudioConfig, reply: dict[str, Any]) -> str | None:
    if reply.get("used_sdk_implicit_defaults") is True:
        return "implicit_sdk_default_rejected"
    applied = reply.get("applied_config")
    if type(applied) is not dict:
        return "implicit_sdk_default_rejected"
    if applied.get("mode") != "offline":
        return "streaming_mode_not_supported"
    applied_overlap = applied.get("preserve_overlap")
    if applied_overlap is not True:
        return "overlap_default_changed"
    applied_step = applied.get("step_ratio")
    applied_min_dur = applied.get("min_duration_s")
    if (
        isinstance(applied_step, bool)
        or type(applied_step) not in (int, float)
        or not math.isfinite(applied_step)
        or abs(float(applied_step) - float(config.step_ratio)) > 1e-6
    ):
        return "implicit_sdk_default_rejected"
    if (
        isinstance(applied_min_dur, bool)
        or type(applied_min_dur) not in (int, float)
        or not math.isfinite(applied_min_dur)
        or abs(float(applied_min_dur) - float(config.min_duration_s)) > 1e-6
    ):
        return "implicit_sdk_default_rejected"
    return None


def _build_fluidaudio_observability(reply: dict[str, Any]) -> tuple[DeviceObservability, str | None]:
    """CPU/GPU/ANE の観測可否を厳密に記録する。ANE 使用は推定で断定せず、未計測は ``None``。"""
    raw_obs = reply.get("device_observability")
    obs_dict = raw_obs if isinstance(raw_obs, dict) else {}

    compiled = obs_dict.get("compiled_locally")
    compiled_locally = compiled if isinstance(compiled, bool) else None

    cpu_obs = obs_dict.get("cpu_observed") if isinstance(obs_dict.get("cpu_observed"), bool) else None
    gpu_obs = obs_dict.get("gpu_observed") if isinstance(obs_dict.get("gpu_observed"), bool) else None
    ane_obs = obs_dict.get("ane_observed") if isinstance(obs_dict.get("ane_observed"), bool) else None

    # 未計測の機器別実績は None を維持し、0 として表示しない。
    cpu_sec = _valid_nonneg_float(obs_dict.get("cpu_seconds")) if cpu_obs is True else None
    gpu_sec = _valid_nonneg_float(obs_dict.get("gpu_seconds")) if gpu_obs is True else None
    ane_sec = _valid_nonneg_float(obs_dict.get("ane_seconds")) if ane_obs is True else None

    # ANE 使用は直接のハードウェア観測（ane_observed=True かつ推定でない）がある場合のみ確定。
    ane_inferred = bool(obs_dict.get("ane_inferred", False))
    ane_confirmed = (ane_obs is True) and not ane_inferred
    if not ane_confirmed:
        ane_sec = None

    reported_device = _sanitize_device_label(reply.get("device_actual"))
    if reported_device == "ane" and not ane_confirmed:
        # 推定だけで ANE と報告された場合は断定せず unknown に落とす。
        actual_device: str | None = "unknown"
    else:
        actual_device = reported_device

    if ane_confirmed or (cpu_obs is True and cpu_sec is not None) or (gpu_obs is True and gpu_sec is not None):
        level = "hardware_verified"
    elif actual_device is not None and actual_device != "unknown":
        level = "reported"
    else:
        level = "unmeasured"

    return (
        DeviceObservability(
            requested_device="coreml_auto",
            actual_device=actual_device,
            predeployed=True,
            compiled_locally=compiled_locally,
            cpu_observed=cpu_obs,
            gpu_observed=gpu_obs,
            ane_observed=ane_obs if not ane_inferred else False,
            cpu_seconds=cpu_sec,
            gpu_seconds=gpu_sec,
            ane_seconds=ane_sec,
            ane_confirmed=ane_confirmed,
            observability_level=level,
        ),
        actual_device,
    )
