"""M4 16GB 実機受入の記録様式・判定表・証跡検証器（VA28 / #1687）。

本モジュールは評価・受入証跡の検証専用であり、単体で本番承認や配備を行わない
（``APPROVAL_ELIGIBLE = False``、``AUTO_DEPLOY_ALLOWED = False``）。
また、ローカル LLM 受入（``#1330``）の結果を訪問録音・音声処理の合格とみなさない
（``LLM_ACCEPTANCE_COUNTS_FOR_AUDIO = False``）。

設計原則:
1. 音声入力は機械合成音声のみ（``voice_source == "synthetic_tts_only"``）を許可し、
   実患者・実職員・匿名化実音声を拒否する。
2. 未実測のまま ``#1427`` 受入を合格扱いにせず、``acceptance_status_1427 = "incomplete"``
   を維持する。未実測値（``None``）を 0 に丸めない。
3. 同一 PCM（``pcm_sha256``）での 5 構成比較（基準・分離なし・pyannote MPS・
   FluidAudio 2設定）、負荷 3 条件（通常業務単独・音声単独・同居）、実際の計算デバイス
   （``actual_device``）を分離して検証し、条件混在を拒否する。
4. 暫定目標（30分音声 450 秒以内、全音声工程ピーク 6GB 以内）と、重要発言の誤帰属・
   薬剤量・否定の必須例および分母定義を検証する。必須例の重大誤り・欠測・復帰不明が
   1件でもあれば採用保留（``decision = "hold"``）とする。
5. 推奨（``recommended``）と本番承認（``owner_manual``）の混同、期限切れ、途中失敗、
   条件不一致を検出する。検査不能時は未実施記録のみを返し、本番を自動停止しない
   （``AUTO_STOP_PRODUCTION_ON_CHECK_ERROR = False``）。
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import time
from typing import Any

SCHEMA_VERSION = 1

# 承認・配備・安全境界の不変定数
APPROVAL_ELIGIBLE = False
AUTO_DEPLOY_ALLOWED = False
AUTO_STOP_PRODUCTION_ON_CHECK_ERROR = False
LLM_ACCEPTANCE_ISSUE = "#1330"
AUDIO_ACCEPTANCE_ISSUE = "#1427"
TRACKING_ISSUE = "#1687"
LLM_ACCEPTANCE_COUNTS_FOR_AUDIO = False
RECOMMENDATION_IS_NOT_APPROVAL = True

# 音声ソースの厳格制限
REQUIRED_VOICE_SOURCE = "synthetic_tts_only"
FORBIDDEN_VOICE_SOURCES = frozenset({
    "real_patient",
    "real_staff",
    "human_recording",
    "anonymized_real",
    "live_visit",
    "mixed",
})

# 暫定目標と反復回数
PROVISIONAL_30M_MAX_SECONDS = 450.0
PROVISIONAL_PEAK_MEMORY_GB = 6.0
MIN_WARM_REPEATS = 3
DEFAULT_MAX_AGE_DAYS = 30
MAX_ACCEPTANCE_FILE_BYTES = 2 * 1024 * 1024

# ステータス・判定定数
STATUS_INCOMPLETE = "incomplete"
STATUS_HOLD = "hold"
STATUS_CANDIDATE_READY = "candidate_ready"
STATUS_NOT_EXECUTED = "not_executed"

DECISION_INCOMPLETE = "incomplete"
DECISION_HOLD = "hold"
DECISION_REVIEW_READY = "review_ready"

# 必須試験項目チェックリスト
REQUIRED_DURATION_CHECKS = (
    "duration_1_to_5_min",
    "duration_30_min",
    "duration_60_min",
)
REQUIRED_OPERATIONAL_CHECKS = (
    "consent_revocation",
    "iphone_screen_off",
    "iphone_app_switch",
    "iphone_network_drop",
    "pause_10s",
    "disconnect_15s",
    "resume_new_segment",
)
REQUIRED_FIELD_CHECKS = REQUIRED_DURATION_CHECKS + REQUIRED_OPERATIONAL_CHECKS

# 同一 PCM 比較構成・負荷条件・実際の計算デバイス
REQUIRED_CANDIDATE_PROFILES = (
    "baseline",
    "diarization_none",
    "pyannote_mps",
    "fluidaudio_standard",
    "fluidaudio_short_turn",
)
REQUIRED_LOAD_CONDITIONS = (
    "normal_ops_only",
    "audio_only",
    "coexistence",
)
VALID_ACTUAL_DEVICES = frozenset({
    "cpu",
    "mps",
    "ane",
    "metal",
    "coreml_ane",
    "coreml_gpu",
    "coreml_cpu",
})
VALID_MEMORY_PRESSURE_LEVELS = frozenset({
    "normal",
    "warn",
    "warning",
    "critical",
})

# 重要発言の必須例カテゴリ
CRITICAL_EXAMPLE_CATEGORIES = (
    "speaker_misattribution",
    "drug_dosage",
    "negation",
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:/ -]{0,63}$")


def _is_finite_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _is_nonneg_number(value: Any) -> bool:
    return _is_finite_number(value) and value >= 0


def _is_nonneg_int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _text_or_none(value: Any) -> str | None:
    """文字列だけを通す。配列などの不正な型は、値が無いときと同じ検査へ回す。"""
    return value if isinstance(value, str) else None


def _is_sha256(value: Any) -> bool:
    return type(value) is str and bool(_SHA256_RE.fullmatch(value))


def _parse_timestamp(value: Any) -> float | None:
    """epoch 数値または ISO8601 時刻文字列を POSIX 秒へ変換する。不正は None。"""
    if type(value) in (int, float) and math.isfinite(value) and value > 0:
        return float(value)
    if type(value) is str and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if dt.tzinfo is None:
            return None
        ts = dt.timestamp()
        return ts if math.isfinite(ts) and ts > 0 else None
    return None


def _stable_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_condition_key(
    *,
    pcm_sha256: str,
    load_condition: str,
    actual_device: str,
    hardware_model: str,
    os_version: str,
    memory_gb: int | float,
) -> str:
    """比較軸と固定条件（実際の計算デバイスを含む）の条件キーを算出する。"""
    return _stable_hash({
        "pcm_sha256": pcm_sha256,
        "load_condition": load_condition,
        "actual_device": actual_device,
        "hardware_model": hardware_model,
        "os_version": os_version,
        "memory_gb": memory_gb,
    })


def build_blank_acceptance_record(
    *,
    target_hardware: str = "Mac M4 16GB",
    memory_gb: int = 16,
    os_version: str | None = None,
) -> dict[str, Any]:
    """実測値・承認をすべて空欄/未実測とした M4 16GB 実機受入の記録様式を返す。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "tracking_issue": TRACKING_ISSUE,
        "audio_acceptance_issue": AUDIO_ACCEPTANCE_ISSUE,
        "llm_acceptance_issue": LLM_ACCEPTANCE_ISSUE,
        "llm_1330_counts_for_audio": LLM_ACCEPTANCE_COUNTS_FOR_AUDIO,
        "llm_1330_reused": False,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval_granted": False,
        "recommended_candidate": None,
        "selected_candidate": None,
        "voice_source": REQUIRED_VOICE_SOURCE,
        "measured": False,
        "measured_at": None,
        "max_age_days": DEFAULT_MAX_AGE_DAYS,
        "environment": {
            "hardware_model": target_hardware,
            "memory_gb": memory_gb,
            "os_version": os_version,
            "arch": "arm64",
        },
        "pcm_sha256": None,
        "provisional_targets": {
            "max_30m_seconds": PROVISIONAL_30M_MAX_SECONDS,
            "max_peak_memory_gb": PROVISIONAL_PEAK_MEMORY_GB,
        },
        "field_checks": {
            name: {
                "status": STATUS_INCOMPLETE,
                "measured": False,
                "notes_code": None,
            }
            for name in REQUIRED_FIELD_CHECKS
        },
        "measurements": [],
        "critical_examples": {
            "denominator_definition": None,
            "categories": {
                category: {
                    "total_examples": None,
                    "evaluated_examples": None,
                    "critical_errors": None,
                    "missing_count": None,
                }
                for category in CRITICAL_EXAMPLE_CATEGORIES
            },
        },
    }


