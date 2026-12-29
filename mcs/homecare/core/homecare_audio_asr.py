"""訪問録音 v2 の Qwen3-ASR 1.7B・5分分割 ForcedAligner・MLX 8bit/軽量候補アダプターを提供する。

停止済み PCM（16kHz mono s16le）のみを受け、homecare_audio_isolation 経由で隔離実行する。
発話間での上限付き分割と無音スキップを行いつつ元の絶対サンプル位置を保持し、
チャンク境界の重複だけを位置交差で解消して反復や訂正を文面一致で消さない。
時刻補正は ASR の解放確認後に前後余白込み 300 秒以下で窓分割し、音声切断をまたぐ連結と
未対応語への均等割付を禁止する。評価と本番の時刻補正は、この窓分割（run_forced_alignment）を通る。
1.7B FP16 / 1.7B 8bit / 0.6B は同一アダプターで量子化・
辞書・重み版を完全分離して比較し、承認・既存ジョブ・旧認識結果を引き継がない。
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
import hashlib
import math
import os
from pathlib import Path
import platform as _platform
import re
import stat
import time
from typing import Any
import unicodedata

import homecare_audio_approval as audio_approval
import homecare_audio_isolation as isolation
import homecare_audio_registry as audio_registry
import homecare_transcription_engine as legacy_engine
from mcs_util import payload_hash

ADAPTER_VERSION = "2.0.0"

SAMPLE_RATE = isolation.SAMPLE_RATE
SAMPLE_BYTES = isolation.SAMPLE_BYTES
PCM_FORMAT = isolation.PCM_FORMAT
MAX_DURATION_SECONDS = isolation.MAX_DURATION_SECONDS
MAX_SAMPLES = isolation.MAX_SAMPLES

FIXED_LANGUAGE = isolation.LANGUAGE
STOPPED_AUDIO_STATES = frozenset({"sealed", "interrupted"})

# VA07: 発話分割と無音スキップの既定上限（全座標は元の絶対サンプル位置）。
DEFAULT_ASR_MAX_CHUNK_SECONDS = 30
DEFAULT_ASR_MAX_CHUNK_SAMPLES = DEFAULT_ASR_MAX_CHUNK_SECONDS * SAMPLE_RATE
MAX_ALLOWED_ASR_CHUNK_SAMPLES = 300 * SAMPLE_RATE
DEFAULT_ASR_OVERLAP_SAMPLES = SAMPLE_RATE // 2  # 0.5 秒
DEFAULT_MIN_SILENCE_SAMPLES = int(0.4 * SAMPLE_RATE)  # 0.4 秒
DEFAULT_FRAME_SAMPLES = int(0.02 * SAMPLE_RATE)  # 20 ms = 320 samples
DEFAULT_SILENCE_PEAK_THRESHOLD = 64

# VA08: Qwen3-ForcedAligner-0.6B の公式上限（前後余白込みで厳格に 300 秒以下）。
ALIGN_WINDOW_MAX_SAMPLES = isolation.ALIGN_WINDOW_MAX_SAMPLES
ALIGN_WINDOW_MAX_SECONDS = ALIGN_WINDOW_MAX_SAMPLES // SAMPLE_RATE
DEFAULT_ALIGN_PAD_SAMPLES = isolation.ALIGN_PAD_SAMPLES  # 0.25 秒

ACTUAL_DEVICE_VALUES = frozenset({"mlx_gpu", "metal", "cpu", "ane", "unverified"})
RESIDENCY_STATES = frozenset({"cold_before_resident", "warm_after_resident", "unmeasured"})

BASELINE_CANDIDATE_ID = "qwen3_asr_1_7b_mlx_fp16"
EIGHTBIT_CANDIDATE_ID = "qwen3_asr_1_7b_mlx_8bit"
LIGHTWEIGHT_CANDIDATE_ID = "qwen3_asr_0_6b_mlx"
UNSUPPORTED_PARAKEET_ID = "parakeet_ja"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
_ABS_PATH_RE = re.compile(r"(?:/(?:Users|private|var|tmp|opt|Library|Volumes|home|etc|runner|mnt|srv)[^\s\"',}\]]*)")

# 固定推論設定（揺れを抑え、外部通信・汎用 LLM・辞書自動置換を禁止する）。
FIXED_ASR_INFERENCE_CONFIG: dict[str, Any] = {
    "language": FIXED_LANGUAGE,
    "temperature": 0.0,
    "beam_size": 1,
    "condition_on_previous_text": False,
    "timestamps": True,
    "network_allowed": False,
    "llm_fallback_allowed": False,
    "dictionary_auto_replace": False,
}

# VA07 完了条件: 基準構成の実行条件・利用条件・事前配置要件・失敗理由分類。
BASELINE_RUNTIME_METADATA: dict[str, Any] = {
    "candidate_id": BASELINE_CANDIDATE_ID,
    "model_name": "Qwen3-ASR-1.7B",
    "runtime": "mlx",
    "quantization": "fp16",
    "language": FIXED_LANGUAGE,
    "pcm_format": PCM_FORMAT,
    "stopped_pcm_only": True,
    "execution_conditions": {
        "min_macos_major": 14,
        "required_arch": ("arm64",),
        "isolation_protocol": "deny-default-v2",
        "single_heavy_child": True,
        "network_allowed": False,
        "llm_fallback_allowed": False,
        "dictionary_auto_replace": False,
        "published_memory_is_asr_only": True,
        "m4_16gb_production_guaranteed": False,
        "residency_separate_reporting_required": True,
    },
    "license_terms": {
        "license_name": "Apache-2.0",
        "local_only": True,
        "auto_download_forbidden": True,
        "auto_adopt_forbidden": True,
        "default_enabled": False,
        "legacy_asr_preserved": True,
    },
    "required_pre_staged_artifacts": (
        {"role": "asr_engine", "description": "隔離実行用のローカル MLX ASR 実行物（SHA-256 固定）"},
        {"role": "asr_weights", "description": "Qwen3-ASR-1.7B MLX FP16 ローカル重み一式（SHA-256 固定）"},
        {"role": "tokenizer", "description": "Qwen3-ASR 固定トークナイザ定義（SHA-256 固定）"},
        {"role": "mlx_runtime", "description": "オフライン配置済みの MLX ランタイム依存一式"},
    ),
    "unverified_notice": (
        "公開メモリ値は ASR 単体の値であり、M4 16GB での本番保証には使わない。"
        "実機検証前は未検証扱いとし、本番起動には事前配置と所有者手動承認を要する。"
    ),
}

ASR_FAILURE_REASONS: dict[str, dict[str, str]] = {
    "streaming_pcm_rejected": {
        "category": "input",
        "message": "録音中または未停止の音声は認識できません。停止済み PCM のみ受け付けます",
    },
    "nonzero_pcm_empty_response": {
        "category": "asr_output",
        "message": "非ゼロ音声に対して空の認識結果が返されたため失敗として拒否しました",
    },
    "unapproved_or_unstaged": {
        "category": "gate",
        "message": "事前配置または本番承認が確認できないため認識を起動しませんでした",
    },
    "unsupported_runtime_deferred": {
        "category": "candidate",
        "message": "別ランタイムを要する未対応候補のため本アダプターでは実行できません",
    },
    "unknown_candidate": {
        "category": "candidate",
        "message": "指定された認識候補は登録されていません",
    },
    "quantization_mismatch_same_filename": {
        "category": "integrity",
        "message": "ファイル名が同一でも量子化条件または実体ハッシュが一致しません",
    },
    "unsupported_layer": {
        "category": "runtime",
        "message": "候補モデルに未対応レイヤーが含まれるため実行できませんでした",
    },
    "device_mismatch": {
        "category": "comparison",
        "message": "実行デバイス実績が異なるため同一条件として比較できません",
    },
    "device_unverified": {
        "category": "comparison",
        "message": "計算デバイスの実績が未確認のため同一条件比較を確定できません",
    },
    "insufficient_memory": {
        "category": "resource",
        "message": "メモリ余裕が不足しているため候補の実行または比較を中止しました",
    },
    "condition_mismatch": {
        "category": "comparison",
        "message": "入力音声・分割・時刻補正・話者構成または端末条件が異なるため比較できません",
    },
    "asr_release_unverified": {
        "category": "isolation",
        "message": "ASR 工程のロード解放を確認できないため時刻補正を起動しませんでした",
    },
    "align_window_exceeded": {
        "category": "align",
        "message": "時刻補正の入力窓が前後余白込みで 300 秒を超えています",
    },
    "align_gap_bridge_forbidden": {
        "category": "align",
        "message": "音声切断または中断境界をまたぐ時刻補正窓の連結は禁止されています",
    },
    "align_dictionary_missing": {
        "category": "align",
        "message": "日本語分かち書き辞書が未配置または不一致のため単語時刻を未確定にしました",
    },
    "stale_asr_cache": {
        "category": "cache",
        "message": "ASR 構成が変わったため古い認識結果は再利用できません",
    },
    "approval_not_inherited": {
        "category": "approval",
        "message": "別の認識候補の承認は引き継げません。対象候補での実測と手動承認が必要です",
    },
    "job_asr_digest_mismatch": {
        "category": "job",
        "message": "既存ジョブの ASR 構成指紋と一致しないため引き継げません",
    },
    "network_forbidden": {
        "category": "security",
        "message": "認識処理での直接ネットワーク接続は禁止されています",
    },
    "llm_fallback_forbidden": {
        "category": "security",
        "message": "認識処理での汎用 LLM へのフォールバックは禁止されています",
    },
    "dictionary_auto_replace_forbidden": {
        "category": "safety",
        "message": "薬名や数値の辞書による自動置換は禁止されています",
    },
}

# VA08: 日本語時刻補正アダプターの固定仕様。
ALIGNER_FIXED_SPEC: dict[str, Any] = {
    "aligner_id": "qwen3_forced_aligner_0_6b_mlx",
    "model_name": "Qwen3-ForcedAligner-0.6B",
    "runtime": "mlx",
    "language": FIXED_LANGUAGE,
    "max_window_seconds": ALIGN_WINDOW_MAX_SECONDS,
    "max_window_samples": ALIGN_WINDOW_MAX_SAMPLES,
    "padding_included_in_limit": True,
    "requires_asr_release_before_start": True,
    "forbid_gap_bridging": True,
    "forbid_uniform_interpolation": True,
    "dictionary_hash_algorithm": "sha256",
    "requires_legacy_recomputation": False,
}

# VA08: 単語時刻補正・話者分離を諦めて「分離なしの発言時刻」へ戻せる承認条件。
FALLBACK_TO_SEGMENT_TIMING_CONDITIONS: dict[str, Any] = {
    "version": "v1",
    "target_mode": "segment_timing_without_diarization",
    "thresholds": {
        "max_unaligned_rate": 0.20,
        "max_median_timing_error_ms": 250.0,
        "max_p95_timing_error_ms": 500.0,
    },
    "trigger_conditions": (
        "unaligned_rate_exceeded",
        "median_timing_error_ms_exceeded",
        "p95_timing_error_ms_exceeded",
        "dictionary_unverified_or_missing",
        "align_stage_failed_or_timeout",
        "diarizer_unavailable_or_unapproved",
        "diarization_consent_withdrawn_or_absent",
        "operator_manual_fallback",
    ),
    "invariants": {
        "preserves_segment_n": True,
        "preserves_segment_text": True,
        "preserves_citation_offsets": True,
        "forbids_uniform_interpolation": True,
        "requires_legacy_recomputation": False,
        "requires_human_approval_for_production_switch": True,
        "inherits_diarized_approval": False,
    },
}


class AudioAsrError(RuntimeError):
    """内容・パス・個人情報を一切含まない固定コードの ASR/時刻補正エラー。"""

    def __init__(self, code: str, *, detail: str = ""):
        if code not in ASR_FAILURE_REASONS:
            code = "unapproved_or_unstaged"
        msg = ASR_FAILURE_REASONS[code]["message"]
        super().__init__(f"{code}: {msg}")
        self.code = code
        self.category = ASR_FAILURE_REASONS[code]["category"]
        self.detail = detail if detail and not _ABS_PATH_RE.search(detail) else ""


class AudioAlignError(AudioAsrError):
    """時刻補正工程（VA08）固有の固定コードエラー。"""


class AudioCandidateError(AudioAsrError):
    """候補解決・同一条件比較（VA26）固有の固定コードエラー。"""


@dataclass(frozen=True)
class AsrCandidateSpec:
    """同一 ASR アダプターで扱う認識候補の自己記述仕様。"""

    candidate_id: str
    display_name: str
    role: str  # baseline | alternative | lightweight_control | unsupported
    supported: bool
    runtime: str
    model_family: str
    parameter_scale: str
    quantization: str
    weight_revision: str
    dictionary_version: str
    runtime_version: str = ADAPTER_VERSION
    language: str = FIXED_LANGUAGE
    weight_filename: str = "model.safetensors"
    weight_sha256: str = ""
    dictionary_sha256: str = ""
    min_macos_major: int = 14
    required_arch: tuple[str, ...] = ("arm64",)
    estimated_memory_bytes: int = 0
    published_memory_is_asr_only: bool = True
    unsupported_reason: str = ""
    license_name: str = "Apache-2.0"
    is_baseline: bool = False
    blocks_baseline_acceptance: bool = False
    notes: str = ""

    def config_digest(
        self,
        *,
        weight_sha256: str | None = None,
        dictionary_sha256: str | None = None,
    ) -> str:
        """量子化・辞書・重み版を完全分離した一意な構成指紋を返す。"""
        w_hash = self.weight_sha256 if weight_sha256 is None else weight_sha256
        d_hash = self.dictionary_sha256 if dictionary_sha256 is None else dictionary_sha256
        return payload_hash({
            "adapter_version": ADAPTER_VERSION,
            "candidate_id": self.candidate_id,
            "runtime": self.runtime,
            "runtime_version": self.runtime_version,
            "model_family": self.model_family,
            "parameter_scale": self.parameter_scale,
            "quantization": self.quantization,
            "weight_revision": self.weight_revision,
            "weight_sha256": w_hash,
            "dictionary_version": self.dictionary_version,
            "dictionary_sha256": d_hash,
            "language": self.language,
            "inference_config": FIXED_ASR_INFERENCE_CONFIG,
        })

    def public(self, *, status: str = "", reasons: Sequence[str] = (), matches_running: bool = False) -> dict[str, Any]:
        """画面・診断向けの自己記述表現。パスや秘密情報は含めない。"""
        effective_status = status or ("unsupported" if not self.supported else "unverified")
        effective_reasons = list(reasons)
        if not self.supported and self.unsupported_reason and self.unsupported_reason not in effective_reasons:
            effective_reasons.append(self.unsupported_reason)
        return {
            "candidate_id": self.candidate_id,
            "display_name": self.display_name,
            "role": self.role,
            "supported": self.supported,
            "claimed_supported": self.supported,
            "status": effective_status,
            "reasons": effective_reasons,
            "runtime": self.runtime,
            "model_family": self.model_family,
            "parameter_scale": self.parameter_scale,
            "quantization": self.quantization,
            "weight_revision": self.weight_revision,
            "dictionary_version": self.dictionary_version,
            "language": self.language,
            "weight_filename": self.weight_filename,
            "config_digest": self.config_digest(),
            "is_baseline": self.is_baseline,
            "recommended_for_production": False,
            "auto_apply": False,
            "measured": False,
            "external_benchmark_not_mlx_measured": True,
            "published_memory_is_asr_only": self.published_memory_is_asr_only,
            "m4_16gb_production_guaranteed": False,
            "estimated_memory_bytes": self.estimated_memory_bytes,
            "blocks_baseline_acceptance": self.blocks_baseline_acceptance,
            "matches_running": matches_running,
            "license_terms": {
                "license_name": self.license_name,
                "local_only": True,
                "auto_download_forbidden": True,
            },
            "requirements": {
                "min_macos_major": self.min_macos_major,
                "required_arch": list(self.required_arch),
                "network_required": False,
            },
            "notes": self.notes,
        }


# VA26: 同一 ASR アダプターで扱う候補定義（FP16 基準 / 8bit 代替 / 0.6B 軽量対照 / 未対応候補）。
ASR_CANDIDATE_SPECS: dict[str, AsrCandidateSpec] = {
    BASELINE_CANDIDATE_ID: AsrCandidateSpec(
        candidate_id=BASELINE_CANDIDATE_ID,
        display_name="Qwen3-ASR 1.7B (MLX FP16 基準)",
        role="baseline",
        supported=True,
        runtime="mlx",
        model_family="qwen3_asr",
        parameter_scale="1.7B",
        quantization="fp16",
        weight_revision="qwen3-asr-1.7b-mlx-fp16-r1",
        dictionary_version="ja-align-dict-v1",
        weight_filename="model.safetensors",
        estimated_memory_bytes=4 * 1024 * 1024 * 1024,
        is_baseline=True,
        blocks_baseline_acceptance=True,
        notes="最初の基準構成。公開メモリ値は ASR 単体であり M4 16GB 本番保証には使わない。",
    ),
    EIGHTBIT_CANDIDATE_ID: AsrCandidateSpec(
        candidate_id=EIGHTBIT_CANDIDATE_ID,
        display_name="Qwen3-ASR 1.7B (MLX 8bit 代替候補)",
        role="alternative",
        supported=True,
        runtime="mlx",
        model_family="qwen3_asr",
        parameter_scale="1.7B",
        quantization="int8_mlx",
        weight_revision="qwen3-asr-1.7b-mlx-8bit-r1",
        dictionary_version="ja-align-dict-v1",
        weight_filename="model.safetensors",
        estimated_memory_bytes=2 * 1024 * 1024 * 1024,
        is_baseline=False,
        blocks_baseline_acceptance=False,
        notes="M4 16GB でメモリ余裕が不足する場合の代替候補。別実装の Q6 や外部ベンチ数値を MLX 実測値にしない。",
    ),
    LIGHTWEIGHT_CANDIDATE_ID: AsrCandidateSpec(
        candidate_id=LIGHTWEIGHT_CANDIDATE_ID,
        display_name="Qwen3-ASR 0.6B (MLX 軽量対照候補)",
        role="lightweight_control",
        supported=True,
        runtime="mlx",
        model_family="qwen3_asr",
        parameter_scale="0.6B",
        quantization="fp16",
        weight_revision="qwen3-asr-0.6b-mlx-fp16-r1",
        dictionary_version="ja-align-dict-v1",
        weight_filename="model.safetensors",
        estimated_memory_bytes=1536 * 1024 * 1024,
        is_baseline=False,
        blocks_baseline_acceptance=False,
        notes="同一アダプターで扱える軽量対照候補。実測前に本番推奨・自動適用しない。",
    ),
    UNSUPPORTED_PARAKEET_ID: AsrCandidateSpec(
        candidate_id=UNSUPPORTED_PARAKEET_ID,
        display_name="Parakeet-ja (未対応・別ランタイム)",
        role="unsupported",
        supported=False,
        runtime="nemo_external_unimplemented",
        model_family="parakeet_ja",
        parameter_scale="0.6B",
        quantization="fp16",
        weight_revision="unimplemented",
        dictionary_version="none",
        weight_filename="unimplemented",
        unsupported_reason="unsupported_runtime_deferred",
        is_baseline=False,
        blocks_baseline_acceptance=False,
        notes="別ランタイム実装が必要な日本語特化候補。本アダプターでは未対応であり対応済みと偽らない。",
    ),
}


@dataclass(frozen=True)
class AudioChunkPlan:
    """発話間分割で決まった 1 チャンクの絶対サンプル区間。"""

    chunk_index: int
    start_sample: int
    end_sample: int
    overlap_prev_samples: int = 0

    @property
    def sample_count(self) -> int:
        return self.end_sample - self.start_sample


@dataclass(frozen=True)
class AsrRunResult:
    """認識結果と候補用補助情報を明確に分離した実行結果。"""

    silent: bool
    segments: tuple[dict[str, Any], ...]
    auxiliary: dict[str, Any]

    def segments_list(self) -> list[dict[str, Any]]:
        """呼び出し元が既存セグメント構造として扱えるコピーを返す。"""
        return [dict(seg) for seg in self.segments]


@dataclass(frozen=True)
class TextToken:
    """変換前テキストの正確な文字位置を持つトークン。"""

    index: int
    surface: str
    char_start: int
    char_end: int
    kind: str  # word | number | unit | punct


@dataclass(frozen=True)
class AlignWindowPlan:
    """前後余白込みで 300 秒以下かつ音声切断をまたがない時刻補正窓。"""

    window_index: int
    window_start_sample: int
    window_end_sample: int
    segment_indices: tuple[int, ...]
    pad_before_samples: int
    pad_after_samples: int
    contiguous_group: int

    @property
    def sample_count(self) -> int:
        return self.window_end_sample - self.window_start_sample


@dataclass(frozen=True)
class AlignRunResult:
    """時刻補正結果。既存セグメントの n・text・引用オフセットを不変に保つ。"""

    segments: tuple[dict[str, Any], ...]
    words: tuple[dict[str, Any], ...]
    windows: tuple[AlignWindowPlan, ...]
    report: dict[str, Any]


@dataclass(frozen=True)
class CandidateArtifactCheck:
    """候補の実体ファイル・量子化・レイヤー・メモリの事前確認結果。"""

    ok: bool
    status: str  # ready | uncomparable | unexecuted | unsupported
    reason: str = ""
    candidate_id: str = ""
    config_digest: str = ""


@dataclass(frozen=True)
class ComparisonCondition:
    """同一条件比較を検証するための固定実行条件。"""

    pcm_sha256: str
    chunk_plan_digest: str
    aligner_digest: str
    diarizer_mode: str
    diarizer_digest: str
    device_policy: str
    macos_version: str
    arch: str
    residency_state: str = "unmeasured"


@dataclass(frozen=True)
class ComparisonReport:
    """2 候補の同一条件比較結果。異条件・未実施では順位付けしない。"""

    comparable: bool
    status: str  # comparable | uncomparable | unexecuted
    reason: str
    baseline_candidate_id: str
    candidate_id: str
    baseline_config_digest: str
    candidate_config_digest: str
    ranking: None = None
    recommended_for_production: bool = False
    auto_apply: bool = False
    diffs: dict[str, Any] = field(default_factory=dict)
    performance: dict[str, Any] = field(default_factory=dict)
    blocks_baseline_acceptance: bool = False


def _is_int(value: Any) -> bool:
    return type(value) is int


def _normalize_actual_device(raw: Any) -> tuple[str, bool]:
    """実行子の計算デバイス申告を正規化し、未確認を明示する。"""
    if type(raw) is not str:
        return "unverified", False
    cleaned = raw.strip().lower()
    if cleaned in ("mlx_gpu", "mlx:gpu", "gpu_mlx"):
        return "mlx_gpu", True
    if cleaned in ("metal", "mps"):
        return "metal", True
    if cleaned == "cpu":
        return "cpu", True
    if cleaned == "ane":
        # ANE 使用は自己申告だけでは確認済みにしない（未確認扱い）。
        return "ane", False
    return "unverified", False


def _validate_stopped_pcm(
    pcm_source: Any,
    total_samples: int,
    *,
    audio_state: str = "sealed",
    is_stopped: bool = True,
    language: str = FIXED_LANGUAGE,
) -> None:
    if language != FIXED_LANGUAGE:
        raise ValueError("invalid_fields")
    if not _is_int(total_samples) or not (1 <= total_samples <= MAX_SAMPLES):
        if _is_int(total_samples) and total_samples > MAX_SAMPLES:
            raise ValueError("too_large")
        raise ValueError("invalid_fields")
    if not is_stopped or audio_state not in STOPPED_AUDIO_STATES:
        raise AudioAsrError("streaming_pcm_rejected")
    if isinstance(pcm_source, (bytes, bytearray, memoryview)):
        if len(pcm_source) != total_samples * SAMPLE_BYTES:
            raise ValueError("invalid_fields")


def _sha256_pcm(
    pcm_source: Any,
    total_samples: int,
    *,
    chunk_bytes: int = isolation.DEFAULT_PCM_CHUNK_BYTES,
    read_samples: Callable[[int, int], bytes] | None = None,
) -> tuple[str, bool]:
    """PCM を一括複製せずに SHA-256 と非ゼロ有無を算出する。"""
    h = hashlib.sha256()
    seen_bytes = 0
    nonzero = False
    for chunk in isolation.iter_pcm_chunks(
        pcm_source,
        total_samples=total_samples,
        chunk_bytes=chunk_bytes,
        read_samples=read_samples,
    ):
        seen_bytes += len(chunk)
        h.update(chunk)
        if not nonzero and any(chunk):
            nonzero = True
    if seen_bytes != total_samples * SAMPLE_BYTES:
        raise ValueError("invalid_fields")
    return h.hexdigest(), nonzero


def _frame_peak_amplitude(frame_bytes: bytes | memoryview) -> int:
    """s16le フレームの最大振幅を標準ライブラリのみで高速計算する。"""
    if not frame_bytes or not any(frame_bytes):
        return 0
    samples = memoryview(frame_bytes).cast("h")
    lo = min(samples)
    hi = max(samples)
    return max(abs(lo), abs(hi))


def _slice_pcm_bytes(
    pcm_source: Any,
    start_sample: int,
    end_sample: int,
    *,
    total_samples: int,
    read_samples: Callable[[int, int], bytes] | None = None,
) -> bytes:
    """指定半開区間 [start_sample, end_sample) の PCM バイト列を取得する。"""
    if not (_is_int(start_sample) and _is_int(end_sample) and 0 <= start_sample < end_sample <= total_samples):
        raise ValueError("invalid_fields")
    count = end_sample - start_sample
    if read_samples is not None:
        raw = read_samples(start_sample, count)
        if not isinstance(raw, (bytes, bytearray, memoryview)) or len(raw) != count * SAMPLE_BYTES:
            raise ValueError("invalid_fields")
        return bytes(raw)
    if isinstance(pcm_source, (bytes, bytearray, memoryview)):
        view = memoryview(pcm_source)
        return bytes(view[start_sample * SAMPLE_BYTES:end_sample * SAMPLE_BYTES])
    if isinstance(pcm_source, (Path, str)):
        fd = os.open(Path(pcm_source), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            pos = start_sample * SAMPLE_BYTES
            remaining = count * SAMPLE_BYTES
            parts = bytearray()
            while remaining > 0:
                piece = os.pread(fd, min(65536, remaining), pos)
                if not piece:
                    break
                parts.extend(piece)
                pos += len(piece)
                remaining -= len(piece)
            if len(parts) != count * SAMPLE_BYTES:
                raise ValueError("invalid_fields")
            return bytes(parts)
        finally:
            os.close(fd)
    # 汎用ストリームの場合は必要な範囲のみ切り出す。
    target_start = start_sample * SAMPLE_BYTES
    target_end = end_sample * SAMPLE_BYTES
    out = bytearray()
    cursor = 0
    for chunk in isolation.iter_pcm_chunks(pcm_source, total_samples=total_samples):
        chunk_end = cursor + len(chunk)
        if chunk_end > target_start and cursor < target_end:
            lo = max(0, target_start - cursor)
            hi = min(len(chunk), target_end - cursor)
            out.extend(chunk[lo:hi])
        cursor = chunk_end
        if cursor >= target_end:
            break
    if len(out) != count * SAMPLE_BYTES:
        raise ValueError("invalid_fields")
    return bytes(out)


def _split_long_span(
    span_start: int,
    span_end: int,
    *,
    max_chunk_samples: int,
    overlap_samples: int,
    frame_peaks: list[tuple[int, int, int]] | None = None,
) -> list[tuple[int, int, int]]:
    """連続発話が max_chunk_samples を超える場合に発話の谷または上限境界で分割する。"""
    if span_end - span_start <= max_chunk_samples:
        return [(span_start, span_end, 0)]

    pieces: list[tuple[int, int, int]] = []
    cur = span_start
    prev_overlap = 0
    while cur < span_end:
        hard_end = min(span_end, cur + max_chunk_samples)
        if hard_end == span_end:
            pieces.append((cur, hard_end, prev_overlap))
            break
        # 後半 25% 区間で最も振幅の小さい谷を分割点に選ぶ。
        split_at = hard_end
        if frame_peaks:
            search_lo = cur + (max_chunk_samples * 3) // 4
            best_peak: int | None = None
            for f_start, f_end, peak in frame_peaks:
                if f_end <= search_lo:
                    continue
                if f_start >= hard_end:
                    break
                if best_peak is None or peak <= best_peak:
                    best_peak = peak
                    split_at = min(hard_end, max(cur + 1, f_end))
        if split_at <= cur:
            split_at = hard_end
        pieces.append((cur, split_at, prev_overlap))
        step_back = min(overlap_samples, max(0, (split_at - cur) // 4))
        next_cur = split_at - step_back
        if next_cur <= cur:
            next_cur = split_at
            step_back = 0
        cur = next_cur
        prev_overlap = step_back
    return pieces


def plan_speech_chunks(
    pcm_source: Any,
    total_samples: int,
    *,
    max_chunk_samples: int = DEFAULT_ASR_MAX_CHUNK_SAMPLES,
    overlap_samples: int = DEFAULT_ASR_OVERLAP_SAMPLES,
    min_silence_samples: int = DEFAULT_MIN_SILENCE_SAMPLES,
    frame_samples: int = DEFAULT_FRAME_SAMPLES,
    silence_peak_threshold: int = DEFAULT_SILENCE_PEAK_THRESHOLD,
    read_samples: Callable[[int, int], bytes] | None = None,
    speech_spans: Sequence[tuple[int, int]] | None = None,
) -> tuple[list[AudioChunkPlan], int, bool]:
    """発話の間で上限付き分割し、無音を飛ばしても元の絶対サンプル位置を保持する。

    戻り値は ``(plans, skipped_silence_samples, nonzero)``。
    非ゼロ PCM（雑音のみ等）を無音成功扱いしないため、非ゼロかつ閾値未満の場合は
    非ゼロ範囲をチャンクとして返す。
    """
    if (
        not _is_int(total_samples)
        or not (1 <= total_samples <= MAX_SAMPLES)
        or not _is_int(max_chunk_samples)
        or not (SAMPLE_RATE // 10 <= max_chunk_samples <= MAX_ALLOWED_ASR_CHUNK_SAMPLES)
        or not _is_int(overlap_samples)
        or not (0 <= overlap_samples < max_chunk_samples // 2)
        or not _is_int(min_silence_samples)
        or min_silence_samples < 0
        or not _is_int(frame_samples)
        or frame_samples <= 0
    ):
        raise ValueError("invalid_fields")

    if speech_spans is not None:
        # 5/30/60 分スタブ等の明示発話区間入力（元の絶対サンプル位置をそのまま検証・分割する）。
        normalized: list[tuple[int, int]] = []
        prev = 0
        for s_start, s_end in speech_spans:
            if not (_is_int(s_start) and _is_int(s_end) and prev <= s_start < s_end <= total_samples):
                raise ValueError("invalid_fields")
            if normalized and s_start - normalized[-1][1] < min_silence_samples:
                normalized[-1] = (normalized[-1][0], s_end)
            else:
                normalized.append((s_start, s_end))
            prev = s_end
        if not normalized:
            return [], total_samples, False
        raw_pieces: list[tuple[int, int, int]] = []
        covered = 0
        for s_start, s_end in normalized:
            covered += s_end - s_start
            raw_pieces.extend(
                _split_long_span(
                    s_start,
                    s_end,
                    max_chunk_samples=max_chunk_samples,
                    overlap_samples=overlap_samples,
                )
            )
        plans = [
            AudioChunkPlan(chunk_index=idx, start_sample=st, end_sample=en, overlap_prev_samples=ov)
            for idx, (st, en, ov) in enumerate(raw_pieces)
        ]
        return plans, max(0, total_samples - covered), True

    # PCM を一括複製せずフレーム単位で走査する。
    active_spans: list[tuple[int, int]] = []
    nonzero_spans: list[tuple[int, int]] = []
    frame_peaks: list[tuple[int, int, int]] = []
    any_nonzero = False

    frame_bytes = frame_samples * SAMPLE_BYTES
    cursor_sample = 0
    tail = bytearray()

    def _consume_frame(f_start: int, f_end: int, raw_frame: bytes | memoryview) -> None:
        nonlocal any_nonzero
        if not any(raw_frame):
            return
        any_nonzero = True
        if nonzero_spans and f_start - nonzero_spans[-1][1] < min_silence_samples:
            nonzero_spans[-1] = (nonzero_spans[-1][0], f_end)
        else:
            nonzero_spans.append((f_start, f_end))
        peak = _frame_peak_amplitude(raw_frame)
        if peak >= silence_peak_threshold:
            frame_peaks.append((f_start, f_end, peak))
            if active_spans and f_start - active_spans[-1][1] < min_silence_samples:
                active_spans[-1] = (active_spans[-1][0], f_end)
            else:
                active_spans.append((f_start, f_end))

    for chunk in isolation.iter_pcm_chunks(pcm_source, total_samples=total_samples, read_samples=read_samples):
        if not tail and not any(chunk):
            cursor_sample += len(chunk) // SAMPLE_BYTES
            continue
        if tail:
            tail.extend(chunk)
            buf: memoryview | bytes = memoryview(tail)
        else:
            buf = memoryview(chunk)
        offset = 0
        buf_len = len(buf)
        while offset + frame_bytes <= buf_len:
            piece = buf[offset:offset + frame_bytes]
            f_end = cursor_sample + frame_samples
            _consume_frame(cursor_sample, f_end, piece)
            cursor_sample = f_end
            offset += frame_bytes
        tail = bytearray(buf[offset:])

    if tail:
        rem_samples = len(tail) // SAMPLE_BYTES
        _consume_frame(cursor_sample, cursor_sample + rem_samples, tail)
        cursor_sample += rem_samples

    if cursor_sample != total_samples:
        raise ValueError("invalid_fields")
    if not any_nonzero:
        return [], total_samples, False

    # 非ゼロ PCM（低振幅の雑音のみ等）は必ず ASR 工程へ渡し、無音成功扱いにしない。
    chosen_spans = active_spans if active_spans else nonzero_spans
    raw_pieces = []
    covered = 0
    for s_start, s_end in chosen_spans:
        covered += s_end - s_start
        span_peaks = [fp for fp in frame_peaks if fp[1] > s_start and fp[0] < s_end]
        raw_pieces.extend(
            _split_long_span(
                s_start,
                s_end,
                max_chunk_samples=max_chunk_samples,
                overlap_samples=overlap_samples,
                frame_peaks=span_peaks,
            )
        )

    plans = [
        AudioChunkPlan(chunk_index=idx, start_sample=st, end_sample=en, overlap_prev_samples=ov)
        for idx, (st, en, ov) in enumerate(raw_pieces)
    ]
    return plans, max(0, total_samples - covered), True


def chunk_plan_digest(plans: Sequence[AudioChunkPlan], total_samples: int) -> str:
    """チャンク分割計画の固定指紋（VA26 の同一条件検証用）。"""
    return payload_hash({
        "total_samples": total_samples,
        "chunks": [
            {
                "chunk_index": p.chunk_index,
                "start_sample": p.start_sample,
                "end_sample": p.end_sample,
                "overlap_prev_samples": p.overlap_prev_samples,
            }
            for p in plans
        ],
    })


def merge_chunk_segments(
    chunk_outputs: Sequence[tuple[AudioChunkPlan, Sequence[Mapping[str, Any]]]],
    *,
    total_samples: int,
) -> tuple[list[dict[str, Any]], int]:
    """複数チャンクの認識結果を元の絶対サンプル位置へ統合する。

    チャンク境界の重複だけは絶対サンプル位置の交差で解消し、
    同一チャンク内または非重複位置にある同じ言葉の反復・訂正は文面一致で絶対に消さない。
    """
    candidates: list[dict[str, Any]] = []
    plan_by_index: dict[int, AudioChunkPlan] = {}

    for plan, rows in chunk_outputs:
        plan_by_index[plan.chunk_index] = plan
        for raw in rows:
            if type(raw) is not dict:
                raise ValueError("invalid_fields")
            if "start_sample" not in raw or "end_sample" not in raw or "text" not in raw:
                raise ValueError("invalid_fields")
            raw_start = raw["start_sample"]
            raw_end = raw["end_sample"]
            text = raw["text"]
            if not (_is_int(raw_start) and _is_int(raw_end)) or type(text) is not str or not text.strip() or "\x00" in text:
                raise ValueError("invalid_fields")
            # チャンク内相対座標か絶対座標かを判定して絶対サンプル位置へ統一する。
            if raw.get("_absolute") is True:
                abs_start, abs_end = raw_start, raw_end
            else:
                abs_start = plan.start_sample + raw_start
                abs_end = plan.start_sample + raw_end
            if not (plan.start_sample <= abs_start < abs_end <= plan.end_sample <= total_samples):
                raise ValueError("invalid_fields")
            item: dict[str, Any] = {
                "start_sample": abs_start,
                "end_sample": abs_end,
                "text": text,
                "chunk_index": plan.chunk_index,
            }
            if "device" in raw and isinstance(raw["device"], str):
                item["device"] = raw["device"]
            candidates.append(item)

    candidates.sort(key=lambda r: (r["start_sample"], r["end_sample"], r["chunk_index"]))

    merged: list[dict[str, Any]] = []
    dedup_dropped = 0

    for cur in candidates:
        if not merged:
            merged.append(cur)
            continue
        prev = merged[-1]
        # 非交差（prev["end_sample"] <= cur["start_sample"]）は同じ文面でも反復・訂正として必ず保持する。
        if prev["end_sample"] <= cur["start_sample"]:
            merged.append(cur)
            continue
        # 同一チャンク内で区間が逆転・重複しているのは不正出力なので拒否する。
        if prev["chunk_index"] == cur["chunk_index"]:
            raise ValueError("invalid_fields")

        # 異なるチャンク間で絶対サンプル位置が交差した場合のみ境界重複解消を行う。
        prev_plan = plan_by_index[prev["chunk_index"]]
        cur_plan = plan_by_index[cur["chunk_index"]]
        ov_start = max(prev["start_sample"], cur["start_sample"])
        ov_end = min(prev["end_sample"], cur["end_sample"])
        ov_len = max(0, ov_end - ov_start)
        union_start = min(prev["start_sample"], cur["start_sample"])
        union_end = max(prev["end_sample"], cur["end_sample"])
        union_len = max(1, union_end - union_start)

        # 実質的な境界重複（完全包含または区間 IoU >= 0.5）はチャンク内側余裕が大きい方を残す。
        if cur["end_sample"] <= prev["end_sample"] or ov_len * 2 >= union_len:
            prev_margin = min(prev["start_sample"] - prev_plan.start_sample, prev_plan.end_sample - prev["end_sample"])
            cur_margin = min(cur["start_sample"] - cur_plan.start_sample, cur_plan.end_sample - cur["end_sample"])
            if cur_margin > prev_margin and (len(merged) < 2 or merged[-2]["end_sample"] <= cur["start_sample"]):
                merged[-1] = cur
            dedup_dropped += 1
            continue

        # 部分交差で後半に独立発話が続く場合は境界サンプルだけ揃えて両発話を残す。
        trimmed = dict(cur)
        trimmed["start_sample"] = prev["end_sample"]
        if trimmed["start_sample"] < trimmed["end_sample"]:
            merged.append(trimmed)
        else:
            dedup_dropped += 1

    final_rows: list[dict[str, Any]] = []
    for idx, row in enumerate(merged):
        out: dict[str, Any] = {
            "n": idx,
            "start_sample": row["start_sample"],
            "end_sample": row["end_sample"],
            "text": row["text"],
            "chunk_index": row["chunk_index"],
        }
        if "device" in row:
            out["device"] = row["device"]
        final_rows.append(out)
    return final_rows, dedup_dropped


def asr_result_cache_key(
    *,
    pcm_sha256: str,
    candidate_id: str,
    config_digest: str,
    chunk_plan_digest_value: str,
    language: str = FIXED_LANGUAGE,
) -> str:
    """ASR 構成・入力 PCM・分割条件を結合したキャッシュ指紋を返す。"""
    if (
        type(pcm_sha256) is not str
        or not _SHA256_RE.fullmatch(pcm_sha256)
        or type(config_digest) is not str
        or not _SHA256_RE.fullmatch(config_digest)
        or type(chunk_plan_digest_value) is not str
        or not _SHA256_RE.fullmatch(chunk_plan_digest_value)
        or type(candidate_id) is not str
        or not _TOKEN_RE.fullmatch(candidate_id)
        or language != FIXED_LANGUAGE
    ):
        raise ValueError("invalid_fields")
    return payload_hash({
        "adapter_version": ADAPTER_VERSION,
        "pcm_sha256": pcm_sha256,
        "candidate_id": candidate_id,
        "config_digest": config_digest,
        "chunk_plan_digest": chunk_plan_digest_value,
        "language": language,
    })


def validate_cached_asr_result(
    cached_entry: Mapping[str, Any] | None,
    *,
    expected_cache_key: str,
    expected_config_digest: str,
    expected_pcm_sha256: str,
) -> tuple[bool, str]:
    """ASR 変更後に古い認識結果を再利用しないためのキャッシュ指紋検証。"""
    if not isinstance(cached_entry, Mapping):
        return False, "stale_asr_cache"
    if cached_entry.get("config_digest") != expected_config_digest:
        return False, "stale_asr_cache"
    if cached_entry.get("pcm_sha256") != expected_pcm_sha256:
        return False, "stale_asr_cache"
    if cached_entry.get("cache_key") != expected_cache_key:
        return False, "stale_asr_cache"
    return True, ""


def resolve_asr_candidate(
    candidate_id: str = BASELINE_CANDIDATE_ID,
    *,
    extra_specs: Mapping[str, AsrCandidateSpec] | None = None,
) -> AsrCandidateSpec:
    """同一 ASR アダプターの候補仕様を解決する。未対応候補は明示理由で拒否する。"""
    if type(candidate_id) is not str or not candidate_id.strip():
        raise ValueError("invalid_fields")
    table: dict[str, AsrCandidateSpec] = dict(ASR_CANDIDATE_SPECS)
    if extra_specs:
        table.update(extra_specs)
    spec = table.get(candidate_id)
    if spec is None:
        raise AudioCandidateError("unknown_candidate")
    if not spec.supported:
        raise AudioCandidateError(spec.unsupported_reason or "unsupported_runtime_deferred")
    return spec


def verify_candidate_artifacts(
    spec: AsrCandidateSpec,
    *,
    staged_metadata: Mapping[str, Any] | None = None,
    available_memory_bytes: int | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> CandidateArtifactCheck:
    """量子化差（同名ファイル含む）・未対応レイヤー・メモリ不足・OS 適合を事前検証する。"""
    if not spec.supported:
        return CandidateArtifactCheck(
            ok=False,
            status="unsupported",
            reason=spec.unsupported_reason or "unsupported_runtime_deferred",
            candidate_id=spec.candidate_id,
            config_digest=spec.config_digest(),
        )
    if arch is not None and arch not in spec.required_arch:
        return CandidateArtifactCheck(
            ok=False,
            status="unexecuted",
            reason="condition_mismatch",
            candidate_id=spec.candidate_id,
            config_digest=spec.config_digest(),
        )
    if macos_version is not None:
        m = re.match(r"^(\d+)", str(macos_version).strip())
        if not m or int(m.group(1)) < spec.min_macos_major:
            return CandidateArtifactCheck(
                ok=False,
                status="unexecuted",
                reason="condition_mismatch",
                candidate_id=spec.candidate_id,
                config_digest=spec.config_digest(),
            )
    if available_memory_bytes is not None:
        if not _is_int(available_memory_bytes) or available_memory_bytes < 0:
            raise ValueError("invalid_fields")
        if spec.estimated_memory_bytes > 0 and available_memory_bytes < spec.estimated_memory_bytes:
            return CandidateArtifactCheck(
                ok=False,
                status="unexecuted",
                reason="insufficient_memory",
                candidate_id=spec.candidate_id,
                config_digest=spec.config_digest(),
            )
    if staged_metadata is not None:
        observed_quant = staged_metadata.get("quantization")
        observed_filename = staged_metadata.get("weight_filename", spec.weight_filename)
        observed_sha = staged_metadata.get("weight_sha256")
        if observed_quant is not None and observed_quant != spec.quantization:
            return CandidateArtifactCheck(
                ok=False,
                status="uncomparable",
                reason="quantization_mismatch_same_filename"
                if observed_filename == spec.weight_filename
                else "condition_mismatch",
                candidate_id=spec.candidate_id,
                config_digest=spec.config_digest(),
            )
        if spec.weight_sha256 and observed_sha is not None and observed_sha != spec.weight_sha256:
            return CandidateArtifactCheck(
                ok=False,
                status="uncomparable",
                reason="quantization_mismatch_same_filename",
                candidate_id=spec.candidate_id,
                config_digest=spec.config_digest(),
            )
        unsupported_layers = staged_metadata.get("unsupported_layers")
        if unsupported_layers:
            return CandidateArtifactCheck(
                ok=False,
                status="unexecuted",
                reason="unsupported_layer",
                candidate_id=spec.candidate_id,
                config_digest=spec.config_digest(),
            )
        if staged_metadata.get("oom") is True or staged_metadata.get("memory_insufficient") is True:
            return CandidateArtifactCheck(
                ok=False,
                status="unexecuted",
                reason="insufficient_memory",
                candidate_id=spec.candidate_id,
                config_digest=spec.config_digest(),
            )
    return CandidateArtifactCheck(
        ok=True,
        status="ready",
        reason="",
        candidate_id=spec.candidate_id,
        config_digest=spec.config_digest(),
    )


def can_inherit_approval(approved_config_digest: str, target_config_digest: str) -> tuple[bool, str]:
    """FP16 等の承認を別量子化・別候補へ引き継がないことを検証する。"""
    if (
        type(approved_config_digest) is not str
        or not _SHA256_RE.fullmatch(approved_config_digest)
        or type(target_config_digest) is not str
        or not _SHA256_RE.fullmatch(target_config_digest)
    ):
        raise ValueError("invalid_fields")
    if approved_config_digest != target_config_digest:
        return False, "approval_not_inherited"
    return True, ""


def can_inherit_job(job_asr_digest: str, current_asr_digest: str) -> tuple[bool, str]:
    """既存ジョブの ASR 指紋と異なる候補へ引き継がないことを検証する。"""
    if (
        type(job_asr_digest) is not str
        or not _SHA256_RE.fullmatch(job_asr_digest)
        or type(current_asr_digest) is not str
        or not _SHA256_RE.fullmatch(current_asr_digest)
    ):
        raise ValueError("invalid_fields")
    if job_asr_digest != current_asr_digest:
        return False, "job_asr_digest_mismatch"
    return True, ""


def check_production_asr_gate(
    root: Path | str,
    candidate_spec: AsrCandidateSpec,
    *,
    config_digest: str | None = None,
    diarizer_mode: str = "none",
    criteria_path: Path | None = None,
    now: float | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> tuple[bool, str]:
    """本番起動前に構成台帳の全工程指紋・配置実体・承認が対象候補と一致するか検証する。"""
    if not candidate_spec.supported:
        return False, candidate_spec.unsupported_reason or "unsupported_runtime_deferred"
    if config_digest is not None and (type(config_digest) is not str or not _SHA256_RE.fullmatch(config_digest)):
        raise ValueError("invalid_fields")

    root_path = Path(root)
    inspection = audio_registry.inspect(
        root_path,
        only_digest=config_digest,
        verify_hashes=True,
        macos_version=macos_version,
        arch=arch,
    )
    if inspection.registry_broken or not inspection.registry_present:
        return False, "unapproved_or_unstaged"

    def _matches_spec(cand: audio_registry.AudioCandidate) -> bool:
        if cand.status != audio_registry.STATUS_AVAILABLE:
            return False
        if cand.diarizer.get("method") != diarizer_mode:
            return False
        asr_block = cand.asr or {}
        if asr_block.get("method") != candidate_spec.candidate_id:
            return False
        if asr_block.get("quantization") != candidate_spec.quantization:
            return False
        if asr_block.get("runtime_version") != candidate_spec.runtime_version:
            return False
        return True

    if config_digest is not None:
        cand = inspection.by_digest(config_digest)
        if cand is None or not _matches_spec(cand):
            return False, "unapproved_or_unstaged"
        target_digests = [cand.config_digest]
    else:
        target_digests = [c.config_digest for c in inspection.candidates if _matches_spec(c)]
        if not target_digests:
            return False, "unapproved_or_unstaged"

    for digest in target_digests:
        entity_ok, _reason = audio_registry.verify_runtime_entity(
            root_path,
            digest,
            macos_version=macos_version,
            arch=arch,
        )
        if not entity_ok:
            continue
        readiness = audio_approval.check_v2_readiness(
            root_path,
            config_digest=digest,
            diarizer_mode=diarizer_mode,
            criteria_path=criteria_path,
            now=now,
        )
        if readiness.ready:
            return True, ""
    return False, "unapproved_or_unstaged"


def run_asr(
    pcm_source: Any,
    total_samples: int,
    *,
    candidate_id: str = BASELINE_CANDIDATE_ID,
    extra_specs: Mapping[str, AsrCandidateSpec] | None = None,
    audio_state: str = "sealed",
    is_stopped: bool = True,
    language: str = FIXED_LANGUAGE,
    max_chunk_samples: int = DEFAULT_ASR_MAX_CHUNK_SAMPLES,
    overlap_samples: int = DEFAULT_ASR_OVERLAP_SAMPLES,
    min_silence_samples: int = DEFAULT_MIN_SILENCE_SAMPLES,
    silence_peak_threshold: int = DEFAULT_SILENCE_PEAK_THRESHOLD,
    read_samples: Callable[[int, int], bytes] | None = None,
    speech_spans: Sequence[tuple[int, int]] | None = None,
    command_for_chunk: Callable[[AudioChunkPlan, AsrCandidateSpec], isolation.StageCommand] | None = None,
    stage_settings: dict[str, Any] | None = None,
    output_limit: int | None = None,
    budget: isolation.StageBudget | None = None,
    stage_runner: Callable[[AudioChunkPlan, bytes, AsrCandidateSpec], Mapping[str, Any] | list[dict[str, Any]]] | None = None,
    deadline: float | None = None,
    current: Callable[[], bool] = lambda: True,
    launch_guard: Callable = nullcontext,
    verify_entity: Callable[[str], None] | None = None,
    on_child: Callable[[int | None], None] | None = None,
    root: Path | str | None = None,
    require_approved: bool = False,
    diarizer_mode: str = "none",
    criteria_path: Path | None = None,
    residency_state: str = "unmeasured",
    staged_metadata: Mapping[str, Any] | None = None,
    available_memory_bytes: int | None = None,
    allow_network: bool = False,
    allow_llm_fallback: bool = False,
    dictionary_auto_replace: bool = False,
    cached_result: Mapping[str, Any] | None = None,
    temp_root: Path | str | None = None,
    release_poll_timeout_s: float = 0.5,
    group_alive: Callable[[int], bool] | None = None,
    started_at_fn: Callable[[int], float | None] | None = None,
    process_lock_path: Path | str | None = None,
) -> AsrRunResult:
    """停止済み PCM に対してローカル隔離 ASR を実行し、結果と補助情報を分離して返す。"""
    if allow_network:
        raise AudioAsrError("network_forbidden")
    if allow_llm_fallback:
        raise AudioAsrError("llm_fallback_forbidden")
    if dictionary_auto_replace:
        raise AudioAsrError("dictionary_auto_replace_forbidden")
    if residency_state not in RESIDENCY_STATES:
        raise ValueError("invalid_fields")

    spec = resolve_asr_candidate(candidate_id, extra_specs=extra_specs)
    _validate_stopped_pcm(
        pcm_source,
        total_samples,
        audio_state=audio_state,
        is_stopped=is_stopped,
        language=language,
    )

    artifact_check = verify_candidate_artifacts(
        spec,
        staged_metadata=staged_metadata,
        available_memory_bytes=available_memory_bytes,
    )
    if not artifact_check.ok:
        raise AudioCandidateError(artifact_check.reason)

    if require_approved:
        if root is None:
            raise AudioAsrError("unapproved_or_unstaged")
        ok_gate, gate_reason = check_production_asr_gate(
            root,
            spec,
            diarizer_mode=diarizer_mode,
            criteria_path=criteria_path,
        )
        if not ok_gate:
            raise AudioAsrError(gate_reason)

    eff_deadline = time.monotonic() + isolation.STAGE_LIMITS["asr"].timeout_s if deadline is None else deadline
    if time.monotonic() >= eff_deadline:
        raise isolation.AudioStageTimeout("audio_deadline_exceeded", stage="asr")
    if not current():
        raise isolation.AudioStageTimeout("audio_cancelled", stage="asr")

    t_start = time.monotonic()
    config_digest = spec.config_digest()

    if speech_spans is not None:
        if pcm_source is not None or read_samples is not None:
            pcm_digest, raw_nonzero = _sha256_pcm(pcm_source, total_samples, read_samples=read_samples)
            if raw_nonzero and not speech_spans:
                # 音があるのに発話区間が空の入力を、無音の成功として返さない。
                raise AudioAsrError("nonzero_pcm_empty_response")
        else:
            pcm_digest = payload_hash({
                "synthetic_spans": [[s, e] for s, e in speech_spans],
                "total_samples": total_samples,
            })
        plans, skipped_silence, nonzero = plan_speech_chunks(
            pcm_source,
            total_samples,
            max_chunk_samples=max_chunk_samples,
            overlap_samples=overlap_samples,
            min_silence_samples=min_silence_samples,
            silence_peak_threshold=silence_peak_threshold,
            read_samples=read_samples,
            speech_spans=speech_spans,
        )
    else:
        pcm_digest, nonzero = _sha256_pcm(pcm_source, total_samples, read_samples=read_samples)
        if not nonzero:
            plans, skipped_silence = [], total_samples
        else:
            plans, skipped_silence, nonzero = plan_speech_chunks(
                pcm_source,
                total_samples,
                max_chunk_samples=max_chunk_samples,
                overlap_samples=overlap_samples,
                min_silence_samples=min_silence_samples,
                silence_peak_threshold=silence_peak_threshold,
                read_samples=read_samples,
            )

    plan_digest = chunk_plan_digest(plans, total_samples)
    cache_key = asr_result_cache_key(
        pcm_sha256=pcm_digest,
        candidate_id=spec.candidate_id,
        config_digest=config_digest,
        chunk_plan_digest_value=plan_digest,
        language=FIXED_LANGUAGE,
    )

    if cached_result is not None:
        cache_ok, cache_reason = validate_cached_asr_result(
            cached_result,
            expected_cache_key=cache_key,
            expected_config_digest=config_digest,
            expected_pcm_sha256=pcm_digest,
        )
        if not cache_ok:
            raise AudioCandidateError(cache_reason)

    if not nonzero:
        elapsed_ms = max(0, int((time.monotonic() - t_start) * 1000))
        return AsrRunResult(
            silent=True,
            segments=(),
            auxiliary={
                "candidate_id": spec.candidate_id,
                "config_digest": config_digest,
                "language": FIXED_LANGUAGE,
                "actual_device": "unverified",
                "device_verified": False,
                "residency_state": residency_state,
                "chunk_count": 0,
                "skipped_silence_samples": total_samples,
                "boundary_dedup_count": 0,
                "pcm_sha256": pcm_digest,
                "chunk_plan_digest": plan_digest,
                "cache_key": cache_key,
                "dictionary_auto_replace": False,
                "llm_fallback_used": False,
                "network_used": False,
                "elapsed_ms": elapsed_ms,
                "stage_output_bytes": 0,
                "released": True,
            },
        )

    if command_for_chunk is None and stage_runner is None:
        raise ValueError("not_available")

    chunk_outputs: list[tuple[AudioChunkPlan, list[dict[str, Any]]]] = []
    observed_devices: list[tuple[str, bool]] = []
    total_output_bytes = 0
    total_output_limit = isolation.STAGE_LIMITS["asr"].output_limit_bytes
    if output_limit is not None:
        total_output_limit = min(total_output_limit, output_limit)

    for plan in plans:
        if not current():
            raise isolation.AudioStageTimeout("audio_cancelled", stage="asr")
        if time.monotonic() >= eff_deadline:
            raise isolation.AudioStageTimeout("audio_deadline_exceeded", stage="asr")

        if speech_spans is not None and pcm_source is None and read_samples is None:
            chunk_pcm = b""
        else:
            chunk_pcm = _slice_pcm_bytes(
                pcm_source,
                plan.start_sample,
                plan.end_sample,
                total_samples=total_samples,
                read_samples=read_samples,
            )

        if stage_runner is not None:
            reply = stage_runner(plan, chunk_pcm, spec)
            chunk_devices: list[tuple[str, bool]] = []
            if isinstance(reply, Mapping):
                if reply.get("error_code"):
                    raise AudioCandidateError(str(reply["error_code"]))
                raw_rows = reply.get("segments")
                if "actual_device" in reply:
                    chunk_devices.append(_normalize_actual_device(reply.get("actual_device")))
                elif "device" in reply:
                    chunk_devices.append(_normalize_actual_device(reply.get("device")))
            else:
                raw_rows = reply
            if type(raw_rows) is not list:
                raise ValueError("invalid_fields")
            if not raw_rows:
                # 非ゼロチャンクに対する空応答は無音成功扱いせず拒否する。
                raise AudioAsrError("nonzero_pcm_empty_response")
            for row in raw_rows:
                if isinstance(row, Mapping) and "device" in row:
                    chunk_devices.append(_normalize_actual_device(row.get("device")))
            if not chunk_devices:
                chunk_devices.append(("unverified", False))
            observed_devices.extend(chunk_devices)
            chunk_outputs.append((plan, raw_rows))
        else:
            assert command_for_chunk is not None
            argv = command_for_chunk(plan, spec)
            remaining_bytes = total_output_limit - total_output_bytes
            if remaining_bytes <= 0:
                raise isolation.AudioIsolationError("audio_output_limit_exceeded", stage="asr")
            try:
                rows, out_bytes = isolation.run_stage(
                    "asr",
                    chunk_pcm,
                    plan.sample_count,
                    argv,
                    deadline=eff_deadline,
                    current=current,
                    launch_guard=launch_guard,
                    verify_entity=verify_entity,
                    on_child=on_child,
                    output_limit=remaining_bytes,
                    budget=budget,
                    settings=stage_settings,
                    temp_root=temp_root,
                    release_poll_timeout_s=release_poll_timeout_s,
                    group_alive=group_alive,
                    started_at_fn=started_at_fn,
                    process_lock_path=process_lock_path,
                )
            except ValueError as exc:
                # isolation.validate_asr が非ゼロ PCM の空配列を拒否した場合、明示理由へ昇格させる。
                if str(exc) == "invalid_fields":
                    raise AudioAsrError("nonzero_pcm_empty_response") from exc
                raise
            total_output_bytes += out_bytes
            chunk_devices = []
            for row in rows:
                if "device" in row:
                    chunk_devices.append(_normalize_actual_device(row.get("device")))
            if not chunk_devices:
                chunk_devices.append(("unverified", False))
            observed_devices.extend(chunk_devices)
            chunk_outputs.append((plan, rows))

    if not current():
        raise isolation.AudioStageTimeout("audio_cancelled", stage="asr")
    if time.monotonic() >= eff_deadline:
        raise isolation.AudioStageTimeout("audio_deadline_exceeded", stage="asr")

    merged_rows, dedup_count = merge_chunk_segments(chunk_outputs, total_samples=total_samples)
    if not merged_rows:
        raise AudioAsrError("nonzero_pcm_empty_response")

    # 隔離プロトコル v2 の ASR 検証契約を厳密に満たすことを確認する。
    isolation.validate_asr(merged_rows, total_samples, allow_empty=False)

    # 非ゼロ PCM が手元にある場合は、各セグメント区間が本当に非ゼロ音声上にあることも確認する。
    if pcm_source is not None or read_samples is not None:
        for seg in merged_rows:
            if not isolation.span_has_nonzero(
                pcm_source,
                seg["start_sample"],
                seg["end_sample"],
                total_samples=total_samples,
                read_samples=read_samples,
            ):
                raise ValueError("invalid_fields")

    unique_devices = {d for d, verified in observed_devices if verified}
    if len(unique_devices) == 1 and all(v for _, v in observed_devices):
        actual_device = next(iter(unique_devices))
        device_verified = True
    else:
        actual_device = "unverified"
        device_verified = False

    elapsed_ms = max(0, int((time.monotonic() - t_start) * 1000))
    return AsrRunResult(
        silent=False,
        segments=tuple(dict(r) for r in merged_rows),
        auxiliary={
            "candidate_id": spec.candidate_id,
            "config_digest": config_digest,
            "language": FIXED_LANGUAGE,
            "actual_device": actual_device,
            "device_verified": device_verified,
            "residency_state": residency_state,
            "chunk_count": len(plans),
            "skipped_silence_samples": skipped_silence,
            "boundary_dedup_count": dedup_count,
            "pcm_sha256": pcm_digest,
            "chunk_plan_digest": plan_digest,
            "cache_key": cache_key,
            "dictionary_auto_replace": False,
            "llm_fallback_used": False,
            "network_used": False,
            "elapsed_ms": elapsed_ms,
            "stage_output_bytes": total_output_bytes,
            "released": True,
        },
    )


# ---- VA08 (#1667): Qwen3-ForcedAligner-0.6B MLX 日本語時刻補正アダプター ----

def _is_combining_or_vs(ch: str) -> bool:
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Mc", "Me"):
        return True
    cp = ord(ch)
    return (0xFE00 <= cp <= 0xFE0F) or (0xE0100 <= cp <= 0xE01EF)


def _grapheme_spans(text: str) -> list[tuple[int, int, str]]:
    """Unicode 結合文字・異体字セレクタを分割せず原文の (start, end, cluster) 列を返す。"""
    clusters: list[tuple[int, int, str]] = []
    i = 0
    n = len(text)
    while i < n:
        start = i
        i += 1
        while i < n and _is_combining_or_vs(text[i]):
            i += 1
        clusters.append((start, i, text[start:i]))
    return clusters


def _char_script(cluster: str) -> str:
    base = cluster[0]
    if base.isspace():
        return "space"
    cp = ord(base)
    if base.isdigit():
        return "digit"
    if ("a" <= base <= "z") or ("A" <= base <= "Z"):
        return "latin"
    if 0x3040 <= cp <= 0x309F:
        return "hiragana"
    if (0x30A0 <= cp <= 0x30FF) or base == "ー":
        return "katakana"
    if (0x4E00 <= cp <= 0x9FFF) or (0x3400 <= cp <= 0x4DBF) or base == "々":
        return "kanji"
    cat = unicodedata.category(base)
    if cat.startswith("P") or cat.startswith("S"):
        return "punct"
    return "other"


def tokenize_for_alignment(
    text: str,
    *,
    dictionary_terms: Iterable[str] = (),
) -> list[TextToken]:
    """変換前テキストを原文位置不変でトークン化する。

    小数（0.5 対 5）、単位、薬品名、漢字かな、繰り返し、句読点、否定、Unicode 結合文字の
    正確な ``(char_start, char_end)`` を無加工の原文上に保持する。
    """
    if type(text) is not str or "\x00" in text:
        raise ValueError("invalid_fields")
    clusters = _grapheme_spans(text)
    vocab = sorted({t for t in dictionary_terms if isinstance(t, str) and t}, key=len, reverse=True)

    tokens: list[TextToken] = []
    idx = 0
    total = len(clusters)

    while idx < total:
        c_start, c_end, cluster = clusters[idx]
        script = _char_script(cluster)
        if script == "space":
            idx += 1
            continue

        # 固定分かち書き辞書による最長一致（結合文字境界を絶対に壊さない）。
        matched_term = None
        if vocab:
            rest = text[c_start:]
            for term in vocab:
                if rest.startswith(term):
                    target_end = c_start + len(term)
                    # 終端がグラフェム境界に一致する場合のみ採用する。
                    j = idx
                    while j < total and clusters[j][1] < target_end:
                        j += 1
                    if j < total and clusters[j][1] == target_end:
                        matched_term = (c_start, target_end, j + 1)
                        break
        if matched_term is not None:
            t_start, t_end, next_idx = matched_term
            tokens.append(TextToken(len(tokens), text[t_start:t_end], t_start, t_end, "word"))
            idx = next_idx
            continue

        # 数値（小数点 0.5 や負号/桁区切りを含むが末尾の句点とは分離する）。
        if script == "digit":
            j = idx + 1
            seen_dot = False
            while j < total:
                _, _, nxt = clusters[j]
                nxt_script = _char_script(nxt)
                if nxt_script == "digit":
                    j += 1
                    continue
                if nxt == "." and not seen_dot and j + 1 < total and _char_script(clusters[j + 1][2]) == "digit":
                    seen_dot = True
                    j += 1
                    continue
                break
            t_end = clusters[j - 1][1]
            tokens.append(TextToken(len(tokens), text[c_start:t_end], c_start, t_end, "number"))
            idx = j
            continue

        # 英字（mg / mL / g 等）は連続ランとして保持する。
        if script == "latin":
            j = idx + 1
            while j < total and _char_script(clusters[j][2]) == "latin":
                j += 1
            t_end = clusters[j - 1][1]
            tokens.append(TextToken(len(tokens), text[c_start:t_end], c_start, t_end, "unit"))
            idx = j
            continue

        # カタカナ（薬品名等）・漢字・ひらがなはそれぞれの連続ランで切る（繰り返しや否定も原文位置を保つ）。
        if script in ("katakana", "kanji", "hiragana"):
            j = idx + 1
            while j < total and _char_script(clusters[j][2]) == script:
                j += 1
            t_end = clusters[j - 1][1]
            tokens.append(TextToken(len(tokens), text[c_start:t_end], c_start, t_end, "word"))
            idx = j
            continue

        # 句読点・記号は 1 グラフェム単位で正確に保持する。
        tokens.append(TextToken(len(tokens), cluster, c_start, c_end, "punct"))
        idx += 1

    return tokens


def verify_aligner_dictionary(
    dictionary_path: Path | str | None,
    expected_sha256: str,
) -> tuple[bool, str, tuple[str, ...]]:
    """日本語分かち書き辞書の実体・権限・SHA-256 を検証して語彙を返す。"""
    if type(expected_sha256) is not str or not _SHA256_RE.fullmatch(expected_sha256):
        return False, "align_dictionary_missing", ()
    if dictionary_path is None:
        return False, "align_dictionary_missing", ()
    path = Path(dictionary_path)
    if path.is_symlink() or path.parent.is_symlink():
        return False, "align_dictionary_missing", ()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o022
                or info.st_size == 0
                or info.st_size > 16 * 1024 * 1024
            ):
                return False, "align_dictionary_missing", ()
            raw = stream.read()
    except OSError:
        return False, "align_dictionary_missing", ()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        return False, "align_dictionary_missing", ()
    try:
        terms = tuple(line.strip() for line in raw.decode("utf-8").splitlines() if line.strip() and not line.startswith("#"))
    except UnicodeDecodeError:
        return False, "align_dictionary_missing", ()
    return True, "", terms


def build_align_windows(
    asr_rows: Sequence[Mapping[str, Any]],
    total_samples: int,
    *,
    max_window_samples: int = ALIGN_WINDOW_MAX_SAMPLES,
    pad_before_samples: int = DEFAULT_ALIGN_PAD_SAMPLES,
    pad_after_samples: int = DEFAULT_ALIGN_PAD_SAMPLES,
    gap_boundaries: Sequence[int] = (),
    segment_audio_groups: Mapping[int, Any] | None = None,
    gap_after_segments: Iterable[int] = (),
) -> list[AlignWindowPlan]:
    """ASR セグメントを前後余白込みで 300 秒以下の時刻補正窓へ分割する。

    - 前後余白を含めて ``window_end_sample - window_start_sample <= max_window_samples``（<= 300 秒）。
    - ``gap_boundaries``・``has_gap``・異なる ``audio_id``/``contiguous_group`` の境界をまたぐ連結は厳禁。
    """
    if (
        not _is_int(total_samples)
        or not (1 <= total_samples <= MAX_SAMPLES)
        or not _is_int(max_window_samples)
        or not (1 <= max_window_samples <= ALIGN_WINDOW_MAX_SAMPLES)
        or not _is_int(pad_before_samples)
        or pad_before_samples < 0
        or not _is_int(pad_after_samples)
        or pad_after_samples < 0
    ):
        raise ValueError("invalid_fields")
    if not asr_rows:
        return []

    sorted_gaps = sorted(set(int(g) for g in gap_boundaries if 0 < int(g) < total_samples))
    gap_after_set = set(gap_after_segments)

    def _group_bounds(start_s: int, end_s: int) -> tuple[int, int, int]:
        """対象区間を含む連続区間（ギャップに挟まれた領域）の [lo, hi] と番号を返す。"""
        lo = 0
        hi = total_samples
        group_id = 0
        for g in sorted_gaps:
            if g <= start_s:
                lo = g
                group_id += 1
            elif g >= end_s:
                hi = g
                break
            else:
                # 1 セグメント自体がギャップ境界をまたぐ不正状態。
                raise AudioAlignError("align_gap_bridge_forbidden")
        return lo, hi, group_id

    # 各セグメントの連続グループを決定する（ギャップ境界・audio_id・has_gap のいずれも分離境界とする）。
    seg_meta: list[tuple[int, int, int, int, int, Any]] = []
    explicit_group = 0
    prev_audio_key = None
    prev_end = 0
    for idx, row in enumerate(asr_rows):
        st = row["start_sample"]
        en = row["end_sample"]
        if not (_is_int(st) and _is_int(en) and prev_end <= st < en <= total_samples):
            raise ValueError("invalid_fields")
        lo, hi, g_id = _group_bounds(st, en)
        audio_key = None
        if segment_audio_groups is not None and idx in segment_audio_groups:
            audio_key = segment_audio_groups[idx]
        elif "audio_id" in row:
            audio_key = row["audio_id"]
        if idx > 0 and (
            (prev_audio_key is not None and audio_key != prev_audio_key)
            or (idx - 1) in gap_after_set
            or asr_rows[idx - 1].get("has_gap") is True
        ):
            explicit_group += 1
        seg_meta.append((idx, st, en, lo, hi, (g_id, explicit_group, audio_key)))
        prev_audio_key = audio_key
        prev_end = en

    # 同一グループ内の隣接グループ境界で余白が越境しないよう、各グループの [min_bound, max_bound] を厳格化する。
    group_bounds_map: dict[Any, list[int]] = {}
    for _idx, st, en, lo, hi, gkey in seg_meta:
        if gkey not in group_bounds_map:
            group_bounds_map[gkey] = [lo, hi]
    ordered_groups: list[tuple[Any, int, int]] = []
    for _idx, st, en, _lo, _hi, gkey in seg_meta:
        if not ordered_groups or ordered_groups[-1][0] != gkey:
            ordered_groups.append((gkey, st, en))
        else:
            prev_g, prev_st, _ = ordered_groups[-1]
            ordered_groups[-1] = (prev_g, prev_st, en)
    for gi in range(len(ordered_groups) - 1):
        g_cur, _c_st, c_en = ordered_groups[gi]
        g_nxt, n_st, _n_en = ordered_groups[gi + 1]
        # ギャップまたぎ防止: 前のグループの上限は c_en（またはギャップ位置）、次グループの下限は n_st まで。
        group_bounds_map[g_cur][1] = min(group_bounds_map[g_cur][1], c_en)
        group_bounds_map[g_nxt][0] = max(group_bounds_map[g_nxt][0], n_st)

    windows: list[AlignWindowPlan] = []
    cur_indices: list[int] = []
    cur_raw_start = 0
    cur_raw_end = 0
    cur_group: Any = None
    group_numeric_id = 0
    group_to_num: dict[Any, int] = {}

    def _padded_bounds(raw_start: int, raw_end: int, gkey: Any) -> tuple[int, int, int, int]:
        g_lo, g_hi = group_bounds_map[gkey]
        span = raw_end - raw_start
        if span > max_window_samples:
            # 単一セグメント自体が 300 秒超のときは 300 秒上限で切り出す（はみ出す語は後段で unaligned）。
            w_start = raw_start
            w_end = raw_start + max_window_samples
            return w_start, w_end, 0, 0
        slack = max_window_samples - span
        # 余白はグループ境界内に収め、かつ合計が slack を超えないように配分する。
        avail_before = min(pad_before_samples, raw_start - g_lo)
        avail_after = min(pad_after_samples, g_hi - raw_end)
        if avail_before + avail_after > slack:
            eff_before = min(avail_before, slack // 2)
            eff_after = min(avail_after, slack - eff_before)
            # 残余があれば前側へ回す。
            rem = slack - eff_before - eff_after
            if rem > 0 and eff_before < avail_before:
                add_b = min(rem, avail_before - eff_before)
                eff_before += add_b
        else:
            eff_before = avail_before
            eff_after = avail_after
        w_start = raw_start - eff_before
        w_end = raw_end + eff_after
        return w_start, w_end, eff_before, eff_after

    def _flush() -> None:
        nonlocal cur_indices, cur_group, group_numeric_id
        if not cur_indices:
            return
        if cur_group not in group_to_num:
            group_to_num[cur_group] = group_numeric_id
            group_numeric_id += 1
        w_start, w_end, p_before, p_after = _padded_bounds(cur_raw_start, cur_raw_end, cur_group)
        if w_end - w_start > max_window_samples:
            raise AudioAlignError("align_window_exceeded")
        # どのギャップ境界もまたいでいないことを最終検証する。
        for g in sorted_gaps:
            if w_start < g < w_end:
                raise AudioAlignError("align_gap_bridge_forbidden")
        windows.append(
            AlignWindowPlan(
                window_index=len(windows),
                window_start_sample=w_start,
                window_end_sample=w_end,
                segment_indices=tuple(cur_indices),
                pad_before_samples=p_before,
                pad_after_samples=p_after,
                contiguous_group=group_to_num[cur_group],
            )
        )
        cur_indices = []
        cur_group = None

    for idx, st, en, _lo, _hi, gkey in seg_meta:
        if not cur_indices:
            cur_indices = [idx]
            cur_raw_start = st
            cur_raw_end = en
            cur_group = gkey
            continue
        # ギャップ境界（異なるグループ）は長さに関わらず絶対に連結しない。
        if gkey != cur_group:
            _flush()
            cur_indices = [idx]
            cur_raw_start = st
            cur_raw_end = en
            cur_group = gkey
            continue
        # 同一グループでも前後余白込みで 300 秒（max_window_samples）を超えるなら新しい窓へ分ける。
        g_lo, g_hi = group_bounds_map[gkey]
        cand_span = en - cur_raw_start
        cand_before = min(pad_before_samples, cur_raw_start - g_lo)
        cand_after = min(pad_after_samples, g_hi - en)
        if cand_span + cand_before + cand_after <= max_window_samples:
            cur_indices.append(idx)
            cur_raw_end = en
        else:
            _flush()
            cur_indices = [idx]
            cur_raw_start = st
            cur_raw_end = en
            cur_group = gkey

    _flush()
    return windows


def _ensure_asr_released(
    *,
    asr_released: bool = False,
    asr_release_report: isolation.ReleaseReport | None = None,
    asr_handle: isolation.StageProcessHandle | None = None,
    group_alive: Callable[[int], bool] | None = None,
    started_at_fn: Callable[[int], float | None] | None = None,
) -> bool:
    """時刻補正を起動する前に ASR のロード解放が確認済みであることを強制する。"""
    unreleased = isolation.clear_unreleased_handles(
        force=False,
        group_alive=group_alive,
        started_at_fn=started_at_fn,
    )
    if not unreleased.released:
        raise AudioAlignError("asr_release_unverified")
    if asr_handle is not None:
        rep = isolation.verify_released(
            asr_handle,
            poll_timeout_s=0.0,
            group_alive=group_alive,
            started_at_fn=started_at_fn,
        )
        if not rep.released:
            raise AudioAlignError("asr_release_unverified")
        return True
    if asr_release_report is not None:
        if not isinstance(asr_release_report, isolation.ReleaseReport) or not asr_release_report.released:
            raise AudioAlignError("asr_release_unverified")
        return True
    if asr_released is True:
        return True
    raise AudioAlignError("asr_release_unverified")


def _compute_timing_error_stats(
    words: Sequence[Mapping[str, Any]],
    reference_word_timings: Mapping[tuple[int, int, int], tuple[int, int]] | None,
) -> dict[str, Any]:
    if not reference_word_timings:
        return {
            "reference_available": False,
            "evaluated_word_count": 0,
            "median_abs_error_ms": None,
            "p95_abs_error_ms": None,
            "max_abs_error_ms": None,
        }
    errors_ms: list[float] = []
    for w in words:
        if w["status"] != "aligned":
            continue
        key = (w["segment_n"], w["char_start"], w["char_end"])
        if key not in reference_word_timings:
            continue
        ref_start, ref_end = reference_word_timings[key]
        start_err_ms = abs(w["start_sample"] - ref_start) * 1000.0 / SAMPLE_RATE
        end_err_ms = abs(w["end_sample"] - ref_end) * 1000.0 / SAMPLE_RATE
        errors_ms.append((start_err_ms + end_err_ms) / 2.0)
    if not errors_ms:
        return {
            "reference_available": True,
            "evaluated_word_count": 0,
            "median_abs_error_ms": None,
            "p95_abs_error_ms": None,
            "max_abs_error_ms": None,
        }
    errors_ms.sort()
    n = len(errors_ms)
    mid = n // 2
    median = errors_ms[mid] if n % 2 == 1 else (errors_ms[mid - 1] + errors_ms[mid]) / 2.0
    p95_idx = min(n - 1, max(0, math.ceil(0.95 * n) - 1))
    return {
        "reference_available": True,
        "evaluated_word_count": n,
        "median_abs_error_ms": round(median, 3),
        "p95_abs_error_ms": round(errors_ms[p95_idx], 3),
        "max_abs_error_ms": round(errors_ms[-1], 3),
    }


def run_forced_alignment(
    asr_rows: Sequence[Mapping[str, Any]],
    pcm_source: Any,
    total_samples: int,
    *,
    asr_released: bool = False,
    asr_release_report: isolation.ReleaseReport | None = None,
    asr_handle: isolation.StageProcessHandle | None = None,
    dictionary_path: Path | str | None = None,
    dictionary_sha256: str = "",
    dictionary_terms: Iterable[str] | None = None,
    max_window_samples: int = ALIGN_WINDOW_MAX_SAMPLES,
    pad_before_samples: int = DEFAULT_ALIGN_PAD_SAMPLES,
    pad_after_samples: int = DEFAULT_ALIGN_PAD_SAMPLES,
    gap_boundaries: Sequence[int] = (),
    segment_audio_groups: Mapping[int, Any] | None = None,
    gap_after_segments: Iterable[int] = (),
    read_samples: Callable[[int, int], bytes] | None = None,
    align_runner: Callable[[AlignWindowPlan, bytes, list[dict[str, Any]]], Sequence[Mapping[str, Any]]] | None = None,
    reference_word_timings: Mapping[tuple[int, int, int], tuple[int, int]] | None = None,
    deadline: float | None = None,
    current: Callable[[], bool] = lambda: True,
    group_alive: Callable[[int], bool] | None = None,
    started_at_fn: Callable[[int], float | None] | None = None,
) -> AlignRunResult:
    """Qwen3-ForcedAligner-0.6B MLX による 5 分以内分割の日本語単語時刻補正を実行する。

    - ASR のロード解放確認が済むまで起動しない。
    - 前後余白込みで 300 秒以下、かつ音声切断境界をまたがない窓へ分割する。
    - 時刻異常・欠測・窓境界・辞書不足時は精度を偽る均等割付をせず ``status="unaligned"`` とする。
    - 既存セグメントの ``n``・``text``・引用オフセットは一切変更しない。
    """
    _ensure_asr_released(
        asr_released=asr_released,
        asr_release_report=asr_release_report,
        asr_handle=asr_handle,
        group_alive=group_alive,
        started_at_fn=started_at_fn,
    )

    # 既存 ASR 行のコピーを不変ベースとして保持し、基本スキーマを検証する。
    immutable_segments = tuple(
        {
            "n": row["n"],
            "start_sample": row["start_sample"],
            "end_sample": row["end_sample"],
            "text": row["text"],
        }
        for row in asr_rows
    )
    if not immutable_segments:
        return AlignRunResult(
            segments=(),
            words=(),
            windows=(),
            report={
                "aligner_id": ALIGNER_FIXED_SPEC["aligner_id"],
                "dictionary_verified": False,
                "total_words": 0,
                "aligned_words": 0,
                "unaligned_words": 0,
                "unaligned_rate": 0.0,
                "unaligned_reasons": {},
                "window_count": 0,
                "timing_error": _compute_timing_error_stats((), reference_word_timings),
                "requires_legacy_recomputation": False,
                "playback_safe": True,
            },
        )

    isolation.validate_asr([dict(s) for s in immutable_segments], total_samples, allow_empty=False)

    eff_deadline = time.monotonic() + isolation.STAGE_LIMITS["align"].timeout_s if deadline is None else deadline
    if time.monotonic() >= eff_deadline:
        raise isolation.AudioStageTimeout("audio_deadline_exceeded", stage="align")
    if not current():
        raise isolation.AudioStageTimeout("audio_cancelled", stage="align")

    windows = build_align_windows(
        asr_rows,
        total_samples,
        max_window_samples=max_window_samples,
        pad_before_samples=pad_before_samples,
        pad_after_samples=pad_after_samples,
        gap_boundaries=gap_boundaries,
        segment_audio_groups=segment_audio_groups,
        gap_after_segments=gap_after_segments,
    )

    # 日本語分かち書き辞書（SHA-256 固定）の照合。不足・破損時は均等割付せず全語を unaligned にする。
    if dictionary_terms is not None:
        dict_ok = bool(_SHA256_RE.fullmatch(dictionary_sha256))
        dict_reason = "" if dict_ok else "align_dictionary_missing"
        vocab: tuple[str, ...] = tuple(dictionary_terms) if dict_ok else ()
    else:
        dict_ok, dict_reason, vocab = verify_aligner_dictionary(dictionary_path, dictionary_sha256)

    unaligned_reasons: dict[str, int] = {}

    def _bump_reason(code: str) -> None:
        unaligned_reasons[code] = unaligned_reasons.get(code, 0) + 1

    words_out: list[dict[str, Any]] = []
    word_counter = 0

    if not dict_ok:
        for seg in immutable_segments:
            for tok in tokenize_for_alignment(seg["text"]):
                words_out.append({
                    "word_index": word_counter,
                    "segment_n": seg["n"],
                    "char_start": tok.char_start,
                    "char_end": tok.char_end,
                    "start_sample": None,
                    "end_sample": None,
                    "status": "unaligned",
                })
                word_counter += 1
                _bump_reason(dict_reason or "align_dictionary_missing")
        isolation.validate_align(words_out, total_samples, asr_rows=[dict(s) for s in immutable_segments], allow_empty=True)
        total_words = len(words_out)
        report = {
            "aligner_id": ALIGNER_FIXED_SPEC["aligner_id"],
            "dictionary_verified": False,
            "dictionary_reason": dict_reason or "align_dictionary_missing",
            "total_words": total_words,
            "aligned_words": 0,
            "unaligned_words": total_words,
            "unaligned_rate": 1.0 if total_words else 0.0,
            "unaligned_reasons": dict(unaligned_reasons),
            "window_count": len(windows),
            "timing_error": _compute_timing_error_stats(words_out, reference_word_timings),
            "requires_legacy_recomputation": False,
            "playback_safe": True,
        }
        return AlignRunResult(
            segments=immutable_segments,
            words=tuple(words_out),
            windows=tuple(windows),
            report=report,
        )

    if align_runner is None:
        raise ValueError("not_available")

    prev_aligned_end = 0
    for window in windows:
        if not current():
            raise isolation.AudioStageTimeout("audio_cancelled", stage="align")
        if time.monotonic() >= eff_deadline:
            raise isolation.AudioStageTimeout("audio_deadline_exceeded", stage="align")
        if window.sample_count > ALIGN_WINDOW_MAX_SAMPLES:
            raise AudioAlignError("align_window_exceeded")

        # 対象窓に属するトークン一覧（原文の正確な文字位置を保持）。
        window_tokens: list[dict[str, Any]] = []
        for seg_idx in window.segment_indices:
            seg = immutable_segments[seg_idx]
            for tok in tokenize_for_alignment(seg["text"], dictionary_terms=vocab):
                window_tokens.append({
                    "segment_n": seg["n"],
                    "char_start": tok.char_start,
                    "char_end": tok.char_end,
                    "surface": tok.surface,
                    "kind": tok.kind,
                    "segment_start_sample": seg["start_sample"],
                    "segment_end_sample": seg["end_sample"],
                })

        if pcm_source is None and read_samples is None:
            window_pcm = b""
        else:
            window_pcm = _slice_pcm_bytes(
                pcm_source,
                window.window_start_sample,
                window.window_end_sample,
                total_samples=total_samples,
                read_samples=read_samples,
            )

        raw_aligned = align_runner(window, window_pcm, [dict(t) for t in window_tokens])
        by_key: dict[tuple[int, int, int], Mapping[str, Any]] = {}
        for item in raw_aligned:
            if not isinstance(item, Mapping):
                continue
            key = (item.get("segment_n"), item.get("char_start"), item.get("char_end"))
            if all(_is_int(k) for k in key):
                by_key[key] = item

        for tok in window_tokens:
            key = (tok["segment_n"], tok["char_start"], tok["char_end"])
            entry = by_key.get(key)

            # 単一セグメントが 300 秒窓をはみ出す場合など、窓外に落ちたトークンは未確定とする。
            if entry is None:
                words_out.append({
                    "word_index": word_counter,
                    "segment_n": tok["segment_n"],
                    "char_start": tok["char_start"],
                    "char_end": tok["char_end"],
                    "start_sample": None,
                    "end_sample": None,
                    "status": "unaligned",
                })
                word_counter += 1
                _bump_reason("missing_timestamp")
                continue

            if entry.get("status") == "unaligned" or entry.get("boundary_ambiguous") is True:
                words_out.append({
                    "word_index": word_counter,
                    "segment_n": tok["segment_n"],
                    "char_start": tok["char_start"],
                    "char_end": tok["char_end"],
                    "start_sample": None,
                    "end_sample": None,
                    "status": "unaligned",
                })
                word_counter += 1
                _bump_reason("window_boundary" if entry.get("boundary_ambiguous") else "model_unaligned")
                continue

            local_start = entry.get("local_start_sample", entry.get("start_sample"))
            local_end = entry.get("local_end_sample", entry.get("end_sample"))
            is_abs = entry.get("is_absolute") is True

            reason_bad = ""
            abs_start: int | None = None
            abs_end: int | None = None
            if not (_is_int(local_start) and _is_int(local_end)):
                reason_bad = "missing_timestamp"
            elif is_abs:
                abs_start, abs_end = local_start, local_end
                if not (window.window_start_sample <= abs_start < abs_end <= window.window_end_sample <= total_samples):
                    reason_bad = "out_of_bounds"
            else:
                if not (0 <= local_start < local_end <= window.sample_count):
                    reason_bad = "out_of_bounds"
                else:
                    abs_start = window.window_start_sample + local_start
                    abs_end = window.window_start_sample + local_end

            if not reason_bad and abs_start is not None and abs_end is not None:
                seg_start_s = tok["segment_start_sample"]
                seg_end_s = tok["segment_end_sample"]
                if not (seg_start_s <= abs_start < abs_end <= seg_end_s):
                    reason_bad = "out_of_segment_bounds"
                elif abs_start < prev_aligned_end or abs_end > total_samples:
                    reason_bad = "non_monotonic"
                elif (pcm_source is not None or read_samples is not None) and not isolation.span_has_nonzero(
                    pcm_source,
                    abs_start,
                    abs_end,
                    total_samples=total_samples,
                    read_samples=read_samples,
                ):
                    reason_bad = "silent_span"

            if reason_bad:
                # 異常時刻・欠測・無音区間は均等割付せず必ず unaligned にする（誤再生防止）。
                words_out.append({
                    "word_index": word_counter,
                    "segment_n": tok["segment_n"],
                    "char_start": tok["char_start"],
                    "char_end": tok["char_end"],
                    "start_sample": None,
                    "end_sample": None,
                    "status": "unaligned",
                })
                word_counter += 1
                _bump_reason(reason_bad)
            else:
                assert abs_start is not None and abs_end is not None
                words_out.append({
                    "word_index": word_counter,
                    "segment_n": tok["segment_n"],
                    "char_start": tok["char_start"],
                    "char_end": tok["char_end"],
                    "start_sample": abs_start,
                    "end_sample": abs_end,
                    "status": "aligned",
                })
                prev_aligned_end = abs_end
                word_counter += 1

    isolation.validate_align(words_out, total_samples, asr_rows=[dict(s) for s in immutable_segments], allow_empty=True)
    total_words = len(words_out)
    aligned_count = sum(1 for w in words_out if w["status"] == "aligned")
    unaligned_count = total_words - aligned_count
    unaligned_rate = round(unaligned_count / total_words, 6) if total_words else 0.0

    report = {
        "aligner_id": ALIGNER_FIXED_SPEC["aligner_id"],
        "dictionary_verified": True,
        "dictionary_sha256": dictionary_sha256,
        "total_words": total_words,
        "aligned_words": aligned_count,
        "unaligned_words": unaligned_count,
        "unaligned_rate": unaligned_rate,
        "unaligned_reasons": dict(unaligned_reasons),
        "window_count": len(windows),
        "timing_error": _compute_timing_error_stats(words_out, reference_word_timings),
        "requires_legacy_recomputation": False,
        "playback_safe": True,
    }
    return AlignRunResult(
        segments=immutable_segments,
        words=tuple(words_out),
        windows=tuple(windows),
        report=report,
    )


def verify_citation_offsets_preserved(
    original_segments: Sequence[Mapping[str, Any]],
    align_result: AlignRunResult,
    citations: Sequence[Mapping[str, Any]],
) -> bool:
    """既存セグメントの n・text・引用オフセット（結合文字含む）が時刻補正後も不変であることを検査する。"""
    if len(original_segments) != len(align_result.segments):
        return False
    for orig, after in zip(original_segments, align_result.segments):
        if orig["n"] != after["n"] or orig["text"] != after["text"]:
            return False
    by_n = {seg["n"]: seg["text"] for seg in align_result.segments}
    for cite in citations:
        seg_n = cite["segment_n"]
        c_start = cite["char_start"]
        c_end = cite["char_end"]
        expected = cite["excerpt"]
        if seg_n not in by_n:
            return False
        if by_n[seg_n][c_start:c_end] != expected:
            return False
    return True


def evaluate_alignment_fallback(align_result: AlignRunResult) -> dict[str, Any]:
    """VA08 の承認条件に基づき、分離なしの発言時刻へ戻すべき条件を判定する。"""
    rep = align_result.report
    thresholds = FALLBACK_TO_SEGMENT_TIMING_CONDITIONS["thresholds"]
    triggered: list[str] = []
    if not rep.get("dictionary_verified", False):
        triggered.append("dictionary_unverified_or_missing")
    if rep.get("unaligned_rate", 0.0) > thresholds["max_unaligned_rate"]:
        triggered.append("unaligned_rate_exceeded")
    timing = rep.get("timing_error", {})
    med = timing.get("median_abs_error_ms")
    p95 = timing.get("p95_abs_error_ms")
    if med is not None and med > thresholds["max_median_timing_error_ms"]:
        triggered.append("median_timing_error_ms_exceeded")
    if p95 is not None and p95 > thresholds["max_p95_timing_error_ms"]:
        triggered.append("p95_timing_error_ms_exceeded")
    return {
        "should_fallback_to_segment_timing": bool(triggered),
        "triggered_conditions": triggered,
        "target_mode": FALLBACK_TO_SEGMENT_TIMING_CONDITIONS["target_mode"],
        "requires_legacy_recomputation": False,
        "preserves_segment_n": True,
        "preserves_citation_offsets": True,
    }


# ---- VA26 (#1685): MLX 8bit と軽量認識候補の同一条件比較・自己記述一覧 ----

_NEGATION_RE = re.compile(r"(?:いいえ|ありません|飲んでいません|飲めていません|していません|できません|ない|ません|中止|拒否)")
_NUMBER_UNIT_RE = re.compile(r"\d+(?:\.\d+)?(?:\s*(?:mg|mL|ml|g|μg|mcg|錠|包|回|日|%|℃|mmHg))?")


def _extract_feature_sets(
    segments: Sequence[Mapping[str, Any]],
    key_terms: Sequence[str] = (),
) -> dict[str, list[str]]:
    full_text = " ".join(seg["text"] for seg in segments)
    found_terms = [t for t in key_terms if t and t in full_text]
    negations = _NEGATION_RE.findall(full_text)
    numbers = _NUMBER_UNIT_RE.findall(full_text)
    return {
        "key_terms": found_terms,
        "negations": negations,
        "numbers": numbers,
    }


def _sample_position_diff(
    base_segments: Sequence[Mapping[str, Any]],
    cand_segments: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    paired = min(len(base_segments), len(cand_segments))
    deltas: list[int] = []
    for i in range(paired):
        d_start = abs(base_segments[i]["start_sample"] - cand_segments[i]["start_sample"])
        d_end = abs(base_segments[i]["end_sample"] - cand_segments[i]["end_sample"])
        deltas.append(max(d_start, d_end))
    return {
        "baseline_segment_count": len(base_segments),
        "candidate_segment_count": len(cand_segments),
        "max_sample_delta": max(deltas) if deltas else 0,
        "max_ms_delta": round((max(deltas) * 1000.0 / SAMPLE_RATE), 3) if deltas else 0.0,
    }


def compare_asr_candidates(
    baseline_result: AsrRunResult,
    candidate_result: AsrRunResult | None,
    *,
    baseline_condition: ComparisonCondition,
    candidate_condition: ComparisonCondition,
    candidate_spec: AsrCandidateSpec | None = None,
    candidate_artifact_check: CandidateArtifactCheck | None = None,
    key_terms: Sequence[str] = (),
    baseline_perf: Mapping[str, Any] | None = None,
    candidate_perf: Mapping[str, Any] | None = None,
) -> ComparisonReport:
    """同一 PCM・分割・時刻補正・話者構成・端末条件で FP16 基準と代替候補を比較する。

    同名別量子化・未対応レイヤー・実行デバイス差・メモリ不足・条件不一致では
    ``uncomparable`` / ``unexecuted`` を返し、異条件の順位付けを一切行わない。
    """
    base_cid = str(baseline_result.auxiliary.get("candidate_id", BASELINE_CANDIDATE_ID))
    base_digest = str(baseline_result.auxiliary.get("config_digest", ""))
    cand_cid = (
        candidate_spec.candidate_id
        if candidate_spec is not None
        else str(candidate_result.auxiliary.get("candidate_id", "")) if candidate_result is not None else ""
    )
    cand_digest = (
        candidate_spec.config_digest()
        if candidate_spec is not None
        else str(candidate_result.auxiliary.get("config_digest", "")) if candidate_result is not None else ""
    )
    blocks = candidate_spec.blocks_baseline_acceptance if candidate_spec is not None else False

    def _non_comparable(status: str, reason: str) -> ComparisonReport:
        return ComparisonReport(
            comparable=False,
            status=status,
            reason=reason,
            baseline_candidate_id=base_cid,
            candidate_id=cand_cid,
            baseline_config_digest=base_digest,
            candidate_config_digest=cand_digest,
            ranking=None,
            recommended_for_production=False,
            auto_apply=False,
            diffs={},
            performance={},
            blocks_baseline_acceptance=blocks,
        )

    if candidate_spec is not None and not candidate_spec.supported:
        return _non_comparable("unexecuted", candidate_spec.unsupported_reason or "unsupported_runtime_deferred")

    if candidate_artifact_check is not None and not candidate_artifact_check.ok:
        st = "uncomparable" if candidate_artifact_check.status == "uncomparable" else "unexecuted"
        return _non_comparable(st, candidate_artifact_check.reason or "condition_mismatch")

    if candidate_result is None:
        return _non_comparable("unexecuted", "unapproved_or_unstaged")

    # 条件一致チェック（PCM・分割・時刻補正・話者構成・OS/アーキテクチャ・常駐前後）。
    if baseline_condition != candidate_condition:
        return _non_comparable("uncomparable", "condition_mismatch")

    # 実入力・実結果の指紋、候補 ID・構成指紋、常駐状態の整合を照合する。
    base_pcm = baseline_result.auxiliary.get("pcm_sha256")
    cand_pcm = candidate_result.auxiliary.get("pcm_sha256")
    if (
        not base_pcm
        or not cand_pcm
        or base_pcm != baseline_condition.pcm_sha256
        or cand_pcm != candidate_condition.pcm_sha256
        or base_pcm != cand_pcm
    ):
        return _non_comparable("uncomparable", "condition_mismatch")
    # 2 つの条件は上で一致を確かめたので、両方の結果を同じ分割の指紋と照合する。
    expected_plan = baseline_condition.chunk_plan_digest
    if type(expected_plan) is not str or not _SHA256_RE.fullmatch(expected_plan):
        return _non_comparable("uncomparable", "condition_mismatch")
    if any(result.auxiliary.get("chunk_plan_digest") != expected_plan for result in (baseline_result, candidate_result)):
        return _non_comparable("uncomparable", "condition_mismatch")

    base_residency = baseline_result.auxiliary.get("residency_state")
    cand_residency = candidate_result.auxiliary.get("residency_state")
    if (
        base_residency != baseline_condition.residency_state
        or cand_residency != candidate_condition.residency_state
    ):
        return _non_comparable("uncomparable", "condition_mismatch")

    if candidate_spec is not None:
        res_cid = str(candidate_result.auxiliary.get("candidate_id", ""))
        res_digest = str(candidate_result.auxiliary.get("config_digest", ""))
        if res_cid != candidate_spec.candidate_id or res_digest != candidate_spec.config_digest():
            return _non_comparable("uncomparable", "condition_mismatch")

    # 実行デバイス実績の一致確認（未確認やデバイス差での比較を禁止する）。
    base_dev = baseline_result.auxiliary.get("actual_device", "unverified")
    cand_dev = candidate_result.auxiliary.get("actual_device", "unverified")
    base_dev_ok = baseline_result.auxiliary.get("device_verified") is True
    cand_dev_ok = candidate_result.auxiliary.get("device_verified") is True
    if not base_dev_ok or not cand_dev_ok or base_dev == "unverified" or cand_dev == "unverified":
        return _non_comparable("uncomparable", "device_unverified")
    if base_dev != cand_dev:
        return _non_comparable("uncomparable", "device_mismatch")

    # 重要語・否定・数値・原音位置の差分を記録する。
    base_feats = _extract_feature_sets(baseline_result.segments, key_terms=key_terms)
    cand_feats = _extract_feature_sets(candidate_result.segments, key_terms=key_terms)
    pos_diff = _sample_position_diff(baseline_result.segments, candidate_result.segments)

    def _perf_summary(raw: Mapping[str, Any] | None, res: AsrRunResult) -> dict[str, Any]:
        src = raw or {}
        return {
            "load_ms": src.get("load_ms"),
            "peak_memory_bytes": src.get("peak_memory_bytes"),
            "normal_task_delay_ms": src.get("normal_task_delay_ms"),
            "elapsed_ms": res.auxiliary.get("elapsed_ms"),
            "residency_state": res.auxiliary.get("residency_state", "unmeasured"),
            "actual_device": res.auxiliary.get("actual_device", "unverified"),
        }

    return ComparisonReport(
        comparable=True,
        status="comparable",
        reason="",
        baseline_candidate_id=base_cid,
        candidate_id=cand_cid,
        baseline_config_digest=base_digest,
        candidate_config_digest=cand_digest,
        ranking=None,
        recommended_for_production=False,
        auto_apply=False,
        diffs={
            "key_terms": {
                "baseline": base_feats["key_terms"],
                "candidate": cand_feats["key_terms"],
                "missing_in_candidate": sorted(set(base_feats["key_terms"]) - set(cand_feats["key_terms"])),
                "added_in_candidate": sorted(set(cand_feats["key_terms"]) - set(base_feats["key_terms"])),
            },
            "negations": {
                "baseline": base_feats["negations"],
                "candidate": cand_feats["negations"],
                "changed": base_feats["negations"] != cand_feats["negations"],
            },
            "numbers": {
                "baseline": base_feats["numbers"],
                "candidate": cand_feats["numbers"],
                "changed": base_feats["numbers"] != cand_feats["numbers"],
            },
            "original_sample_positions": pos_diff,
        },
        performance={
            "baseline": _perf_summary(baseline_perf, baseline_result),
            "candidate": _perf_summary(candidate_perf, candidate_result),
        },
        blocks_baseline_acceptance=blocks,
    )


def list_asr_candidates(
    root: Path | str | None = None,
    *,
    extra_specs: Mapping[str, AsrCandidateSpec] | None = None,
    running_digest: str | None = None,
    macos_version: str | None = None,
    arch: str | None = None,
) -> list[dict[str, Any]]:
    """画面の固定リスト変更を不要にする自己記述 ASR 候補一覧を返す。

    - 組み込み候補（FP16 基準 / 8bit 代替 / 0.6B 軽量対照 / 未対応候補）に加え、
      追加登録された ``extra_specs``・台帳上の v2 候補・旧 v1 ASR を統一形式で返す。
    - 実測前に本番推奨（``recommended_for_production``）や自動適用（``auto_apply``）は立てない。
    - ローカルファイルパスは一切含めない。
    """
    mac_ver = (_platform.mac_ver()[0] or "15.0") if macos_version is None else macos_version
    cpu_arch = (_platform.machine() or "arm64") if arch is None else arch

    all_specs: dict[str, AsrCandidateSpec] = dict(ASR_CANDIDATE_SPECS)
    if extra_specs:
        all_specs.update(extra_specs)

    items: list[dict[str, Any]] = []
    seen_digests: set[str] = set()

    for spec in all_specs.values():
        digest = spec.config_digest()
        seen_digests.add(digest)
        reasons: list[str] = []
        if not spec.supported:
            status = "unsupported"
            if spec.unsupported_reason:
                reasons.append(spec.unsupported_reason)
        else:
            check = verify_candidate_artifacts(spec, macos_version=mac_ver, arch=cpu_arch)
            if not check.ok:
                status = check.status
                if check.reason:
                    reasons.append(check.reason)
            else:
                status = "unverified"
                reasons.append("artifacts_not_staged")
        items.append(
            spec.public(
                status=status,
                reasons=reasons,
                matches_running=bool(running_digest and running_digest == digest),
            )
        )

    if root is not None:
        root_path = Path(root)
        # 既存の v1 ASR が配置されていれば、旧 ASR を残したまま候補として参照可能にする。
        try:
            v1_manifest = audio_registry.load_v1_manifest(root_path)
        except ValueError:
            v1_manifest = None
        if v1_manifest is not None:
            v1_digest = payload_hash({"v1_manifest": v1_manifest, "protocol": legacy_engine.Protocol.digest()})
            v1_approved = legacy_engine.approved(root_path) is not None
            items.append({
                "candidate_id": "legacy_v1_asr",
                "display_name": "現行 v1 音声認識（旧 ASR 互換）",
                "role": "legacy_v1",
                "supported": True,
                "claimed_supported": True,
                "status": "available" if v1_approved else "unapproved",
                "reasons": [] if v1_approved else ["unapproved_or_unstaged"],
                "runtime": "legacy_v1_sandbox",
                "model_family": "legacy_v1",
                "parameter_scale": "unspecified",
                "quantization": "unspecified",
                "weight_revision": "v1",
                "dictionary_version": "none",
                "language": FIXED_LANGUAGE,
                "weight_filename": "model",
                "config_digest": v1_digest,
                "is_baseline": False,
                "recommended_for_production": False,
                "auto_apply": False,
                "measured": v1_approved,
                "external_benchmark_not_mlx_measured": True,
                "published_memory_is_asr_only": False,
                "m4_16gb_production_guaranteed": False,
                "estimated_memory_bytes": 0,
                "blocks_baseline_acceptance": False,
                "matches_running": bool(running_digest and running_digest == v1_digest),
                "license_terms": {"license_name": "local_preinstalled", "local_only": True, "auto_download_forbidden": True},
                "requirements": {"min_macos_major": 14, "required_arch": ["arm64"], "network_required": False},
                "notes": "旧 v1 ASR 経路を保持する互換候補。",
            })

        # v2 構成台帳に追加登録された候補も固定リスト変更なしで取り込む。
        inspection = audio_registry.discover(
            root_path,
            running_digest=running_digest,
            macos_version=mac_ver,
            arch=cpu_arch,
        )
        for cand in inspection.candidates:
            if not cand.config_digest or cand.config_digest in seen_digests:
                continue
            seen_digests.add(cand.config_digest)
            items.append({
                "candidate_id": cand.candidate_id,
                "display_name": cand.display_name or cand.candidate_id,
                "role": "registered",
                "supported": True,
                "claimed_supported": True,
                "status": cand.status,
                "reasons": list(cand.reasons),
                "runtime": str(cand.asr.get("method", "")),
                "model_family": str(cand.asr.get("method", "")),
                "parameter_scale": "unspecified",
                "quantization": str(cand.asr.get("quantization", "")),
                "weight_revision": cand.generation_id,
                "dictionary_version": str(cand.aligner.get("dictionary", "none")),
                "language": FIXED_LANGUAGE,
                "weight_filename": cand.artifacts[0].relpath if cand.artifacts else "",
                "config_digest": cand.config_digest,
                "is_baseline": False,
                "recommended_for_production": False,
                "auto_apply": False,
                "measured": False,
                "external_benchmark_not_mlx_measured": True,
                "published_memory_is_asr_only": True,
                "m4_16gb_production_guaranteed": False,
                "estimated_memory_bytes": cand.required_bytes,
                "blocks_baseline_acceptance": False,
                "matches_running": cand.matches_running,
                "license_terms": dict(cand.license_terms),
                "requirements": {"compatibility": dict(cand.compatibility), "network_required": False},
                "notes": "v2 構成台帳から動的取得された候補。",
            })

    return items
