"""VA28 (#1687): M4 16GB 実機受入の記録様式・判定表・証跡検証器を合成 fixture で網羅検証する。"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

import homecare_audio_acceptance as acc

NOW_TS = 1_760_000_000.0
SYNTH_PCM_SHA = hashlib.sha256(b"synthetic-tts-30m-pcm-fixture").hexdigest()
OTHER_PCM_SHA = hashlib.sha256(b"different-synthetic-pcm-fixture").hexdigest()
GIB = 1024**3
CONDITIONS = {
    "terminals": 2,
    "concurrent_speech_ratio": 0.5,
    "speaker_count": 3,
    "engine_version": "synthetic-engine-1",
    "send_interval_ms": 500,
    "speculative": False,
    "separation": "none",
    "admission": "admission_off",
    "llm_model": "synthetic-llm",
    "llm_quantization": "q4",
    "llm_context_tokens": 8192,
    "llm_occupied_slots": 1,
}


def _terminal() -> dict:
    return {"completed": True, "degraded": False, "deadline_exceeded": 0,
            "critical_misattributions": 0, "source_audio_gaps": 0}


def _make_measurement(
    candidate_profile: str,
    load_condition: str,
    *,
    actual_device: str = "mps",
    requested_device: str | None = None,
    pcm_sha256: str | None = SYNTH_PCM_SHA,
    cold_seconds: float = 210.0,
    warm_seconds: list[float] | None = None,
    max_seconds: float | None = None,
    peak_memory_gb: float = 4.2,
    max_pressure_level: int = 1,
    max_swap_delta_bytes: int = 12 * 1024**2,
    oldest_queue_wait_seconds: float = 1.5,
    recovered_at: float | None = NOW_TS - 120.0,
    recovery_verified: bool = True,
    measured: bool = True,
    status: str = "completed",
    duration_minutes: int = 30,
    **extra,
) -> dict:
    warm = [180.0, 185.0, 182.0] if warm_seconds is None else warm_seconds
    computed_max = (
        max([cold_seconds, *warm])
        if max_seconds is None and warm and all(isinstance(v, (int, float)) for v in warm)
        else max_seconds
    )
    entry = {
        "candidate_profile": candidate_profile,
        "load_condition": load_condition,
        "actual_device": actual_device,
        "requested_device": actual_device if requested_device is None else requested_device,
        "pcm_sha256": None if load_condition == "normal_ops_only" else pcm_sha256,
        "duration_minutes": duration_minutes,
        "measured": measured,
        "status": status,
        "cold_seconds": cold_seconds,
        "warm_seconds": warm,
        "max_seconds": computed_max,
        "peak_memory_gb": peak_memory_gb,
        "max_pressure_level": max_pressure_level,
        "min_headroom_bytes": 4 * GIB,
        "max_swap_delta_bytes": max_swap_delta_bytes,
        "resource_observation_failures": 0,
        "test_kind": "normal",
        "conditions": dict(CONDITIONS),
        "llm_generation_overlap_seconds": 40.0 if load_condition == "coexistence" else 0.0,
        "terminal_results": [_terminal(), _terminal()],
        "oldest_queue_wait_seconds": oldest_queue_wait_seconds,
        "recovered_at": recovered_at,
        "recovery_verified": recovery_verified,
        "hardware_model": "Mac M4 16GB",
        "os_version": "15.2",
        "memory_gb": 16,
    }
    entry.update(extra)
    return entry


def _make_complete_synthetic_record(**overrides) -> dict:
    """全必須項目と同一 PCM 比較マトリクスを満たす合成受入記録 fixture。"""
    device_by_profile = {
        "baseline": "cpu",
        "diarization_none": "metal",
        "pyannote_mps": "mps",
        "fluidaudio_standard": "coreml_ane",
        "fluidaudio_short_turn": "coreml_ane",
    }
    measurements = [
        _make_measurement(
            "normal_ops",
            "normal_ops_only",
            actual_device="metal",
            cold_seconds=8.0,
            warm_seconds=[6.0, 6.2, 6.1],
            peak_memory_gb=2.1,
            oldest_queue_wait_seconds=0.8,
        )
    ]
    for profile in acc.REQUIRED_CANDIDATE_PROFILES:
        dev = device_by_profile[profile]
        for load_cond in ("audio_only", "coexistence"):
            extra_sec = 20.0 if load_cond == "coexistence" else 0.0
            measurements.append(
                _make_measurement(
                    profile,
                    load_cond,
                    actual_device=dev,
                    cold_seconds=200.0 + extra_sec,
                    warm_seconds=[170.0 + extra_sec, 175.0 + extra_sec, 172.0 + extra_sec],
                    peak_memory_gb=4.5 if load_cond == "coexistence" else 3.8,
                    oldest_queue_wait_seconds=2.5 if load_cond == "coexistence" else 1.0,
                )
            )

    for row in measurements[1:]:
        # 構成ごとの分離方式の事前定義。baseline は現行基準（ここでは分離なし）。
        row["conditions"]["separation"] = acc.PROFILE_SEPARATIONS.get(row["candidate_profile"], "none")

    record = {
        "schema_version": acc.SCHEMA_VERSION,
        "tracking_issue": acc.TRACKING_ISSUE,
        "audio_acceptance_issue": acc.AUDIO_ACCEPTANCE_ISSUE,
        "llm_acceptance_issue": acc.LLM_ACCEPTANCE_ISSUE,
        "llm_1330_counts_for_audio": False,
        "llm_1330_reused": False,
        "approval_eligible": False,
        "approval_granted": False,
        "recommended_candidate": "fluidaudio_standard",
        "selected_candidate": "fluidaudio_standard",
        "voice_source": acc.REQUIRED_VOICE_SOURCE,
        "measured": True,
        "measured_at": NOW_TS - 3600.0,
        "max_age_days": 30,
        "criteria": {"max_oldest_queue_wait_seconds": 60.0, "defined_at": NOW_TS - 86400.0},
        "target_conditions": {**CONDITIONS, "separation": "fluidaudio_standard", "actual_device": "coreml_ane"},
        "environment": {
            "hardware_model": "Mac M4 16GB",
            "memory_gb": 16,
            "os_version": "15.2",
            "arch": "arm64",
        },
        "pcm_sha256": SYNTH_PCM_SHA,
        "field_checks": {
            name: {"status": "passed", "measured": True, "notes_code": "synthetic_ok"}
            for name in acc.REQUIRED_FIELD_CHECKS
        },
        "measurements": measurements,
        "critical_examples": {
            "denominator_definition": "固定合成台本の全必須重要発言（中断・未完了を含む）を分母とする",
            "categories": {
                "speaker_misattribution": {
                    "total_examples": 20,
                    "evaluated_examples": 20,
                    "critical_errors": 0,
                    "missing_count": 0,
                },
                "drug_dosage": {
                    "total_examples": 15,
                    "evaluated_examples": 15,
                    "critical_errors": 0,
                    "missing_count": 0,
                },
                "negation": {
                    "total_examples": 15,
                    "evaluated_examples": 15,
                    "critical_errors": 0,
                    "missing_count": 0,
                },
            },
        },
    }
    record.update(overrides)
    return record


def test_invariants_and_blank_record_stays_incomplete():
    assert acc.APPROVAL_ELIGIBLE is False
    assert acc.AUTO_DEPLOY_ALLOWED is False
    assert acc.AUTO_STOP_PRODUCTION_ON_CHECK_ERROR is False
    assert acc.LLM_ACCEPTANCE_ISSUE == "#1330"
    assert acc.AUDIO_ACCEPTANCE_ISSUE == "#1427"
    assert acc.LLM_ACCEPTANCE_COUNTS_FOR_AUDIO is False
    assert acc.REQUIRED_VOICE_SOURCE == "synthetic_tts_only"
    assert acc.PROVISIONAL_30M_MAX_SECONDS == 450.0
    assert acc.PROVISIONAL_PEAK_MEMORY_GB == 6.0

    blank = acc.build_blank_acceptance_record()
    assert blank["measured"] is False
    assert blank["pcm_sha256"] is None
    assert blank["approval_eligible"] is False
    assert blank["approval_granted"] is False

    res = acc.evaluate_acceptance_record(blank, now=NOW_TS)
    assert res["acceptance_status_1427"] == "incomplete"
    assert res["decision"] == "incomplete"
    assert res["approval_eligible"] is False
    assert res["approval_granted"] is False
    assert res["auto_deploy_allowed"] is False
    assert res["production_auto_stopped"] is False
    assert "unmeasured" in res["reasons"]


def test_complete_synthetic_record_is_review_ready_but_never_grants_approval():
    record = _make_complete_synthetic_record()
    res = acc.evaluate_acceptance_record(record, now=NOW_TS)

    assert res["decision"] == "review_ready"
    assert res["acceptance_status_1427"] == "candidate_ready"
    assert res["reasons"] == []
    # 検証器単体で本番承認や配備を絶対に許可しない。
    assert res["approval_eligible"] is False
    assert res["approval_granted"] is False
    assert res["auto_deploy_allowed"] is False
    assert res["llm_1330_counts_for_audio"] is False
    assert res["recommendation_is_not_approval"] is True
    assert len(res["candidate_matrix"]) == 1 + len(acc.REQUIRED_CANDIDATE_PROFILES) * 2
    assert all(row["condition_key"] is not None for row in res["candidate_matrix"])


@pytest.mark.parametrize(
    "bad_patch",
    [
        {"llm_1330_reused": True},
        {"llm_1330_counts_for_audio": True},
        {"evidence_origin": "#1330"},
        {"evidence_origin": "llm_1330"},
    ],
)
def test_llm_1330_acceptance_never_counts_for_audio(bad_patch):
    record = _make_complete_synthetic_record(**bad_patch)
    res = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert res["decision"] == "hold"
    assert "llm_1330_not_audio_acceptance" in res["reasons"]
    assert res["approval_granted"] is False


@pytest.mark.parametrize(
    "bad_voice",
    ["real_patient", "real_staff", "human_recording", "anonymized_real", "live_visit", "mixed", "", None],
)
def test_non_synthetic_voice_sources_are_rejected(bad_voice):
    record = _make_complete_synthetic_record(voice_source=bad_voice)
    res = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert res["decision"] == "hold"
    assert res["voice_source_valid"] is False
    assert "non_synthetic_voice_rejected" in res["reasons"]


@pytest.mark.parametrize(
    "confusion_patch",
    [
        {"approval_eligible": True},
        {"approval_granted": True},
        {"approved": True},
        {"auto_deploy": True},
        {"approval": "owner_manual"},
        {"recommended_equals_approved": True},
    ],
)
def test_recommendation_and_approval_confusion_is_detected(confusion_patch):
    record = _make_complete_synthetic_record(**confusion_patch)
    res = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert res["decision"] == "hold"
    assert "recommendation_approval_confusion" in res["reasons"]
    assert res["approval_granted"] is False


def test_condition_mismatches_pcm_device_and_environment_are_detected():
    # 1) 同一 PCM 違反（1構成だけ別 PCM）
    rec_pcm = _make_complete_synthetic_record()
    rec_pcm["measurements"][2]["pcm_sha256"] = OTHER_PCM_SHA
    res_pcm = acc.evaluate_acceptance_record(rec_pcm, now=NOW_TS)
    assert res_pcm["decision"] == "hold"
    assert "pcm_mismatch" in res_pcm["reasons"]
    assert "condition_mismatch" in res_pcm["reasons"]

    # 2) 同一構成・負荷条件で actual_device を混在
    rec_dev = _make_complete_synthetic_record()
    dup = copy.deepcopy(rec_dev["measurements"][3])
    dup["actual_device"] = "cpu"
    dup["requested_device"] = "cpu"
    rec_dev["measurements"].append(dup)
    res_dev = acc.evaluate_acceptance_record(rec_dev, now=NOW_TS)
    assert res_dev["decision"] == "hold"
    assert "actual_device_mixed" in res_dev["reasons"]

    # 3) requested_device と actual_device の無申告フォールバック
    rec_fb = _make_complete_synthetic_record()
    rec_fb["measurements"][3]["requested_device"] = "mps"
    rec_fb["measurements"][3]["actual_device"] = "cpu"
    res_fb = acc.evaluate_acceptance_record(rec_fb, now=NOW_TS)
    assert res_fb["decision"] == "hold"
    assert "actual_device_mismatch" in res_fb["reasons"]

    # 4) OS / ハードウェア条件不一致
    rec_env = _make_complete_synthetic_record()
    rec_env["measurements"][1]["os_version"] = "14.6"
    res_env = acc.evaluate_acceptance_record(rec_env, now=NOW_TS)
    assert res_env["decision"] == "hold"
    assert "condition_mismatch" in res_env["reasons"]


def test_provisional_targets_critical_examples_recovery_and_midrun_failure_trigger_hold():
    # 1) 30分 450秒超過 -> hold
    rec_slow = _make_complete_synthetic_record()
    for row in rec_slow["measurements"]:
        if row["candidate_profile"] == "fluidaudio_standard" and row["load_condition"] == "coexistence":
            row["cold_seconds"] = 451.0
            row["max_seconds"] = 451.0
    res_slow = acc.evaluate_acceptance_record(rec_slow, now=NOW_TS)
    assert res_slow["decision"] == "hold"
    assert "provisional_30m_time_exceeded" in res_slow["reasons"]

    # 2) ピークメモリ 6GB 超過 -> hold
    rec_mem = _make_complete_synthetic_record()
    for row in rec_mem["measurements"]:
        if row["candidate_profile"] == "fluidaudio_standard" and row["load_condition"] == "coexistence":
            row["peak_memory_gb"] = 6.1
    res_mem = acc.evaluate_acceptance_record(rec_mem, now=NOW_TS)
    assert res_mem["decision"] == "hold"
    assert "provisional_peak_memory_exceeded" in res_mem["reasons"]

    # 3) 必須例の重大誤り・欠測・分母不整合 -> hold
    for category in acc.CRITICAL_EXAMPLE_CATEGORIES:
        rec_err = _make_complete_synthetic_record()
        rec_err["critical_examples"]["categories"][category]["critical_errors"] = 1
        res_err = acc.evaluate_acceptance_record(rec_err, now=NOW_TS)
        assert res_err["decision"] == "hold"
        assert "critical_example_error" in res_err["reasons"]

    rec_miss = _make_complete_synthetic_record()
    rec_miss["critical_examples"]["categories"]["negation"]["evaluated_examples"] = 14
    rec_miss["critical_examples"]["categories"]["negation"]["missing_count"] = 1
    res_miss = acc.evaluate_acceptance_record(rec_miss, now=NOW_TS)
    assert res_miss["decision"] == "hold"
    assert "critical_example_missing" in res_miss["reasons"]

    rec_denom = _make_complete_synthetic_record()
    rec_denom["critical_examples"]["categories"]["drug_dosage"]["evaluated_examples"] = 14
    rec_denom["critical_examples"]["categories"]["drug_dosage"]["missing_count"] = 0
    res_denom = acc.evaluate_acceptance_record(rec_denom, now=NOW_TS)
    assert res_denom["decision"] == "hold"
    assert "denominator_mismatch" in res_denom["reasons"]

    # 4) 復帰不明 -> hold
    rec_no_rec = _make_complete_synthetic_record()
    rec_no_rec["measurements"][2]["recovered_at"] = None
    rec_no_rec["measurements"][2]["recovery_verified"] = False
    res_no_rec = acc.evaluate_acceptance_record(rec_no_rec, now=NOW_TS)
    assert res_no_rec["decision"] == "hold"
    assert "recovery_unknown" in res_no_rec["reasons"]

    # 5) 途中失敗（チェック項目失敗・反復3回未満）-> hold
    rec_fail = _make_complete_synthetic_record()
    rec_fail["field_checks"]["iphone_network_drop"]["status"] = "failed"
    rec_fail["measurements"][1]["warm_seconds"] = [170.0, 175.0]
    res_fail = acc.evaluate_acceptance_record(rec_fail, now=NOW_TS)
    assert res_fail["decision"] == "hold"
    assert "midrun_failure" in res_fail["reasons"]
    assert "warm_repeats_insufficient" in res_fail["reasons"]


@pytest.mark.parametrize("field, value", [("max_seconds", 451.0), ("peak_memory_gb", 6.1)])
def test_without_a_selection_one_candidate_must_meet_targets_under_coexistence_too(field, value):
    record = _make_complete_synthetic_record(selected_candidate=None)
    # 目標デバイスと分離方式は、合格させる baseline の実測に合わせる。
    record["target_conditions"].update({"actual_device": "cpu", "separation": "none"})
    together = [row for row in record["measurements"] if row["load_condition"] == "coexistence"]
    # 1候補でも音声単独・同居の両方で目標内なら、保留にしない。
    for row in together[1:]:
        row[field] = value
    result = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert (result["decision"], result["reasons"]) == ("review_ready", [])
    # 音声単独では全候補が目標内でも、同居で全候補が超えれば保留にする。
    together[0][field] = value
    result = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert result["decision"] == "hold"
    assert "provisional_targets_unmet" in result["reasons"]


def test_expiry_and_future_timestamp_trigger_hold():
    rec = _make_complete_synthetic_record(measured_at=NOW_TS - 31 * 86400, max_age_days=30)
    res_exp = acc.evaluate_acceptance_record(rec, now=NOW_TS)
    assert res_exp["decision"] == "hold"
    assert "expired" in res_exp["reasons"]

    rec_future = _make_complete_synthetic_record(measured_at=NOW_TS + 60)
    res_fut = acc.evaluate_acceptance_record(rec_future, now=NOW_TS)
    assert res_fut["decision"] == "hold"
    assert "invalid_timestamp" in res_fut["reasons"]


def test_unexecutable_check_records_not_executed_without_stopping_production(tmp_path: Path):
    # 1) ファイル不在
    missing = acc.evaluate_acceptance_file(tmp_path / "nonexistent.json", now=NOW_TS)
    assert missing["status"] == "not_executed"
    assert missing["acceptance_status_1427"] == "incomplete"
    assert missing["decision"] == "incomplete"
    assert missing["production_auto_stopped"] is False
    assert missing["approval_eligible"] is False
    assert "record_file_missing" in missing["reasons"]
    assert str(tmp_path) not in json.dumps(missing, ensure_ascii=False)

    # 2) 破損 JSON
    broken_path = tmp_path / "broken.json"
    broken_path.write_text("{broken json", encoding="utf-8")
    broken = acc.evaluate_acceptance_file(broken_path, now=NOW_TS)
    assert broken["status"] == "not_executed"
    assert broken["production_auto_stopped"] is False
    assert "record_json_invalid" in broken["reasons"]

    # 3) 正常ファイル読込み
    valid_path = tmp_path / "valid_synthetic.json"
    valid_path.write_text(json.dumps(_make_complete_synthetic_record(), ensure_ascii=False), encoding="utf-8")
    ok = acc.evaluate_acceptance_file(valid_path, now=NOW_TS)
    assert ok["decision"] == "review_ready"
    assert ok["approval_granted"] is False
    assert ok["production_auto_stopped"] is False


@pytest.mark.parametrize("status", ["cancelled", "running", "planned", None, ["completed"]])
def test_only_a_completed_measurement_counts_as_finished(status):
    record = _make_complete_synthetic_record()
    record["measurements"][1]["status"] = status
    result = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert result["decision"] == "hold"
    assert "midrun_failure" in result["reasons"]


def test_missing_measurement_status_is_not_completion():
    record = _make_complete_synthetic_record()
    del record["measurements"][1]["status"]
    result = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert result["decision"] == "hold"
    assert "midrun_failure" in result["reasons"]
    assert result["candidate_matrix"][1]["status"] == "unknown"


@pytest.mark.parametrize("field", ["actual_device", "max_pressure_level"])
@pytest.mark.parametrize("value", [[], {}, ["normal"]])
def test_a_field_of_the_wrong_type_is_treated_as_missing(field, value):
    def _evaluate(field_value):
        record = _make_complete_synthetic_record()
        record["measurements"][0][field] = field_value
        return acc.evaluate_acceptance_record(record, now=NOW_TS)

    result, missing = _evaluate(value), _evaluate(None)
    assert result["decision"] == missing["decision"] != "review_ready"
    assert result["reasons"] == missing["reasons"]


def _selected_row(record: dict, load_condition: str = "coexistence") -> dict:
    return next(row for row in record["measurements"]
                if row["candidate_profile"] == "fluidaudio_standard"
                and row["load_condition"] == load_condition)


def _decide(patch) -> dict:
    record = _make_complete_synthetic_record()
    patch(record, _selected_row(record))
    result = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert result["approval_granted"] is False and result["auto_deploy_allowed"] is False
    return result


@pytest.mark.parametrize("field, value, reason", [
    ("max_pressure_level", 4, "memory_hold"),
    ("min_headroom_bytes", 2 * GIB - 1, "memory_hold"),
    ("max_swap_delta_bytes", 2048 * 1024**2, "swap_growth_exceeded"),
    ("oldest_queue_wait_seconds", 9000.0, "queue_wait_exceeded"),
    ("peak_memory_gb", 6.1, "provisional_peak_memory_exceeded"),
    ("max_pressure_level", None, "resource_unobserved"),
    ("resource_observation_failures", 1, "resource_unobserved"),
    ("swap_delta_mb", 12.0, "unit_mixed"),
    ("test_kind", None, "test_kind_missing"),
    ("llm_generation_overlap_seconds", 0, "llm_generation_not_overlapped"),
    ("terminal_results", [_terminal()], "terminal_results_missing"),
    ("terminal_results", None, "terminal_results_missing"),
    ("actual_device", "cpu", "actual_device_mismatch"),
])
def test_runtime_hold_conditions_of_the_selected_candidate(field, value, reason):
    def patch(_record, row):
        row[field] = value
        if field == "actual_device":
            row["requested_device"] = value

    result = _decide(patch)
    assert result["decision"] == "hold"
    assert reason in result["reasons"]


@pytest.mark.parametrize("field, value, reason", [
    ("completed", False, "terminal_failed"),
    ("degraded", True, "degraded_run"),
    ("deadline_exceeded", 1, "deadline_exceeded"),
    ("critical_misattributions", 1, "critical_misattribution"),
    ("source_audio_gaps", 1, "source_audio_gap"),
])
def test_one_failing_terminal_holds_and_is_counted(field, value, reason):
    result = _decide(lambda _record, row: row["terminal_results"][1].update({field: value}))
    assert result["decision"] == "hold"
    assert reason in result["reasons"]
    assert result["denominators"]["failed_terminals"] == 1


@pytest.mark.parametrize("name, value", [
    ("terminals", 1), ("llm_model", "other-llm"), ("llm_context_tokens", 4096),
    ("llm_occupied_slots", 2), ("admission", "admission_on"), ("separation", "live"),
])
def test_another_condition_cannot_stand_in_for_the_target(name, value):
    result = _decide(lambda _record, row: row["conditions"].update({name: value}))
    assert result["decision"] == "hold"
    assert "condition_mismatch" in result["reasons"]


@pytest.mark.parametrize("patch, reason", [
    (lambda record, _row: record.pop("criteria"), "criteria_undefined"),
    (lambda record, _row: record["criteria"].update({"defined_at": NOW_TS}), "criteria_undefined"),
    (lambda record, _row: record.pop("target_conditions"), "target_conditions_undefined"),
    (lambda _record, row: row["conditions"].pop("llm_quantization"), "conditions_missing"),
    (lambda record, _row: record.update({"schema_version": 1}), "legacy_schema_comparison_only"),
    (lambda record, _row: record.update({"schema_version": 3}), "unsupported_schema_version"),
])
def test_undefined_criteria_and_old_records_are_never_review_ready(patch, reason):
    result = _decide(patch)
    assert result["decision"] == "hold"
    assert reason in result["reasons"]


def test_safe_degradation_under_overload_is_not_normal_performance():
    def only_overload(_record, row):
        row["test_kind"] = "overload"
        row["terminal_results"][0]["degraded"] = True

    result = _decide(only_overload)
    assert result["decision"] != "review_ready"
    assert "missing_comparison:fluidaudio_standard:coexistence" in result["reasons"]

    def extra_overload(record, row):
        extra = copy.deepcopy(row)
        extra["test_kind"] = "overload"
        extra["terminal_results"][0]["degraded"] = True
        record["measurements"].append(extra)

    assert _decide(extra_overload)["decision"] == "review_ready"


def test_without_a_selection_a_candidate_must_run_on_the_target_device():
    record = _make_complete_synthetic_record(selected_candidate=None)
    record["target_conditions"]["actual_device"] = "coreml_gpu"
    result = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert result["decision"] == "hold"
    assert "provisional_targets_unmet" in result["reasons"]


@pytest.mark.parametrize("patch, reason", [
    ({"terminal_results": [_terminal()]}, "terminal_results_missing"),
    ({"measured": False}, "unmeasured"),
    ({"swap_delta_mb": 12.0}, "unit_mixed"),
    ({"recovery_verified": False}, "recovery_unknown"),
])
def test_an_overload_row_is_still_checked(patch, reason):
    def extra_overload(record, row):
        extra = copy.deepcopy(row)
        extra.update({"test_kind": "overload", **patch})
        record["measurements"].append(extra)

    result = _decide(extra_overload)
    assert result["decision"] != "review_ready"
    assert reason in result["reasons"]


@pytest.mark.parametrize("value", ["60", -1.0, float("nan")])
def test_an_invalid_wait_limit_is_not_reported_as_a_threshold(value):
    result = _decide(lambda record, _row: record["criteria"].update(
        {"max_oldest_queue_wait_seconds": value}))
    assert result["thresholds"]["max_oldest_queue_wait_seconds"] is None


def test_a_true_schema_1_record_only_compares():
    record = _make_complete_synthetic_record(schema_version=acc.LEGACY_SCHEMA_VERSION)
    del record["criteria"], record["target_conditions"]
    for row in record["measurements"]:
        for name in ("max_pressure_level", "min_headroom_bytes", "max_swap_delta_bytes",
                     "resource_observation_failures", "test_kind", "conditions",
                     "llm_generation_overlap_seconds", "terminal_results"):
            del row[name]
        row.update({"memory_pressure_level": "normal", "swap_delta_mb": 12.0})
    result = acc.evaluate_acceptance_record(record, now=NOW_TS)
    assert (result["decision"], result["reasons"]) == ("hold", ["legacy_schema_comparison_only"])
    assert len(result["candidate_matrix"]) == len(record["measurements"])
    assert all(row["condition_key"] and row["swap_delta_mb"] == 12.0
               for row in result["candidate_matrix"])


def test_a_boolean_is_not_a_schema_version():
    result = _decide(lambda record, _row: record.update({"schema_version": True}))
    assert "unsupported_schema_version" in result["reasons"]
    assert "legacy_schema_comparison_only" not in result["reasons"]


def test_normal_operations_must_use_the_same_llm():
    result = _decide(lambda record, _row: record["measurements"][0]["conditions"].update(
        {"llm_model": "other-llm"}))
    assert result["decision"] == "hold"
    assert "condition_mismatch" in result["reasons"]


def test_required_comparisons_may_use_their_own_separation():
    record = _make_complete_synthetic_record()
    assert {row["conditions"]["separation"] for row in record["measurements"][1:]} == set(
        acc.PROFILE_SEPARATIONS.values())
    assert acc.evaluate_acceptance_record(record, now=NOW_TS)["decision"] == "review_ready"


@pytest.mark.parametrize("profile, value", [
    ("diarization_none", "fluidaudio_standard"),  # 構成の事前定義と違う
    ("baseline", "fluidaudio_standard"),  # 音声単独と同居で違う
])
def test_a_comparison_row_must_keep_its_own_separation(profile, value):
    def patch(record, _row):
        next(r for r in record["measurements"] if r["candidate_profile"] == profile)["conditions"].update(
            {"separation": value})

    result = _decide(patch)
    assert result["decision"] == "hold"
    assert "condition_mismatch" in result["reasons"]