def _check_recommendation_approval_confusion(record: dict[str, Any], reasons: set[str]) -> None:
    """推奨や比較完了を本番承認・自動配備と混同した入力を検出する。"""
    if record.get("approval_eligible") is True:
        reasons.add("recommendation_approval_confusion")
    if record.get("approval_granted") is True or record.get("approved") is True:
        reasons.add("recommendation_approval_confusion")
    if record.get("auto_deploy") is True:
        reasons.add("recommendation_approval_confusion")
    raw_approval = record.get("approval")
    if isinstance(raw_approval, str) and raw_approval.strip():
        reasons.add("recommendation_approval_confusion")
    if record.get("recommended_equals_approved") is True:
        reasons.add("recommendation_approval_confusion")


def _check_llm_1330_boundary(record: dict[str, Any], reasons: set[str]) -> None:
    """#1330 LLM 受入を音声受入の合格へ流用する試みを検出する。"""
    if record.get("llm_1330_counts_for_audio") is True:
        reasons.add("llm_1330_not_audio_acceptance")
    if record.get("llm_1330_reused") is True:
        reasons.add("llm_1330_not_audio_acceptance")
    origin = record.get("evidence_origin")
    if isinstance(origin, str) and origin.strip().lower() in {"llm_1330", "#1330", "llm_acceptance"}:
        reasons.add("llm_1330_not_audio_acceptance")


