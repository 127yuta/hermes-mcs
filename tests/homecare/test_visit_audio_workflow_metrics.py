"""VA30: 訪問録音導入前後の9シナリオ基準・分母維持・未測定非0化・重大誤操作非相殺を検証する。"""
from __future__ import annotations

import pytest

import homecare_audio_workflow_metrics as wf


def _make_trial(
    baseline: dict,
    *,
    scenario_id: str,
    mode: str,
    status: str = "completed",
    active_seconds: float | None = 120.0,
    wait_seconds: float | None = 0.0,
    input_chars: int | None = 100,
    screen_moves: int | None = 4,
    audio_playback_seconds: float | None = 0.0,
    reentry_count: int | None = 0,
    held_count: int | None = 0,
    misattribution_count: int | None = 0,
    omission_count: int | None = 0,
    critical_errors: dict[str, int | None] | None = None,
    order_group: str = "manual->with_draft",
    interrupted: bool = False,
    resumed: bool = False,
    handoff_staff_id: str | None = None,
    endpoint_reached: str | None = None,
) -> dict:
    sc = next(item for item in baseline["scenarios"] if item["id"] == scenario_id)
    if endpoint_reached is None and status == "completed":
        endpoint_reached = sc["expected_endpoint"]["endpoint_id"]
    errs = {err: 0 for err in wf.CRITICAL_ERRORS}
    if critical_errors is not None:
        errs.update(critical_errors)
    return {
        "trial_id": f"{mode}-{scenario_id}-{order_group}",
        "scenario_id": scenario_id,
        "mode": mode,
        "participant_id": "staff-01",
        "order_index": 0,
        "order_group": order_group,
        "target_sha": "b954d992a0000000000000000000000000000000",
        "staff_role": "pharmacist",
        "staff_permission": "assigned_patient_write",
        "viewport_width": 1280,
        "script_version": baseline["baseline_version"],
        "started_at": "2026-12-28T09:00:00+09:00",
        "ended_at": "2026-12-28T09:05:00+09:00",
        "interrupted": interrupted,
        "resumed": resumed,
        "handoff_staff_id": handoff_staff_id,
        "status": status,
        "endpoint_reached": endpoint_reached,
        "active_seconds": active_seconds,
        "wait_seconds": wait_seconds,
        "input_chars": input_chars,
        "screen_moves": screen_moves,
        "audio_playback_seconds": audio_playback_seconds,
        "reentry_count": reentry_count,
        "held_count": held_count,
        "misattribution_count": misattribution_count,
        "omission_count": omission_count,
        "critical_errors": errs,
    }


def test_nine_scenarios_load_and_all_modes_share_identical_endpoints():
    baseline, digest = wf.load_workflow_baseline()
    assert len(digest) == 64
    assert baseline["synthetic"] is True
    assert baseline["production_telemetry_allowed"] is False
    assert baseline["separate_from"] == ["E1_585", "E2_585", "G2_1588"]
    assert wf.PRODUCTION_TELEMETRY_ENABLED is False

    ids = [sc["id"] for sc in baseline["scenarios"]]
    assert ids == [
        "wf-01-routine-visit",
        "wf-02-initial-leftover",
        "wf-03-patient-family-conflict",
        "wf-04-night-prn",
        "wf-05-same-day-revisit",
        "wf-06-facility-next-patient",
        "wf-07-proxy-handover",
        "wf-08-recording-refused",
        "wf-09-network-offline",
    ]
    refused = next(sc for sc in baseline["scenarios"] if sc["id"] == "wf-08-recording-refused")
    assert refused["allows_recording"] is False
    assert refused["linked_diarization_case_id"] is None

    parity = wf.verify_mode_endpoints(baseline)
    assert parity["identical_across_modes"] is True
    assert set(parity["modes_checked"]) == {
        "manual",
        "uninstalled",
        "asr_only",
        "no_diarization",
        "with_diarization",
        "with_draft",
        "with_candidates",
    }

    # Changing one mode's endpoint must fail parity verification.
    broken = {
        mode: {sc["id"]: dict(sc["expected_endpoint"]) for sc in baseline["scenarios"]}
        for mode in wf.MODES
    }
    broken["with_draft"]["wf-01-routine-visit"]["endpoint_id"] = "different_endpoint"
    bad_parity = wf.verify_mode_endpoints(baseline, mode_endpoints=broken)
    assert bad_parity["identical_across_modes"] is False
    assert bad_parity["mismatches"][0]["mode"] == "with_draft"


