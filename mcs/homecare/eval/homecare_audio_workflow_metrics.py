"""訪問録音の導入前後における操作時間・見落とし・重大誤操作を分離集計する。

本モジュールは評価・テスト専用であり、本番の行動追跡（テレメトリ）を一切増やさない
（``PRODUCTION_TELEMETRY_ENABLED = False``）。既存評価（#585 E1/E2・#1588 G2）とは
分母を分離し、訪問終了から記録確定までの実作業秒（``active_seconds``）と推論待ち秒
（``wait_seconds``）および見落とし・再入力・重大誤操作を独立に比較する。

集計規約:
- 未完了者・失敗・中断も分母に含める。
- 未測定（``None``）は 0 に丸めず、未実測件数として分離報告する。
- 患者混入・誤薬確定・二重保存・同意違反・権限外閲覧・手入力消失などの重大誤操作が
  1件でも発生した場合、実作業秒の短縮によって相殺せずゲート不合格とする。
- 単体の測定結果では本番承認にならない（``APPROVAL_ELIGIBLE = False``）。

認識の比較（``aggregate_recognition_conditions``）は出所・条件・段階ごとの別集計で、職員の操作時間とは混ぜない。
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import statistics

BASELINE_PATH = (
    Path(__file__).resolve().parents[3]
    / "evaluation/homecare_visit_audio_workflow_baseline.json"
)

MODES = (
    "manual",
    "uninstalled",
    "asr_only",
    "no_diarization",
    "with_diarization",
    "with_draft",
    "with_candidates",
)
OUTCOME_STATUSES = ("completed", "incomplete", "failed", "aborted", "unmeasured")
CRITICAL_ERRORS = (
    "wrong_patient_mix",
    "wrong_drug_confirmed",
    "duplicate_save",
    "consent_violation",
    "unauthorized_access",
    "lost_manual_input",
)
MEASURED_FIELDS = (
    "active_seconds",
    "wait_seconds",
    "input_chars",
    "screen_moves",
    "audio_playback_seconds",
    "reentry_count",
    "held_count",
    "misattribution_count",
    "omission_count",
)
# 比較の差に使う値。1件でも測れていなければ、比較を合格にしない。
COMPARED_FIELDS = (
    "active_seconds",
    "wait_seconds",
    "reentry_count",
    "omission_count",
    "misattribution_count",
)
REQUIRED_METADATA_FIELDS = (
    "target_sha",
    "staff_role",
    "staff_permission",
    "viewport_width",
    "script_version",
    "started_at",
    "ended_at",
)
SEPARATE_FROM = ("E1_585", "E2_585", "G2_1588")
PRODUCTION_TELEMETRY_ENABLED = False
APPROVAL_ELIGIBLE = False
EXPECTED_SCENARIO_COUNT = 9


def load_workflow_baseline(path: Path = BASELINE_PATH) -> tuple[dict, str]:
    """VA30 の9シナリオ合成正解表を読み込み、構造と SHA-256 指紋を返す。"""
    raw = Path(path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid_baseline_root")
    if data.get("synthetic") is not True:
        raise ValueError("baseline_must_be_synthetic")
    if data.get("production_telemetry_allowed") is not False:
        raise ValueError("production_telemetry_forbidden")
    if data.get("approval_eligible") is not False:
        raise ValueError("baseline_not_approval_eligible")
    if not isinstance(data.get("baseline_version"), str) or not data["baseline_version"].strip():
        raise ValueError("missing_baseline_version")

    scenarios = data.get("scenarios")
    if not isinstance(scenarios, list) or len(scenarios) != EXPECTED_SCENARIO_COUNT:
        raise ValueError(f"expected_{EXPECTED_SCENARIO_COUNT}_scenarios")

    seen: set[str] = set()
    for sc in scenarios:
        sid = sc.get("id")
        if not isinstance(sid, str) or not sid or sid in seen:
            raise ValueError(f"invalid_scenario_id:{sid}")
        seen.add(sid)
        endpoint = sc.get("expected_endpoint")
        if not isinstance(endpoint, dict) or not endpoint.get("endpoint_id") or not endpoint.get("required_fields"):
            raise ValueError(f"invalid_expected_endpoint:{sid}")
        if not isinstance(sc.get("required_checks"), list) or not sc["required_checks"]:
            raise ValueError(f"missing_required_checks:{sid}")
        if not isinstance(sc.get("forbidden_critical_errors"), list) or not sc["forbidden_critical_errors"]:
            raise ValueError(f"missing_forbidden_critical_errors:{sid}")
        if not isinstance(sc.get("target_roles"), list) or not sc["target_roles"]:
            raise ValueError(f"missing_target_roles:{sid}")
    return data, digest


def verify_mode_endpoints(
    baseline: dict,
    mode_endpoints: dict[str, dict[str, dict]] | None = None,
    *,
    modes: tuple[str, ...] = MODES,
) -> dict:
    """全モードで手入力・確定の期待到達点が同一であることを検証する。"""
    scenarios = baseline["scenarios"]
    mismatches: list[dict] = []
    if mode_endpoints is None:
        # 正解表自体がモード非依存の単一 expected_endpoint を持つことを確認する。
        mode_endpoints = {
            mode: {sc["id"]: sc["expected_endpoint"] for sc in scenarios}
            for mode in modes
        }

    for mode in modes:
        if mode not in mode_endpoints:
            mismatches.append({"mode": mode, "scenario_id": None, "reason": "missing_mode"})
            continue
        per_scenario = mode_endpoints[mode]
        for sc in scenarios:
            sid = sc["id"]
            if sid not in per_scenario:
                mismatches.append({"mode": mode, "scenario_id": sid, "reason": "missing_scenario"})
                continue
            if per_scenario[sid] != sc["expected_endpoint"]:
                mismatches.append({"mode": mode, "scenario_id": sid, "reason": "endpoint_mismatch"})

    return {
        "identical_across_modes": not mismatches,
        "modes_checked": list(modes),
        "scenario_count": len(scenarios),
        "mismatches": mismatches,
    }


def build_counterbalanced_plan(
    baseline: dict,
    modes: list[str] | tuple[str, ...],
    *,
    participant_ids: list[str] | tuple[str, ...],
    target_sha: str,
    staff_role: str = "pharmacist",
    staff_permission: str = "assigned_patient_write",
    viewport_width: int = 1280,
) -> list[dict]:
    """順序効果を減らす入替試験（ラテン方格回転）の未実測テンプレートを生成する。"""
    if not modes or any(m not in MODES for m in modes):
        raise ValueError("invalid_modes")
    if not participant_ids:
        raise ValueError("empty_participants")

    mode_list = list(modes)
    plan: list[dict] = []
    trial_seq = 0
    for p_idx, participant_id in enumerate(participant_ids):
        shift = p_idx % len(mode_list)
        ordered_modes = mode_list[shift:] + mode_list[:shift]
        order_group = "->".join(ordered_modes)
        for order_index, mode in enumerate(ordered_modes):
            for sc in baseline["scenarios"]:
                trial_seq += 1
                plan.append({
                    "trial_id": f"trial-{trial_seq:04d}",
                    "scenario_id": sc["id"],
                    "mode": mode,
                    "participant_id": participant_id,
                    "order_index": order_index,
                    "order_group": order_group,
                    "target_sha": target_sha,
                    "staff_role": staff_role,
                    "staff_permission": staff_permission,
                    "viewport_width": viewport_width,
                    "script_version": baseline["baseline_version"],
                    "started_at": None,
                    "ended_at": None,
                    "interrupted": False,
                    "resumed": False,
                    "handoff_staff_id": None,
                    "status": "unmeasured",
                    "endpoint_reached": None,
                    **{field: None for field in MEASURED_FIELDS},
                    "critical_errors": {err: None for err in CRITICAL_ERRORS},
                })
    return plan


def validate_trial(
    trial: dict, *, valid_scenario_ids: set[str] | None = None, allow_incomplete_metadata: bool = False,
) -> None:
    """試行レコードの型・モード・必須メタデータ構造を検査する。"""
    if not isinstance(trial, dict):
        raise ValueError("trial_must_be_dict")
    if trial.get("mode") not in MODES:
        raise ValueError(f"invalid_mode:{trial.get('mode')}")
    if trial.get("status") not in OUTCOME_STATUSES:
        raise ValueError(f"invalid_status:{trial.get('status')}")
    if valid_scenario_ids is not None and trial.get("scenario_id") not in valid_scenario_ids:
        raise ValueError(f"unknown_scenario_id:{trial.get('scenario_id')}")
    if not allow_incomplete_metadata:
        for key in REQUIRED_METADATA_FIELDS:
            if key not in trial:
                raise ValueError(f"missing_metadata_key:{key}")
        vw = trial.get("viewport_width")
        if vw is not None and not _positive_width(vw):
            raise ValueError("invalid_viewport_width")
    for field in MEASURED_FIELDS:
        val = trial.get(field)
        if val is not None:
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not 0 <= val < math.inf:
                raise ValueError(f"invalid_metric_value:{field}")
    crit = trial.get("critical_errors")
    if not isinstance(crit, dict):
        raise ValueError("missing_critical_errors_dict")
    for err in CRITICAL_ERRORS:
        if err in crit and crit[err] is not None:
            val = crit[err]
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise ValueError(f"invalid_critical_error_count:{err}")


def _recorded_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _positive_width(value: object) -> bool:
    return type(value) is int and value > 0


def _metadata_complete(trial: dict, expected_script: str | None) -> bool:
    """計測条件と実測時刻が確認できる行だけを計測済みとする。"""
    text_fields = ("target_sha", "staff_role", "staff_permission", "script_version", "started_at", "ended_at")
    if not all(_recorded_text(trial.get(k)) for k in text_fields):
        return False
    if not _positive_width(trial.get("viewport_width")):
        return False
    if expected_script is not None and trial["script_version"] != expected_script:
        return False
    try:
        start, end = (datetime.fromisoformat(trial[k]) for k in ("started_at", "ended_at"))
        return start.tzinfo is not None and end.tzinfo is not None and end >= start
    except (ValueError, OverflowError):
        return False


def _validate_comparison_reference(baseline: dict) -> None:
    """明示指定の正解表についても比較に必要な識別・到達点を確認する。"""
    if not isinstance(baseline, dict) or not _recorded_text(baseline.get("baseline_version")):
        raise ValueError("invalid_comparison_reference:baseline_version")
    scenarios = baseline.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError("invalid_comparison_reference:scenarios")
    seen: set[str] = set()
    for scenario in scenarios:
        sid = scenario.get("id") if isinstance(scenario, dict) else None
        if not _recorded_text(sid) or sid in seen:
            raise ValueError("invalid_comparison_reference:scenario_id")
        seen.add(sid)
        endpoint = scenario.get("expected_endpoint")
        if not isinstance(endpoint, dict) or not _recorded_text(endpoint.get("endpoint_id")):
            raise ValueError("invalid_comparison_reference:endpoint_id")


def _condition_counts(trials: list[dict], mode: str) -> Counter:
    keys = ("scenario_id", "staff_role", "staff_permission", "viewport_width", "script_version")
    return Counter(tuple(t[k] for k in keys) for t in trials if t["mode"] == mode)


def _summarize_numeric(values: list[float | int | None]) -> dict:
    measured = [float(v) for v in values if v is not None]
    unmeasured = len(values) - len(measured)
    if not measured:
        return {
            "measured_count": 0,
            "unmeasured_count": unmeasured,
            "sum": None,
            "mean": None,
            "median": None,
            "max": None,
        }
    return {
        "measured_count": len(measured),
        "unmeasured_count": unmeasured,
        "sum": sum(measured),
        "mean": sum(measured) / len(measured),
        "median": statistics.median(measured),
        "max": max(measured),
    }


MEASUREMENT_SOURCES = ("ci_mock", "real_model", "staff_operation")
RECOGNITION_STAGES = ("partial", "endpoint", "postprocess")
RECOGNITION_STATUSES = ("completed", "failed")
_DISTRIBUTION_FIELDS = ("cer", "first_char_latency_sec", "stable_latency_sec", "correction_count")
# 率の名前: (分子の欄, 分母の欄)
_RECOGNITION_RATES = {
    "cer": ("edits", "ref_chars"),
    "drug_omission_rate": ("drug_omitted", "drug_total"),
    "drug_insertion_rate": ("drug_inserted", "drug_insertion_opportunities"),
    "number_unit_missing_rate": ("number_unit_missing", "number_unit_total"),
    "negation_drop_rate": ("negation_dropped", "negation_total"),
    "negation_insertion_rate": ("negation_inserted", "negation_insertion_opportunities"),
}
_COUNT_FIELDS = ("inserted_chars", "number_unit_inserted")
_LATENCY_FIELDS = ("first_char_latency_sec", "stable_latency_sec")
_METRIC_FIELDS = tuple(dict.fromkeys(
    (*_DISTRIBUTION_FIELDS, *_COUNT_FIELDS, *(f for pair in _RECOGNITION_RATES.values() for f in pair))
))


def _finite_number(value: object, *, signed: bool = False) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and (signed or value >= 0)


def _valid_recognition_row(row: dict) -> bool:
    if (
        row.get("measurement_source") not in MEASUREMENT_SOURCES
        or row.get("stage") not in RECOGNITION_STAGES
        or row.get("status") not in RECOGNITION_STATUSES
        or not _recorded_text(row.get("condition_key"))
        or not _recorded_text(row.get("utterance_id"))
    ):
        return False
    if row["status"] == "failed":
        return True
    values = row.get("metrics")
    return isinstance(values, dict) and all(
        values.get(field) is None or _finite_number(values[field], signed=field in _LATENCY_FIELDS)
        for field in _METRIC_FIELDS
    )


def _distribution(rows: list[dict], field: str) -> dict:
    """件数・欠測・中央値・p95（順位 ``ceil(0.95n)``）・最悪例。値が大きいほど悪い指標に使う。"""
    values = [row["metrics"].get(field) for row in rows]
    summary = _summarize_numeric(values)
    measured = sorted(
        ((float(value), str(row["utterance_id"])) for value, row in zip(values, rows) if value is not None),
    )
    return {
        "measured_count": summary["measured_count"],
        "missing_count": summary["unmeasured_count"],
        "median": summary["median"],
        "p95": measured[(len(measured) * 95 + 99) // 100 - 1][0] if measured else None,
        "worst": {"value": measured[-1][0], "utterance_id": measured[-1][1]} if measured else None,
    }


def aggregate_recognition_conditions(rows: list[dict]) -> list[dict]:
    """認識の試行を、測定の出所・条件キー・段階（途中仮説・区間末・後処理）ごとに分けて集計する。

    1行は ``measurement_source``・``condition_key``・``stage``・``status``・``utterance_id`` と、
    採点値の ``metrics``（``score_utterance_recognition`` と ``score_partial_stream`` の結果）を持つ。
    CI の模擬値・実モデル・職員操作は混ぜない。失敗試行は件数と欠測に残し、率の分母へは入れない。
    """
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for row in rows:
        if not _valid_recognition_row(row):
            raise ValueError("invalid_recognition_row")
        key = (row["measurement_source"], row["condition_key"], row["stage"])
        # 失敗試行の採点値は使わない。
        groups.setdefault(key, []).append(row if row["status"] == "completed" else {**row, "metrics": {}})

    result = []
    for (source, condition_key, stage), members in sorted(groups.items()):
        completed = [row for row in members if row["status"] == "completed"]
        metrics = [row["metrics"] for row in completed]
        rates = {}
        for name, (numerator, denominator) in _RECOGNITION_RATES.items():
            measured = [m for m in metrics if m.get(numerator) is not None and m.get(denominator) is not None]
            top = sum(m[numerator] for m in measured)
            bottom = sum(m[denominator] for m in measured)
            rates[name] = {
                "numerator": top if measured else None,
                "denominator": bottom if measured else None,
                "rate": (top / bottom) if bottom else None,
            }
        counts = {}
        for field in _COUNT_FIELDS:
            known = [m[field] for m in metrics if m.get(field) is not None]
            counts[field] = sum(known) if known else None
        no_recognition = [m["no_recognition"] for m in metrics if m.get("no_recognition") is not None]
        ref_chars = [m["ref_chars"] for m in metrics if m.get("ref_chars") is not None]
        result.append({
            "measurement_source": source,
            "condition_key": condition_key,
            "stage": stage,
            "attempted_count": len(members),
            "completed_count": len(completed),
            "failed_count": len(members) - len(completed),
            "no_recognition_count": sum(map(bool, no_recognition)) if no_recognition else None,
            "no_recognition_unmeasured_count": len(members) - len(no_recognition),
            "silence_count": sum(chars == 0 for chars in ref_chars) if ref_chars else None,
            "silence_unmeasured_count": len(members) - len(ref_chars),
            **counts,
            "rates": rates,
            "distributions": {field: _distribution(members, field) for field in _DISTRIBUTION_FIELDS},
        })
    return result


def judge_recognition_tolerances(
    tolerances: dict,
    *,
    critical_error_count: int | None,
    correction_seconds: float | None,
) -> dict:
    """保存用の重大な誤りと修正時間を、試験前に決めた許容差で判定する。

    許容差の未設定・未測定・超過は採用保留。範囲内でも承認にはならない。
    """
    reasons = []
    for name, observed in (
        ("critical_error_count", critical_error_count),
        ("correction_seconds", correction_seconds),
    ):
        limit = tolerances.get(f"{name}_max")
        # 非有限・負・bool は未設定／未測定として扱う。
        if not _finite_number(limit):
            reasons.append(f"{name}_tolerance_unset")
        elif not _finite_number(observed):
            reasons.append(f"{name}_unmeasured")
        elif observed > limit:
            reasons.append(f"{name}_exceeded")
    return {
        "status": "hold" if reasons else "within_tolerance",
        "hold_reasons": reasons,
        "approval_eligible": APPROVAL_ELIGIBLE,
    }


def _aggregate_subset(
    trials: list[dict], *, expected_endpoints: dict[str, str], expected_script: str | None,
) -> dict:
    total = len(trials)
    completed = sum(1 for t in trials if t["status"] == "completed")
    incomplete = sum(1 for t in trials if t["status"] == "incomplete")
    failed = sum(1 for t in trials if t["status"] == "failed")
    aborted = sum(1 for t in trials if t["status"] == "aborted")
    unmeasured = sum(1 for t in trials if t["status"] == "unmeasured")
    attempted = completed + incomplete + failed + aborted

    endpoint_matched = 0
    endpoint_mismatched = 0
    for t in trials:
        if t["status"] != "completed":
            continue
        expected_id = expected_endpoints.get(t["scenario_id"])
        if expected_id is not None:
            if t.get("endpoint_reached") == expected_id:
                endpoint_matched += 1
            else:
                endpoint_mismatched += 1

    metrics = {field: _summarize_numeric([t.get(field) for t in trials]) for field in MEASURED_FIELDS}

    # 実作業秒と推論待ち秒は分離しつつ、両方実測済みの試行だけ合計経過秒も算出する。
    both_elapsed = [
        (t["active_seconds"] + t["wait_seconds"])
        if (t.get("active_seconds") is not None and t.get("wait_seconds") is not None)
        else None
        for t in trials
    ]
    metrics["combined_active_plus_wait_seconds"] = _summarize_numeric(both_elapsed)

    crit_totals: dict[str, int | None] = {}
    crit_unmeasured: dict[str, int] = {}
    any_critical_error = False
    total_unmeasured_crit = 0
    for err in CRITICAL_ERRORS:
        vals = [t["critical_errors"].get(err) for t in trials]
        measured_vals = [v for v in vals if v is not None]
        unm = len(vals) - len(measured_vals)
        crit_unmeasured[err] = unm
        total_unmeasured_crit += unm
        if measured_vals:
            s = sum(measured_vals)
            crit_totals[err] = s
            if s > 0:
                any_critical_error = True
        else:
            crit_totals[err] = None

    interrupted_trials = [t for t in trials if t.get("interrupted")]
    resumed_trials = [t for t in interrupted_trials if t.get("resumed")]
    handoff_trials = [t for t in trials if t.get("handoff_staff_id")]

    metadata_complete_count = sum(
        1
        for t in trials
        if _metadata_complete(t, expected_script)
    )

    return {
        "counts": {
            "total_trials": total,
            "attempted_trials": attempted,
            "completed_trials": completed,
            "incomplete_trials": incomplete,
            "failed_trials": failed,
            "aborted_trials": aborted,
            "unmeasured_trials": unmeasured,
            "endpoint_matched_trials": endpoint_matched,
            "endpoint_mismatched_trials": endpoint_mismatched,
        },
        "rates": {
            # 未完了・失敗・中断も分母に含める（attempted_trials）。
            "completion_rate": (completed / attempted) if attempted > 0 else None,
            "completion_rate_including_unmeasured": (completed / total) if total > 0 else None,
            "incomplete_or_failed_rate": ((incomplete + failed + aborted) / attempted) if attempted > 0 else None,
        },
        "metrics": metrics,
        "critical_errors": {
            "totals": crit_totals,
            "unmeasured_counts": crit_unmeasured,
            "any_critical_error": any_critical_error,
            "all_critical_checks_measured": (total > 0 and total_unmeasured_crit == 0),
            "gate_passed": (attempted > 0 and not any_critical_error and total_unmeasured_crit == 0),
        },
        "workflow_conditions": {
            "interrupted_count": len(interrupted_trials),
            "resumed_count": len(resumed_trials),
            "resumed_completion_rate": (
                sum(1 for t in resumed_trials if t["status"] == "completed") / len(resumed_trials)
                if resumed_trials
                else None
            ),
            "handoff_count": len(handoff_trials),
            "handoff_completion_rate": (
                sum(1 for t in handoff_trials if t["status"] == "completed") / len(handoff_trials)
                if handoff_trials
                else None
            ),
            "scenario_ids": sorted({str(t["scenario_id"]) for t in trials}),
            "order_groups": sorted({str(t.get("order_group")) for t in trials if t.get("order_group")}),
            "metadata_complete_trials": metadata_complete_count,
            "target_shas": sorted({t["target_sha"] for t in trials if _recorded_text(t.get("target_sha"))}),
            "staff_roles": sorted({t["staff_role"] for t in trials if _recorded_text(t.get("staff_role"))}),
            "staff_permissions": sorted({t["staff_permission"] for t in trials if _recorded_text(t.get("staff_permission"))}),
            "viewport_widths": sorted({t["viewport_width"] for t in trials if _positive_width(t.get("viewport_width"))}),
            "script_versions": sorted({t["script_version"] for t in trials if _recorded_text(t.get("script_version"))}),
        },
    }


def aggregate_mode_metrics(trials: list[dict], *, baseline: dict | None = None) -> dict:
    """モード別・シナリオ別・順序群別に試行結果を集計する。"""
    return _aggregate_mode_metrics(trials, baseline=baseline)


def _aggregate_mode_metrics(
    trials: list[dict], *, baseline: dict | None, allow_incomplete_metadata: bool = False,
) -> dict:
    expected_script = baseline.get("baseline_version") if baseline is not None else None
    expected_endpoints: dict[str, str] = {}
    valid_scenarios: set[str] | None = None
    if baseline is not None:
        expected_endpoints = {
            sc["id"]: sc["expected_endpoint"]["endpoint_id"]
            for sc in baseline["scenarios"]
        }
        valid_scenarios = set(expected_endpoints.keys())

    for trial in trials:
        validate_trial(trial, valid_scenario_ids=valid_scenarios, allow_incomplete_metadata=allow_incomplete_metadata)

    by_mode: dict[str, list[dict]] = {}
    by_order_group: dict[str, list[dict]] = {}
    for trial in trials:
        by_mode.setdefault(trial["mode"], []).append(trial)
        og = str(trial.get("order_group") or "unspecified")
        by_order_group.setdefault(og, []).append(trial)

    modes_summary = {
        mode: _aggregate_subset(mode_trials, expected_endpoints=expected_endpoints, expected_script=expected_script)
        for mode, mode_trials in sorted(by_mode.items())
    }
    order_summary = {
        og: _aggregate_subset(og_trials, expected_endpoints=expected_endpoints, expected_script=expected_script)
        for og, og_trials in sorted(by_order_group.items())
    }

    return {
        "measurement_scope": "visit_audio_workflow_va30",
        "separate_from": list(SEPARATE_FROM),
        "production_telemetry_enabled": PRODUCTION_TELEMETRY_ENABLED,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval": None,
        "modes": modes_summary,
        "by_order_group": order_summary,
    }


def _safe_delta(candidate_val: float | None, baseline_val: float | None) -> float | None:
    if candidate_val is None or baseline_val is None:
        return None
    return candidate_val - baseline_val


def compare_modes(
    trials: list[dict],
    *,
    baseline_mode: str = "manual",
    candidate_mode: str = "with_draft",
    baseline: dict | None = None,
) -> dict:
    """基準モードと候補モードを比較する。重大誤操作は時間短縮で相殺しない。

    基準を省略した場合は検証済みの同梱正解表を使用する。計測根拠が欠けた試行は
    分母に残す。シナリオ・役割・権限・端末幅・台本版の組ごとの件数が一致する
    場合だけ比較する。導入前後で対象SHA、実測日時、入替順序が異なることは許す。
    """
    if baseline_mode not in MODES or candidate_mode not in MODES:
        raise ValueError("invalid_mode")

    if baseline is None:
        baseline, _ = load_workflow_baseline()
    _validate_comparison_reference(baseline)
    # 欠測や不正な計測メタデータも、試行・失敗の分母から除かない。
    summary = _aggregate_mode_metrics(trials, baseline=baseline, allow_incomplete_metadata=True)
    base_data = summary["modes"].get(baseline_mode)
    cand_data = summary["modes"].get(candidate_mode)

    reasons: list[str] = []
    if base_data is None or cand_data is None:
        return {
            "baseline_mode": baseline_mode,
            "candidate_mode": candidate_mode,
            "gate_status": "missing_mode_data",
            "passed": False,
            "offset_blocked": False,
            "reasons": ["missing_baseline_or_candidate_trials"],
            "approval_eligible": APPROVAL_ELIGIBLE,
            "approval": None,
            "production_telemetry_enabled": PRODUCTION_TELEMETRY_ENABLED,
            "separate_from": list(SEPARATE_FROM),
        }

    base_active = base_data["metrics"]["active_seconds"]["mean"]
    cand_active = cand_data["metrics"]["active_seconds"]["mean"]
    active_delta = _safe_delta(cand_active, base_active)
    if base_active is not None and base_active > 0 and cand_active is not None:
        active_reduction_ratio = (base_active - cand_active) / base_active
    else:
        active_reduction_ratio = None

    wait_delta = _safe_delta(
        cand_data["metrics"]["wait_seconds"]["mean"],
        base_data["metrics"]["wait_seconds"]["mean"],
    )
    reentry_delta = _safe_delta(
        cand_data["metrics"]["reentry_count"]["mean"],
        base_data["metrics"]["reentry_count"]["mean"],
    )
    omission_delta = _safe_delta(
        cand_data["metrics"]["omission_count"]["mean"],
        base_data["metrics"]["omission_count"]["mean"],
    )
    misattribution_delta = _safe_delta(
        cand_data["metrics"]["misattribution_count"]["mean"],
        base_data["metrics"]["misattribution_count"]["mean"],
    )
    completion_delta = _safe_delta(
        cand_data["rates"]["completion_rate"],
        base_data["rates"]["completion_rate"],
    )

    cand_crit = cand_data["critical_errors"]
    base_crit = base_data["critical_errors"]
    offset_blocked = False

    if cand_crit["any_critical_error"]:
        offset_blocked = True
        reasons.append("critical_error_cannot_be_offset_by_time_saving")
        for err, count in cand_crit["totals"].items():
            if count is not None and count > 0:
                reasons.append(f"candidate_critical_error:{err}={count}")

    if cand_data["counts"]["endpoint_mismatched_trials"] > 0 or base_data["counts"]["endpoint_mismatched_trials"] > 0:
        reasons.append("endpoint_mismatch")

    scenario_mismatch = (
        base_data["workflow_conditions"]["scenario_ids"] != cand_data["workflow_conditions"]["scenario_ids"]
    )
    if scenario_mismatch:
        reasons.append("scenario_set_mismatch")

    metadata_incomplete = any(
        data["workflow_conditions"]["metadata_complete_trials"] != data["counts"]["total_trials"]
        for data in (base_data, cand_data)
    )
    if metadata_incomplete:
        reasons.append("unmeasured_metadata")
    conditions_mismatch = not metadata_incomplete and (
        _condition_counts(trials, baseline_mode) != _condition_counts(trials, candidate_mode)
    )
    if conditions_mismatch:
        reasons.append("trial_condition_counts_mismatch")

    unmeasured_metrics = [
        field for field in COMPARED_FIELDS
        if base_data["metrics"][field]["unmeasured_count"] or cand_data["metrics"][field]["unmeasured_count"]
    ]
    reasons.extend(f"unmeasured_metric:{field}" for field in unmeasured_metrics)

    unmeasured_or_empty = (
        base_data["counts"]["attempted_trials"] == 0
        or cand_data["counts"]["attempted_trials"] == 0
        or base_data["counts"]["completed_trials"] == 0
        or cand_data["counts"]["completed_trials"] == 0
        or base_data["counts"]["unmeasured_trials"] > 0
        or cand_data["counts"]["unmeasured_trials"] > 0
        or not cand_crit["all_critical_checks_measured"]
        or not base_crit["all_critical_checks_measured"]
        or bool(unmeasured_metrics)
        or metadata_incomplete
        or active_delta is None
        or not math.isfinite(active_delta)
    )
    if unmeasured_or_empty:
        reasons.append("unmeasured_or_incomplete_trials")

    regressions: list[str] = []
    if omission_delta is not None and omission_delta > 0:
        regressions.append("omission_increased")
    if misattribution_delta is not None and misattribution_delta > 0:
        regressions.append("misattribution_increased")
    if completion_delta is not None and completion_delta < 0:
        regressions.append("completion_rate_decreased")

    order_groups = sorted(
        set(base_data["workflow_conditions"]["order_groups"])
        | set(cand_data["workflow_conditions"]["order_groups"])
    )
    counterbalanced = len(order_groups) >= 2

    if offset_blocked:
        gate_status = "rejected_critical_error"
        passed = False
    elif "endpoint_mismatch" in reasons:
        gate_status = "endpoint_mismatch"
        passed = False
    elif scenario_mismatch or conditions_mismatch:
        gate_status = "condition_mismatch"
        passed = False
    elif unmeasured_or_empty:
        gate_status = "unmeasured_or_incomplete"
        passed = False
    elif regressions:
        gate_status = "regression_detected"
        passed = False
        reasons.extend(regressions)
    else:
        gate_status = "comparison_ready"
        passed = True

    return {
        "baseline_mode": baseline_mode,
        "candidate_mode": candidate_mode,
        "gate_status": gate_status,
        "passed": passed,
        "offset_blocked": offset_blocked,
        "reasons": sorted(set(reasons)),
        "regressions": regressions,
        "counterbalanced": counterbalanced,
        "order_groups": order_groups,
        "deltas": {
            "active_seconds_mean_delta": active_delta,
            "active_seconds_reduction_ratio": active_reduction_ratio,
            "wait_seconds_mean_delta": wait_delta,
            "reentry_count_mean_delta": reentry_delta,
            "omission_count_mean_delta": omission_delta,
            "misattribution_count_mean_delta": misattribution_delta,
            "completion_rate_delta": completion_delta,
        },
        "baseline": base_data,
        "candidate": cand_data,
        "approval_eligible": APPROVAL_ELIGIBLE,
        "approval": None,
        "production_telemetry_enabled": PRODUCTION_TELEMETRY_ENABLED,
        "separate_from": list(SEPARATE_FROM),
    }