def _validate_field_checks(
    raw_checks: Any,
    reasons: set[str],
) -> tuple[dict[str, dict[str, Any]], bool, bool]:
    """必須試験項目 10 項目を検証し、(要約, 欠測/未実測あり, 途中失敗あり) を返す。"""
    summary: dict[str, dict[str, Any]] = {}
    has_unmeasured = False
    has_failure = False
    if not isinstance(raw_checks, dict):
        reasons.add("field_checks_missing")
        for name in REQUIRED_FIELD_CHECKS:
            summary[name] = {"status": STATUS_INCOMPLETE, "measured": False}
        return summary, True, False

    for name in REQUIRED_FIELD_CHECKS:
        item = raw_checks.get(name)
        if not isinstance(item, dict):
            summary[name] = {"status": STATUS_INCOMPLETE, "measured": False}
            has_unmeasured = True
            reasons.add(f"missing_check:{name}")
            continue
        status = item.get("status")
        measured = item.get("measured") is True
        summary[name] = {
            "status": status if isinstance(status, str) else STATUS_INCOMPLETE,
            "measured": measured,
        }
        if status == "failed":
            has_failure = True
            reasons.add("midrun_failure")
            reasons.add(f"failed_check:{name}")
        elif status != "passed" or not measured:
            has_unmeasured = True
            reasons.add(f"unmeasured_check:{name}")
    return summary, has_unmeasured, has_failure