def test_incomplete_and_failed_trials_remain_in_denominator_and_unmeasured_is_never_zero():
    baseline, _ = wf.load_workflow_baseline()
    trials = [
        _make_trial(baseline, scenario_id="wf-01-routine-visit", mode="with_draft", status="completed", active_seconds=80.0, wait_seconds=15.0),
        _make_trial(baseline, scenario_id="wf-02-initial-leftover", mode="with_draft", status="incomplete", active_seconds=40.0, wait_seconds=10.0),
        _make_trial(baseline, scenario_id="wf-03-patient-family-conflict", mode="with_draft", status="failed", active_seconds=None, wait_seconds=None),
        _make_trial(
            baseline,
            scenario_id="wf-04-night-prn",
            mode="with_draft",
            status="unmeasured",
            active_seconds=None,
            wait_seconds=None,
            input_chars=None,
            screen_moves=None,
            audio_playback_seconds=None,
            reentry_count=None,
            held_count=None,
            misattribution_count=None,
            omission_count=None,
            critical_errors={err: None for err in wf.CRITICAL_ERRORS},
        ),
    ]
    agg = wf.aggregate_mode_metrics(trials, baseline=baseline)
    mode = agg["modes"]["with_draft"]

    # Denominator includes incomplete and failed: 1 completed / 3 attempted = 1/3
    assert mode["counts"]["total_trials"] == 4
    assert mode["counts"]["attempted_trials"] == 3
    assert mode["counts"]["completed_trials"] == 1
    assert mode["counts"]["incomplete_trials"] == 1
    assert mode["counts"]["failed_trials"] == 1
    assert mode["counts"]["unmeasured_trials"] == 1
    assert mode["rates"]["completion_rate"] == pytest.approx(1 / 3)
    assert mode["rates"]["completion_rate_including_unmeasured"] == pytest.approx(1 / 4)

    # Unmeasured None values are NOT coerced to 0: mean of [80.0, 40.0] = 60.0 (not 30.0!)
    assert mode["metrics"]["active_seconds"]["measured_count"] == 2
    assert mode["metrics"]["active_seconds"]["unmeasured_count"] == 2
    assert mode["metrics"]["active_seconds"]["mean"] == pytest.approx(60.0)
    assert mode["metrics"]["wait_seconds"]["mean"] == pytest.approx(12.5)
    assert mode["critical_errors"]["all_critical_checks_measured"] is False
    assert mode["critical_errors"]["gate_passed"] is False

    # Purely unmeasured plan keeps all means None (never 0) and blocks comparison.
    plan = wf.build_counterbalanced_plan(
        baseline,
        ["manual", "with_draft"],
        participant_ids=["p1", "p2"],
        target_sha="b954d992a0000000000000000000000000000000",
    )
    unmeasured_cmp = wf.compare_modes(plan, baseline_mode="manual", candidate_mode="with_draft", baseline=baseline)
    assert unmeasured_cmp["baseline"]["metrics"]["active_seconds"]["mean"] is None
    assert unmeasured_cmp["candidate"]["metrics"]["active_seconds"]["mean"] is None
    assert unmeasured_cmp["gate_status"] == "unmeasured_or_incomplete"
    assert unmeasured_cmp["passed"] is False


@pytest.mark.parametrize(
    "critical_kind",
    ["wrong_patient_mix", "wrong_drug_confirmed", "duplicate_save"],
)
def test_critical_error_is_never_offset_by_large_time_savings(critical_kind):
    baseline, _ = wf.load_workflow_baseline()
    trials = [
        _make_trial(baseline, scenario_id="wf-01-routine-visit", mode="manual", active_seconds=200.0, wait_seconds=0.0, order_group="manual->with_draft"),
        _make_trial(baseline, scenario_id="wf-02-initial-leftover", mode="manual", active_seconds=200.0, wait_seconds=0.0, order_group="with_draft->manual"),
        # Candidate is 80% faster (40s vs 200s) but commits 1 critical error.
        _make_trial(
            baseline,
            scenario_id="wf-01-routine-visit",
            mode="with_draft",
            active_seconds=40.0,
            wait_seconds=5.0,
            order_group="manual->with_draft",
            critical_errors={critical_kind: 1},
        ),
        _make_trial(
            baseline,
            scenario_id="wf-02-initial-leftover",
            mode="with_draft",
            active_seconds=40.0,
            wait_seconds=5.0,
            order_group="with_draft->manual",
        ),
    ]
    cmp = wf.compare_modes(trials, baseline_mode="manual", candidate_mode="with_draft", baseline=baseline)
    assert cmp["deltas"]["active_seconds_reduction_ratio"] == pytest.approx(0.8)
    assert cmp["offset_blocked"] is True
    assert cmp["gate_status"] == "rejected_critical_error"
    assert cmp["passed"] is False
    assert "critical_error_cannot_be_offset_by_time_saving" in cmp["reasons"]
    assert cmp["approval_eligible"] is False
    assert cmp["approval"] is None


@pytest.mark.parametrize("manual_scenarios,draft_scenarios", [
    (["wf-01-routine-visit"], ["wf-02-initial-leftover"]),
    (["wf-01-routine-visit", "wf-02-initial-leftover"], ["wf-01-routine-visit"]),
])
def test_modes_measured_on_different_scenarios_are_not_compared(manual_scenarios, draft_scenarios):
    baseline, _ = wf.load_workflow_baseline()
    trials = [
        *(_make_trial(baseline, scenario_id=sid, mode="manual", active_seconds=200.0) for sid in manual_scenarios),
        *(_make_trial(baseline, scenario_id=sid, mode="with_draft", active_seconds=20.0) for sid in draft_scenarios),
    ]
    cmp = wf.compare_modes(trials, baseline_mode="manual", candidate_mode="with_draft", baseline=baseline)
    assert (cmp["passed"], cmp["gate_status"]) == (False, "condition_mismatch")
    assert "scenario_set_mismatch" in cmp["reasons"]
    assert cmp["candidate"]["workflow_conditions"]["scenario_ids"] == draft_scenarios


@pytest.mark.parametrize("field", wf.COMPARED_FIELDS)
@pytest.mark.parametrize("unmeasured_mode", ["manual", "with_draft"])
def test_a_completed_trial_without_a_compared_value_does_not_pass(field, unmeasured_mode):
    baseline, _ = wf.load_workflow_baseline()
    trials = [
        _make_trial(baseline, scenario_id=sid, mode=mode, active_seconds=seconds)
        for mode, seconds in (("manual", 200.0), ("with_draft", 20.0))
        for sid in ("wf-01-routine-visit", "wf-02-initial-leftover")
    ]
    assert wf.compare_modes(trials, baseline=baseline)["passed"] is True
    # 2件のうち1件だけ測れていないときも、合格にしない。
    next(t for t in trials if t["mode"] == unmeasured_mode)[field] = None
    cmp = wf.compare_modes(trials, baseline=baseline)
    assert (cmp["passed"], cmp["gate_status"]) == (False, "unmeasured_or_incomplete")
    assert f"unmeasured_metric:{field}" in cmp["reasons"]