def _validate_critical_examples(
    raw_critical: Any,
    reasons: set[str],
) -> tuple[dict[str, Any], bool, bool]:
    """重要発言の誤帰属・薬剤量・否定の必須例と分母定義を検証する。"""
    summary: dict[str, Any] = {
        "denominator_definition_present": False,
        "categories": {},
    }
    has_unmeasured = False
    has_hold_trigger = False
    if not isinstance(raw_critical, dict):
        reasons.add("critical_examples_missing")
        return summary, True, True

    denom = raw_critical.get("denominator_definition")
    if isinstance(denom, str) and denom.strip():
        summary["denominator_definition_present"] = True
    else:
        reasons.add("denominator_definition_missing")
        has_hold_trigger = True

    cats = raw_critical.get("categories")
    if not isinstance(cats, dict):
        reasons.add("critical_examples_missing")
        return summary, True, True

    for category in CRITICAL_EXAMPLE_CATEGORIES:
        entry = cats.get(category)
        if not isinstance(entry, dict):
            summary["categories"][category] = {"status": STATUS_INCOMPLETE}
            reasons.add(f"critical_category_missing:{category}")
            has_unmeasured = True
            has_hold_trigger = True
            continue
        total = entry.get("total_examples")
        evaluated = entry.get("evaluated_examples")
        errors = entry.get("critical_errors")
        missing = entry.get("missing_count")
        if any(v is None for v in (total, evaluated, errors, missing)):
            summary["categories"][category] = {
                "status": STATUS_INCOMPLETE,
                "total_examples": total,
                "evaluated_examples": evaluated,
                "critical_errors": errors,
                "missing_count": missing,
            }
            reasons.add("critical_example_missing")
            has_unmeasured = True
            has_hold_trigger = True
            continue
        if (
            not (_is_nonneg_int(total) and total > 0)
            or not _is_nonneg_int(evaluated)
            or not _is_nonneg_int(errors)
            or not _is_nonneg_int(missing)
        ):
            summary["categories"][category] = {"status": "invalid"}
            reasons.add("denominator_mismatch")
            has_hold_trigger = True
            continue
        if evaluated + missing != total or errors > evaluated:
            summary["categories"][category] = {
                "status": "invalid",
                "total_examples": total,
                "evaluated_examples": evaluated,
                "critical_errors": errors,
                "missing_count": missing,
            }
            reasons.add("denominator_mismatch")
            has_hold_trigger = True
            continue
        cat_status = "passed"
        if missing > 0 or evaluated < total:
            cat_status = STATUS_HOLD
            reasons.add("critical_example_missing")
            has_hold_trigger = True
        if errors > 0:
            cat_status = STATUS_HOLD
            reasons.add("critical_example_error")
            has_hold_trigger = True
        summary["categories"][category] = {
            "status": cat_status,
            "total_examples": total,
            "evaluated_examples": evaluated,
            "critical_errors": errors,
            "missing_count": missing,
            "error_rate": errors / total,
        }
    return summary, has_unmeasured, has_hold_trigger