def test_counterbalanced_order_swap_interrupt_resume_and_handoff():
    baseline, _ = wf.load_workflow_baseline()
    plan = wf.build_counterbalanced_plan(
        baseline,
        ["uninstalled", "asr_only", "with_diarization"],
        participant_ids=["p1", "p2", "p3"],
        target_sha="b954d992a0000000000000000000000000000000",
    )
    order_groups = {row["order_group"] for row in plan}
    assert order_groups == {
        "uninstalled->asr_only->with_diarization",
        "asr_only->with_diarization->uninstalled",
        "with_diarization->uninstalled->asr_only",
    }

    # Test interrupt/resume, other-staff handoff, and clean comparison pass (without approval).
    trials = [
        _make_trial(
            baseline,
            scenario_id="wf-05-same-day-revisit",
            mode="manual",
            active_seconds=150.0,
            wait_seconds=0.0,
            order_group="manual->with_diarization",
            interrupted=True,
            resumed=True,
        ),
        _make_trial(
            baseline,
            scenario_id="wf-07-proxy-handover",
            mode="manual",
            active_seconds=160.0,
            wait_seconds=0.0,
            order_group="with_diarization->manual",
            handoff_staff_id="staff-proxy-02",
        ),
        _make_trial(
            baseline,
            scenario_id="wf-05-same-day-revisit",
            mode="with_diarization",
            active_seconds=100.0,
            wait_seconds=12.0,
            audio_playback_seconds=8.0,
            order_group="manual->with_diarization",
            interrupted=True,
            resumed=True,
        ),
        _make_trial(
            baseline,
            scenario_id="wf-07-proxy-handover",
            mode="with_diarization",
            active_seconds=110.0,
            wait_seconds=14.0,
            audio_playback_seconds=10.0,
            order_group="with_diarization->manual",
            handoff_staff_id="staff-proxy-02",
        ),
    ]
    cmp = wf.compare_modes(trials, baseline_mode="manual", candidate_mode="with_diarization", baseline=baseline)
    assert cmp["counterbalanced"] is True
    assert cmp["gate_status"] == "comparison_ready"
    assert cmp["passed"] is True
    assert cmp["approval_eligible"] is False
    assert cmp["candidate"]["workflow_conditions"]["interrupted_count"] == 1
    assert cmp["candidate"]["workflow_conditions"]["resumed_count"] == 1
    assert cmp["candidate"]["workflow_conditions"]["resumed_completion_rate"] == pytest.approx(1.0)
    assert cmp["candidate"]["workflow_conditions"]["handoff_count"] == 1
    assert cmp["candidate"]["workflow_conditions"]["handoff_completion_rate"] == pytest.approx(1.0)
    assert cmp["candidate"]["workflow_conditions"]["metadata_complete_trials"] == 2
    assert cmp["deltas"]["active_seconds_mean_delta"] == pytest.approx(-50.0)
    assert cmp["deltas"]["wait_seconds_mean_delta"] == pytest.approx(13.0)