def _validate_measurements(
    record: dict[str, Any],
    env: dict[str, Any],
    reasons: set[str],
) -> tuple[list[dict[str, Any]], bool, bool]:
    """同一 PCM・5 構成・3 負荷条件・actual_device 分離と統計値・暫定目標を検証する。"""
    raw_items = record.get("measurements")
    if not isinstance(raw_items, list) or not raw_items:
        reasons.add("unmeasured")
        return [], True, False

    header_pcm = record.get("pcm_sha256")
    header_hw = env.get("hardware_model")
    header_os = env.get("os_version")
    header_mem = env.get("memory_gb")

    seen_pcms: set[str] = set()
    if _is_sha256(header_pcm):
        seen_pcms.add(header_pcm)

    matrix: list[dict[str, Any]] = []
    pair_devices: dict[tuple[str, str], set[str]] = {}
    covered_audio_pairs: set[tuple[str, str]] = set()
    has_normal_ops_only = False
    has_unmeasured = False
    has_hold_trigger = False

    selected_candidate = record.get("selected_candidate")
    selected_30m_ok: bool | None = None
    exceeded_profiles: set[str] = set()  # 音声単独・同居のどちらかで暫定目標を超えた候補

    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            reasons.add("measurement_malformed")
            has_hold_trigger = True
            continue

        profile = item.get("candidate_profile")
        load_cond = item.get("load_condition")
        actual_device = _text_or_none(item.get("actual_device"))
        requested_device = item.get("requested_device")
        item_status = item.get("status", "completed")
        item_measured = item.get("measured") is True
        duration_minutes = item.get("duration_minutes", 30)

        if load_cond not in REQUIRED_LOAD_CONDITIONS:
            reasons.add("condition_mismatch")
            has_hold_trigger = True
            continue

        if load_cond == "normal_ops_only":
            if profile not in (None, "", "baseline", "normal_ops"):
                reasons.add("condition_mismatch")
                has_hold_trigger = True
                continue
            profile_norm = "normal_ops" if profile in (None, "", "normal_ops") else str(profile)
        else:
            if profile not in REQUIRED_CANDIDATE_PROFILES:
                reasons.add("condition_mismatch")
                has_hold_trigger = True
                continue
            profile_norm = str(profile)

        # 環境条件一致チェック（明示された項目がヘッダと食い違えば条件不一致）
        if item.get("hardware_model") is not None and item.get("hardware_model") != header_hw:
            reasons.add("condition_mismatch")
            has_hold_trigger = True
        if item.get("os_version") is not None and header_os is not None and item.get("os_version") != header_os:
            reasons.add("condition_mismatch")
            has_hold_trigger = True
        if item.get("memory_gb") is not None and item.get("memory_gb") != header_mem:
            reasons.add("condition_mismatch")
            has_hold_trigger = True

        # 実際の計算デバイス分離チェック
        if actual_device not in VALID_ACTUAL_DEVICES:
            reasons.add("actual_device_missing_or_invalid")
            has_hold_trigger = True
        else:
            pair_key = (profile_norm, load_cond)
            pair_devices.setdefault(pair_key, set()).add(actual_device)
            if len(pair_devices[pair_key]) > 1:
                reasons.add("actual_device_mixed")
                reasons.add("condition_mismatch")
                has_hold_trigger = True
            if (
                requested_device is not None
                and requested_device != actual_device
                and item.get("device_fallback_recorded") is not True
            ):
                reasons.add("actual_device_mismatch")
                has_hold_trigger = True

        # 同一 PCM 検証（音声を使う条件では必須）
        item_pcm = item.get("pcm_sha256")
        if load_cond != "normal_ops_only":
            if not _is_sha256(item_pcm):
                reasons.add("pcm_missing_or_invalid")
                has_hold_trigger = True
            else:
                seen_pcms.add(item_pcm)
                if len(seen_pcms) > 1:
                    reasons.add("pcm_mismatch")
                    reasons.add("condition_mismatch")
                    has_hold_trigger = True

        # 完了した測定だけを比較に使う。中止・実行中・不明な状態も失敗と同じく保留にする。
        if item_status != "completed":
            reasons.add("midrun_failure")
            has_hold_trigger = True

        if not item_measured:
            has_unmeasured = True
            reasons.add("unmeasured")

        # 必須統計項目: 初回・反復3回・最大・メモリ圧・swap差・最古待ち・復帰時刻
        cold = item.get("cold_seconds")
        warm = item.get("warm_seconds")
        max_sec = item.get("max_seconds")
        peak_mem = item.get("peak_memory_gb")
        pressure = _text_or_none(item.get("memory_pressure_level"))
        swap_delta = item.get("swap_delta_mb")
        oldest_wait = item.get("oldest_queue_wait_seconds")
        recovered_at_ts = _parse_timestamp(item.get("recovered_at"))
        recovery_verified = item.get("recovery_verified") is True

        warm_valid = (
            isinstance(warm, list)
            and len(warm) >= MIN_WARM_REPEATS
            and all(_is_nonneg_number(v) for v in warm)
        )
        if not warm_valid:
            reasons.add("warm_repeats_insufficient")
            has_hold_trigger = True

        if not _is_nonneg_number(cold):
            reasons.add("missing_measurement")
            has_hold_trigger = True
        if not _is_nonneg_number(max_sec):
            reasons.add("missing_measurement")
            has_hold_trigger = True
        elif _is_nonneg_number(cold) and warm_valid:
            observed_max = max([float(cold), *(float(v) for v in warm)])
            if float(max_sec) + 1e-6 < observed_max:
                reasons.add("max_seconds_inconsistent")
                has_hold_trigger = True

        if not _is_nonneg_number(peak_mem):
            reasons.add("missing_measurement")
            has_hold_trigger = True
        if pressure not in VALID_MEMORY_PRESSURE_LEVELS:
            reasons.add("memory_pressure_missing_or_invalid")
            has_hold_trigger = True
        if not _is_finite_number(swap_delta):
            reasons.add("swap_delta_missing")
            has_hold_trigger = True
        if not _is_nonneg_number(oldest_wait):
            reasons.add("oldest_queue_wait_missing")
            has_hold_trigger = True

        if recovered_at_ts is None or not recovery_verified:
            reasons.add("recovery_unknown")
            has_hold_trigger = True

        warm_median = statistics.median([float(v) for v in warm]) if warm_valid else None
        is_30m = duration_minutes == 30 and load_cond != "normal_ops_only"
        meets_30m = (
            (_is_nonneg_number(max_sec) and float(max_sec) <= PROVISIONAL_30M_MAX_SECONDS)
            if is_30m
            else None
        )
        meets_mem = (
            (_is_nonneg_number(peak_mem) and float(peak_mem) <= PROVISIONAL_PEAK_MEMORY_GB)
            if load_cond != "normal_ops_only"
            else None
        )

        # 選択候補（または構成全体）の暫定目標判定（30分測定のみ比較完了として計上）
        if load_cond != "normal_ops_only":
            if is_30m:
                covered_audio_pairs.add((profile_norm, load_cond))
            if selected_candidate == profile_norm:
                if meets_30m is False:
                    reasons.add("provisional_30m_time_exceeded")
                    has_hold_trigger = True
                    selected_30m_ok = False
                elif meets_30m is True and selected_30m_ok is None:
                    selected_30m_ok = True
                if meets_mem is False:
                    reasons.add("provisional_peak_memory_exceeded")
                    has_hold_trigger = True
            if meets_30m is False or meets_mem is False:
                exceeded_profiles.add(profile_norm)
        else:
            has_normal_ops_only = True

        cond_key = (
            build_condition_key(
                pcm_sha256=str(item_pcm or "none"),
                load_condition=load_cond,
                actual_device=str(actual_device or "unknown"),
                hardware_model=str(header_hw or ""),
                os_version=str(header_os or ""),
                memory_gb=header_mem if _is_finite_number(header_mem) else 0,
            )
            if actual_device in VALID_ACTUAL_DEVICES
            else None
        )

        matrix.append({
            "index": idx,
            "candidate_profile": profile_norm,
            "load_condition": load_cond,
            "actual_device": actual_device if actual_device in VALID_ACTUAL_DEVICES else None,
            "requested_device": requested_device if isinstance(requested_device, str) else None,
            "condition_key": cond_key,
            "measured": item_measured,
            "status": item_status if isinstance(item_status, str) else "unknown",
            "cold_seconds": float(cold) if _is_nonneg_number(cold) else None,
            "warm_median_seconds": warm_median,
            "warm_count": len(warm) if isinstance(warm, list) else 0,
            "max_seconds": float(max_sec) if _is_nonneg_number(max_sec) else None,
            "peak_memory_gb": float(peak_mem) if _is_nonneg_number(peak_mem) else None,
            "memory_pressure_level": pressure if pressure in VALID_MEMORY_PRESSURE_LEVELS else None,
            "swap_delta_mb": float(swap_delta) if _is_finite_number(swap_delta) else None,
            "oldest_queue_wait_seconds": float(oldest_wait) if _is_nonneg_number(oldest_wait) else None,
            "recovery_verified": recovered_at_ts is not None and recovery_verified,
            "meets_30m_target": meets_30m,
            "meets_memory_target": meets_mem,
        })

    # 必須マトリクス網羅確認（通常業務単独 + 5 構成 x 音声単独/同居）
    if not has_normal_ops_only:
        reasons.add("missing_load_condition:normal_ops_only")
        has_unmeasured = True

    for profile in REQUIRED_CANDIDATE_PROFILES:
        for load_cond in ("audio_only", "coexistence"):
            if (profile, load_cond) not in covered_audio_pairs:
                reasons.add(f"missing_comparison:{profile}:{load_cond}")
                has_unmeasured = True

    # 選択候補が無いときも、選択候補と同じ基準で見る。測った全候補がどれかの負荷で目標を超えていれば保留。
    # 片方の負荷を測っていない候補は、上の missing_comparison で未測定になる。
    if selected_candidate is None and covered_audio_pairs and {p for p, _ in covered_audio_pairs} <= exceeded_profiles:
        reasons.add("provisional_targets_unmet")
        has_hold_trigger = True

    # 選択候補が指定されているのに比較結果に無ければ条件不一致
    if selected_candidate is not None:
        if selected_candidate not in REQUIRED_CANDIDATE_PROFILES:
            reasons.add("condition_mismatch")
            has_hold_trigger = True
        elif (selected_candidate, "coexistence") not in covered_audio_pairs:
            reasons.add("selected_candidate_unmeasured")
            has_unmeasured = True

    return matrix, has_unmeasured, has_hold_trigger


def evaluate_acceptance_record(
    record: Any,
    *,
    now: float | None = None,
    max_age_days: int | None = None,
) -> dict[str, Any]:
    """M4 16GB 実機受入記録を検証し、#1427 受入ステータスと採用判定を返す。

    単体で本番承認（``approval_granted``）や配備を許可することはない。
    """
    reasons: set[str] = set()
    now_ts = time.time() if now is None else float(now)

    if not isinstance(record, dict):
        return record_unexecutable_check("record_malformed", now=now_ts)

    _check_llm_1330_boundary(record, reasons)
    _check_recommendation_approval_confusion(record, reasons)

    # 機械合成音声のみ必須
    voice_source = record.get("voice_source")
    if voice_source != REQUIRED_VOICE_SOURCE:
        reasons.add("non_synthetic_voice_rejected")

    # 環境メタ確認（VA28 は M4 / 16GB 実機受入を前提とする）
    raw_env = record.get("environment")
    env = raw_env if isinstance(raw_env, dict) else {}
    hw_model = str(env.get("hardware_model") or "")
    mem_gb = env.get("memory_gb")
    if not hw_model or not env.get("os_version") or not _is_nonneg_number(mem_gb):
        reasons.add("environment_incomplete")
    else:
        if "m4" not in hw_model.casefold() or int(mem_gb) != 16:
            reasons.add("condition_mismatch_environment")

    # 計測フラグ・有効期限検証
    record_measured = record.get("measured") is True
    measured_at_ts = _parse_timestamp(record.get("measured_at"))
    effective_max_age = (
        max_age_days
        if max_age_days is not None
        else record.get("max_age_days", DEFAULT_MAX_AGE_DAYS)
    )
    if not (_is_nonneg_int(effective_max_age) and effective_max_age > 0):
        reasons.add("invalid_max_age_days")
        effective_max_age = DEFAULT_MAX_AGE_DAYS

    is_expired = False
    if not record_measured or measured_at_ts is None:
        reasons.add("unmeasured")
    else:
        if measured_at_ts > now_ts:
            reasons.add("invalid_timestamp")
        elif now_ts >= measured_at_ts + effective_max_age * 86400:
            reasons.add("expired")
            is_expired = True

    field_summary, checks_unmeasured, checks_failed = _validate_field_checks(
        record.get("field_checks"),
        reasons,
    )
    matrix, meas_unmeasured, meas_hold = _validate_measurements(record, env, reasons)
    critical_summary, crit_unmeasured, crit_hold = _validate_critical_examples(
        record.get("critical_examples"),
        reasons,
    )

    hard_hold_reasons = {
        "llm_1330_not_audio_acceptance",
        "recommendation_approval_confusion",
        "non_synthetic_voice_rejected",
        "condition_mismatch",
        "pcm_mismatch",
        "actual_device_mixed",
        "actual_device_mismatch",
        "midrun_failure",
        "expired",
        "invalid_timestamp",
        "recovery_unknown",
        "critical_example_error",
        "critical_example_missing",
        "denominator_mismatch",
        "provisional_30m_time_exceeded",
        "provisional_peak_memory_exceeded",
        "provisional_targets_unmet",
    }

    # 未実測テンプレートに違反が混ざっていない場合は incomplete、
    # 実測ありでの欠測・誤り・復帰不明、または禁止違反がある場合は hold。
    violation_reasons = {
        "llm_1330_not_audio_acceptance",
        "recommendation_approval_confusion",
        "non_synthetic_voice_rejected",
        "condition_mismatch",
        "pcm_mismatch",
        "actual_device_mixed",
        "actual_device_mismatch",
        "midrun_failure",
        "expired",
        "invalid_timestamp",
        "denominator_mismatch",
        "critical_example_error",
        "provisional_30m_time_exceeded",
        "provisional_peak_memory_exceeded",
        "provisional_targets_unmet",
    }
    has_violation = checks_failed or is_expired or bool(reasons & violation_reasons)
    has_hold = has_violation or (
        record_measured and (meas_hold or crit_hold or bool(reasons & hard_hold_reasons))
    )
    has_unmeasured = (
        not record_measured
        or measured_at_ts is None
        or checks_unmeasured
        or meas_unmeasured
        or crit_unmeasured
    )

    if has_hold:
        decision = DECISION_HOLD
        status_1427 = STATUS_INCOMPLETE if (not record_measured or measured_at_ts is None) else STATUS_HOLD
    elif has_unmeasured or reasons:
        decision = DECISION_INCOMPLETE
        status_1427 = STATUS_INCOMPLETE
    else:
        decision = DECISION_REVIEW_READY
        status_1427 = STATUS_CANDIDATE_READY

    return {
        "schema_version": SCHEMA_VERSION,
        "status": status_1427,
        "acceptance_status_1427": status_1427,
        "decision": decision,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval_granted": False,
        "auto_deploy_allowed": AUTO_DEPLOY_ALLOWED,
        "production_auto_stopped": False,
        "llm_1330_counts_for_audio": LLM_ACCEPTANCE_COUNTS_FOR_AUDIO,
        "recommendation_is_not_approval": RECOMMENDATION_IS_NOT_APPROVAL,
        "voice_source_valid": voice_source == REQUIRED_VOICE_SOURCE,
        "measured": record_measured and not has_unmeasured,
        "reasons": sorted(reasons),
        "provisional_targets": {
            "max_30m_seconds": PROVISIONAL_30M_MAX_SECONDS,
            "max_peak_memory_gb": PROVISIONAL_PEAK_MEMORY_GB,
        },
        "field_check_summary": field_summary,
        "candidate_matrix": matrix,
        "critical_example_summary": critical_summary,
    }