@pytest.mark.parametrize("field", wf.COMPARED_FIELDS)
@pytest.mark.parametrize("mode", ["manual", "with_draft"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_a_value_that_is_not_finite_is_refused(field, mode, value):
    # NaN は大小の比較がすべて偽になるので、集計へ入ると悪化を見つけられずに合格し得る。
    baseline, _ = wf.load_workflow_baseline()
    trials = [_make_trial(baseline, scenario_id="wf-01-routine-visit", mode=m) for m in ("manual", "with_draft")]
    next(t for t in trials if t["mode"] == mode)[field] = value
    with pytest.raises(ValueError, match=f"^invalid_metric_value:{field}$"):
        wf.compare_modes(trials, baseline=baseline)


@pytest.mark.parametrize("endpoint", [None, "", "different_endpoint"])
def test_compare_defaults_to_validated_endpoint_reference(endpoint):
    baseline, _ = wf.load_workflow_baseline()
    trials = [_make_trial(baseline, scenario_id="wf-01-routine-visit", mode=m)
              for m in ("manual", "with_draft")]
    trials[1]["endpoint_reached"] = endpoint
    result = wf.compare_modes(trials)
    assert (result["passed"], result["gate_status"]) == (False, "endpoint_mismatch")
    assert result["candidate"]["counts"]["endpoint_mismatched_trials"] == 1


def test_compare_refuses_unknown_scenarios_but_aggregate_without_baseline_remains_generic():
    baseline, _ = wf.load_workflow_baseline()
    trials = [_make_trial(baseline, scenario_id="wf-01-routine-visit", mode=m)
              for m in ("manual", "with_draft")]
    for row in trials:
        row["scenario_id"] = "unknown-synthetic"
    summary = wf.aggregate_mode_metrics(trials)
    assert summary["modes"]["manual"]["counts"]["total_trials"] == 1
    assert summary["modes"]["manual"]["counts"]["endpoint_matched_trials"] == 0
    with pytest.raises(ValueError, match="^unknown_scenario_id:unknown-synthetic$"):
        wf.compare_modes(trials)


@pytest.mark.parametrize("field", wf.REQUIRED_METADATA_FIELDS)
def test_missing_measurement_keys_hold_without_dropping_a_row(field):
    baseline, _ = wf.load_workflow_baseline()
    trials = [_make_trial(baseline, scenario_id="wf-01-routine-visit", mode=m)
              for m in ("manual", "with_draft")]
    del trials[1][field]
    result = wf.compare_modes(trials)
    assert (result["passed"], result["gate_status"]) == (False, "unmeasured_or_incomplete")
    assert result["candidate"]["counts"]["total_trials"] == 1
    assert result["candidate"]["counts"]["completed_trials"] == 1
    assert result["candidate"]["workflow_conditions"]["metadata_complete_trials"] == 0


@pytest.mark.parametrize("field,value", [
    ("target_sha", None), ("target_sha", "  "), ("target_sha", 123),
    ("staff_role", None), ("staff_role", ""), ("staff_role", ["pharmacist"]),
    ("staff_permission", None), ("staff_permission", "  "), ("staff_permission", False),
    ("viewport_width", None), ("viewport_width", False), ("viewport_width", 0),
    ("viewport_width", -1), ("viewport_width", 390.0), ("viewport_width", "390"),
    ("script_version", None), ("script_version", ""), ("script_version", "old-script"),
    ("started_at", None), ("started_at", ""), ("started_at", 42),
    ("started_at", "2026-12-28"), ("started_at", "2026-12-28T09:10:00+09:00"),
    ("ended_at", None), ("ended_at", "not-a-date"), ("ended_at", "2026-12-28T09:05:00"),
    ("ended_at", "2026-12-28T09:00:00+10:00"),
])
def test_invalid_measurement_metadata_holds_comparison(field, value):
    baseline, _ = wf.load_workflow_baseline()
    trials = [_make_trial(baseline, scenario_id="wf-01-routine-visit", mode=m)
              for m in ("manual", "with_draft")]
    trials[1][field] = value
    result = wf.compare_modes(trials)
    assert (result["passed"], result["gate_status"]) == (False, "unmeasured_or_incomplete")
    assert result["candidate"]["workflow_conditions"]["metadata_complete_trials"] == 0
    assert result["candidate"]["counts"]["total_trials"] == 1


@pytest.mark.parametrize("field,values", [
    ("staff_role", ("pharmacist", "clerk")),
    ("staff_permission", ("assigned_patient_write", "review_only")),
    ("viewport_width", (390, 1280)),
])
def test_same_individual_sets_but_swapped_trial_conditions_do_not_pass(field, values):
    baseline, _ = wf.load_workflow_baseline()
    trials = [
        _make_trial(baseline, scenario_id=sc["id"], mode=m)
        for m in ("manual", "with_draft") for sc in baseline["scenarios"][:2]
    ]
    for trial, value in zip(trials, (*values, *reversed(values)), strict=True):
        trial[field] = value
    result = wf.compare_modes(trials)
    assert (result["passed"], result["gate_status"]) == (False, "condition_mismatch")
    assert "trial_condition_counts_mismatch" in result["reasons"]
    assert "scenario_set_mismatch" not in result["reasons"]


def test_repetition_counts_are_required_even_when_every_individual_set_matches():
    baseline, _ = wf.load_workflow_baseline()
    trials = [
        _make_trial(baseline, scenario_id=sc["id"], mode=m)
        for m in ("manual", "with_draft") for sc in baseline["scenarios"][:2]
    ]
    trials.append(dict(trials[0], trial_id="extra-manual"))
    trials.append(dict(trials[3], trial_id="extra-draft"))
    result = wf.compare_modes(trials)
    assert (result["passed"], result["gate_status"]) == (False, "condition_mismatch")
    assert "scenario_set_mismatch" not in result["reasons"]
    assert "trial_condition_counts_mismatch" in result["reasons"]


def test_equal_conditions_allow_distinct_revision_time_and_ab_ba_order():
    baseline, _ = wf.load_workflow_baseline()
    trials = [
        _make_trial(baseline, scenario_id=sc["id"], mode=m)
        for m in ("manual", "with_draft") for sc in baseline["scenarios"][:2]
    ]
    for idx, trial in enumerate(trials):
        trial.update(
            staff_role="pharmacist" if idx % 2 else "clerk",
            viewport_width=390 if idx % 2 else 1280,
            staff_permission="assigned_patient_write" if idx % 2 else "review_only",
            target_sha="a" * 40 if idx < 2 else "b" * 40,
            participant_id=f"staff-{idx % 2}",
            order_group="manual->with_draft" if idx % 2 else "with_draft->manual",
            order_index=int(idx >= 2 if idx % 2 else idx < 2),
            started_at="2026-12-28T09:00:00+09:00" if idx < 2 else "2026-12-29T00:00:00Z",
            ended_at="2026-12-28T09:05:00+09:00" if idx < 2 else "2026-12-29T00:05:00Z",
        )
    result = wf.compare_modes(trials)
    assert (result["passed"], result["gate_status"]) == (True, "comparison_ready")
    assert result["counterbalanced"] is True
    assert result["approval"] is None and result["approval_eligible"] is False


def test_invalid_failed_or_unfinished_measurement_keeps_denominator_and_critical_evidence():
    baseline, _ = wf.load_workflow_baseline()
    trials = [_make_trial(baseline, scenario_id="wf-01-routine-visit", mode=m)
              for m in ("manual", "with_draft")]
    for mode in ("manual", "with_draft"):
        for status in ("failed", "incomplete", "aborted"):
            trial = _make_trial(baseline, scenario_id="wf-02-initial-leftover", mode=mode, status=status)
            trial["ended_at"] = None
            trials.append(trial)
    result = wf.compare_modes(trials)
    assert (result["passed"], result["gate_status"]) == (False, "unmeasured_or_incomplete")
    for side in ("baseline", "candidate"):
        assert result[side]["counts"]["total_trials"] == result[side]["counts"]["attempted_trials"] == 4
        assert result[side]["rates"]["completion_rate"] == pytest.approx(1 / 4)
        assert result[side]["workflow_conditions"]["metadata_complete_trials"] == 1
    trials[-1]["critical_errors"]["wrong_patient_mix"] = 1
    blocked = wf.compare_modes(trials)
    assert (blocked["passed"], blocked["gate_status"]) == (False, "rejected_critical_error")
    assert blocked["candidate"]["counts"]["total_trials"] == 4


@pytest.mark.parametrize("problem", [
    "missing_version", "blank_version", "non_string_version", "missing_endpoint",
    "null_endpoint", "blank_endpoint", "non_string_endpoint", "duplicate_scenario",
])
def test_explicit_malformed_reference_cannot_make_a_comparison_pass(problem):
    baseline, _ = wf.load_workflow_baseline()
    trials = [_make_trial(baseline, scenario_id="wf-01-routine-visit", mode=m)
              for m in ("manual", "with_draft")]
    if problem == "missing_version":
        del baseline["baseline_version"]
    elif problem == "blank_version":
        baseline["baseline_version"] = " "
    elif problem == "non_string_version":
        baseline["baseline_version"] = 1
    elif problem == "missing_endpoint":
        del baseline["scenarios"][0]["expected_endpoint"]["endpoint_id"]
    elif problem == "null_endpoint":
        baseline["scenarios"][0]["expected_endpoint"]["endpoint_id"] = None
    elif problem == "blank_endpoint":
        baseline["scenarios"][0]["expected_endpoint"]["endpoint_id"] = " "
    elif problem == "non_string_endpoint":
        baseline["scenarios"][0]["expected_endpoint"]["endpoint_id"] = []
    else:
        baseline["scenarios"].append(baseline["scenarios"][0])
    with pytest.raises(ValueError, match="invalid_comparison_reference"):
        wf.compare_modes(trials, baseline=baseline)


def test_comparison_still_accepts_a_valid_explicit_reference_with_its_own_script():
    baseline, _ = wf.load_workflow_baseline()
    baseline = {**baseline, "baseline_version": "synthetic-custom", "scenarios": baseline["scenarios"][:1]}
    trials = [_make_trial(baseline, scenario_id="wf-01-routine-visit", mode=m)
              for m in ("manual", "with_draft")]
    assert wf.compare_modes(trials, baseline=baseline)["passed"] is True
    trials[1]["script_version"] = "1.0.0"
    assert wf.compare_modes(trials, baseline=baseline)["gate_status"] == "unmeasured_or_incomplete"


def _recognition_row(uid: str, *, status: str = "completed", source: str = "ci_mock", **values) -> dict:
    return {
        "measurement_source": source,
        "condition_key": "cond-1",
        "stage": "endpoint",
        "status": status,
        "utterance_id": uid,
        "metrics": values,
    }


def test_recognition_conditions_keep_failures_missing_and_sources_apart():
    rows = [_recognition_row(f"u{i}", edits=i, ref_chars=100, cer=i / 100) for i in range(1, 21)]
    rows.append(_recognition_row("u-failed", status="failed", edits=99, ref_chars=1, cer=99.0))
    rows.append(_recognition_row("u-real", source="real_model", edits=0, ref_chars=0, cer=None))
    mock, real = wf.aggregate_recognition_conditions(rows)
    assert (mock["attempted_count"], mock["completed_count"], mock["failed_count"]) == (21, 20, 1)
    assert mock["rates"]["cer"] == {"numerator": 210, "denominator": 2000, "rate": 0.105}
    cer = mock["distributions"]["cer"]
    assert (cer["measured_count"], cer["missing_count"]) == (20, 1)
    assert cer["median"] == pytest.approx(0.105)
    assert cer["p95"] == pytest.approx(0.19)
    assert cer["worst"] == {"value": 0.2, "utterance_id": "u20"}
    assert real["measurement_source"] == "real_model"
    assert real["silence_count"] == 1
    assert real["rates"]["cer"]["rate"] is None
    assert real["distributions"]["cer"]["p95"] is None

    with pytest.raises(ValueError, match="invalid_recognition_row"):
        wf.aggregate_recognition_conditions([_recognition_row("u", source="published")])


def test_unset_unmeasured_and_exceeded_tolerances_hold():
    unset = wf.judge_recognition_tolerances({}, critical_error_count=0, correction_seconds=1.0)
    assert unset["status"] == "hold"
    limits = {"critical_error_count_max": 0, "correction_seconds_max": 60}
    assert wf.judge_recognition_tolerances(
        limits, critical_error_count=1, correction_seconds=None,
    )["hold_reasons"] == ["critical_error_count_exceeded", "correction_seconds_unmeasured"]
    assert wf.judge_recognition_tolerances(
        limits, critical_error_count=0, correction_seconds=60,
    )["status"] == "within_tolerance"


@pytest.mark.parametrize("broken", [
    {"metrics": None}, {"condition_key": None}, {"utterance_id": ""},
    {"metrics": {"cer": float("nan")}}, {"metrics": {"edits": True}},
])
def test_malformed_recognition_rows_are_rejected(broken):
    with pytest.raises(ValueError, match="invalid_recognition_row"):
        wf.aggregate_recognition_conditions([{**_recognition_row("u"), **broken}])


def test_stages_stay_apart_and_unmeasured_counts_are_not_zero():
    rows = [{**_recognition_row("u"), "stage": stage} for stage in wf.RECOGNITION_STAGES]
    groups = wf.aggregate_recognition_conditions(rows)
    assert {g["stage"] for g in groups} == set(wf.RECOGNITION_STAGES)
    assert all(g["inserted_chars"] is None for g in groups)
    assert groups[0]["rates"]["cer"]["numerator"] is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, True])
def test_non_finite_tolerances_and_observations_hold(bad):
    limits = {"critical_error_count_max": 0, "correction_seconds_max": 60}
    observed = wf.judge_recognition_tolerances(limits, critical_error_count=0, correction_seconds=bad)
    assert observed["hold_reasons"] == ["correction_seconds_unmeasured"]
    limit = wf.judge_recognition_tolerances(
        {**limits, "correction_seconds_max": bad}, critical_error_count=0, correction_seconds=1,
    )
    assert limit["hold_reasons"] == ["correction_seconds_tolerance_unset"]


def test_recognition_counts_without_measurements_are_not_zero():
    group = wf.aggregate_recognition_conditions([_recognition_row("u")])[0]
    assert (group["no_recognition_count"], group["silence_count"]) == (None, None)
    assert (group["no_recognition_unmeasured_count"], group["silence_unmeasured_count"]) == (1, 1)