def record_unexecutable_check(
    reason: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """検査不能時の未実施記録を返す（本番を自動停止しない）。"""
    safe_reason = reason if isinstance(reason, str) and _TOKEN_RE.fullmatch(reason) else "check_unexecutable"
    ts = int(time.time() if now is None else now)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": STATUS_NOT_EXECUTED,
        "acceptance_status_1427": STATUS_INCOMPLETE,
        "decision": DECISION_INCOMPLETE,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval_granted": False,
        "auto_deploy_allowed": AUTO_DEPLOY_ALLOWED,
        "production_auto_stopped": AUTO_STOP_PRODUCTION_ON_CHECK_ERROR,
        "llm_1330_counts_for_audio": LLM_ACCEPTANCE_COUNTS_FOR_AUDIO,
        "recommendation_is_not_approval": RECOMMENDATION_IS_NOT_APPROVAL,
        "measured": False,
        "checked_at": ts,
        "reasons": sorted({safe_reason, "check_not_executed"}),
    }


def evaluate_acceptance_file(
    path: str | Path,
    *,
    now: float | None = None,
    max_age_days: int | None = None,
) -> dict[str, Any]:
    """受入記録 JSON ファイルを検証する。読取不能・破損時は未実施記録のみを返す。"""
    target = Path(path)
    try:
        if target.is_symlink():
            return record_unexecutable_check("symlink_rejected", now=now)
        raw = target.read_bytes()
    except FileNotFoundError:
        return record_unexecutable_check("record_file_missing", now=now)
    except OSError:
        return record_unexecutable_check("record_file_unreadable", now=now)

    if len(raw) > MAX_ACCEPTANCE_FILE_BYTES:
        return record_unexecutable_check("record_file_too_large", now=now)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return record_unexecutable_check("record_json_invalid", now=now)
    return evaluate_acceptance_record(data, now=now, max_age_days=max_age_days)
