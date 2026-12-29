"""E2 の比較は匿名の同一条件に限り、未完・未提供や重要な誤りを隠さない。"""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("score_previsit_workflows", ROOT / "scripts/development/score_previsit_workflows.py")
scoring = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scoring)


def _sheet(**options):
    config = dict(main="f932e58e3", pr="c75ecbc7c", candidate="91a05ec12", versions="main,pr,candidate", order="AB",
                  participants=2, device="phone", network="normal", guided=False, role="cover", experience="new",
                  familiarity="first", mode="automated")
    return scoring.template(config | options)


def _attempts(sheet, task, version):
    return [row for s in sheet["sessions"] if s["version"] == version for row in s["rows"] if row["task"] == task]


def _observe(row, ms):
    row.update(status="correct", reason=None, evidence=True, critical=[], elapsed_ms=ms, round_trips=ms // 100,
               return_failures=0, wrong_patient=0, lost_edits=0, omissions=0, inference_calls=0, external_sends=0)


def test_blank_keeps_every_slot_and_reverses_case_and_version_order():
    sheet = _sheet()
    sessions = sheet["sessions"]
    assert [s["case"] for s in sessions] == list("ABBAABBAABBA")
    assert [s["version"] for s in sessions[::2]] == ["main", "pr", "candidate", "candidate", "pr", "main"]
    assert [r["task"] for r in sessions[0]["rows"]] != [r["task"] for r in sessions[1]["rows"]]
    assert all(len(s["rows"]) == 13 and s["rows"][-1]["task"] == "resume" for s in sessions)
    report = scoring.score(sheet)
    assert len(report["tasks"]) == 13 and "answer" not in json.dumps(report)
    for item in report["tasks"].values():
        assert item["retest"] and item["comparisons"]["pr_to_candidate"]["reduction_fraction"] is None
        for group in item["versions"].values():
            assert group["states"] == {"not_run": 4} and group["attempts"] == 4
            assert group["measured_participants"] == group["correct"] == 0
            assert group["success_ms"]["median"] is None and group["unchecked"] == 4
            assert group["operations"]["taps"] == {"total": None, "missing": 4}


def test_matched_cases_and_people_use_medians_and_separate_resume():
    sheet = _sheet(order="BA", versions="pr,main,candidate")
    for row, ms in zip(_attempts(sheet, "12", "main"), (200, 400, 600, 800), strict=True):
        _observe(row, ms)
    for row, ms in zip(_attempts(sheet, "12", "candidate"), (100, 300, 200, 400), strict=True):
        _observe(row, ms)
    tasks = scoring.score(sheet)["tasks"]
    item = tasks["12"]
    assert item["versions"]["candidate"]["success_ms"] == {
        "n": 4, "excluded": 0, "range": [100, 400], "median": 250, "p90": 400}
    comparison = item["comparisons"]["main_to_candidate"]
    assert comparison["reduction_fraction"] == .5
    assert comparison["pairs"][0] == dict(person="1", case="A", delta_ms=100, delta_round_trips=1)
    assert tasks["resume"]["comparisons"]["main_to_candidate"]["reduction_fraction"] is None
    for row in _attempts(sheet, "12", "main"):
        _observe(row, 0)
    assert scoring.score(sheet)["tasks"]["12"]["comparisons"]["main_to_candidate"]["reduction_fraction"] is None


def test_failures_remain_in_denominator_and_critical_errors_stop_acceptance():
    sheet = _sheet()
    for row in _attempts(sheet, "04", "main"):
        _observe(row, 100)
    rows = _attempts(sheet, "04", "candidate")
    rows[0].update(status="interrupted", reason="network", elapsed_ms=21, taps=2)
    rows[1].update(status="wrong", reason=None, critical=["task_2", "common_3"], elapsed_ms=10, taps=3)
    rows[2].update(status="unavailable", reason="absent")
    _observe(rows[3], 50)
    rows[3]["faults"]["lost_reply"] = "wrong"
    item = scoring.score(sheet)["tasks"]["04"]
    result = item["versions"]["candidate"]
    assert result["attempts"] == 4 and result["correct"] == result["success_ms"]["n"] == 1
    assert result["stop_for_retest"] and result["critical"] == {"task_2": 1, "common_3": 1}
    assert result["operations"]["taps"] == {"total": 5, "missing": 2}
    assert result["reasons"] == {"network": 1, "absent": 1}
    assert result["faults"]["lost_reply"] == {"wrong": 1, "not_run": 3}
    assert item["comparisons"]["main_to_candidate"]["reduction_fraction"] is None


@pytest.mark.parametrize("edit", [
    lambda s: s["sessions"].pop(),
    lambda s: s["sessions"][0]["rows"].reverse(),
    lambda s: s["sessions"][0].update(person="任意"),
    lambda s: s["config"].update(device="任意"),
    lambda s: s["config"].update(device="desktop"),
    lambda s: s["config"].update(main=s["config"]["pr"]),
    lambda s: s.update(plan_sha256="0" * 64),
    lambda s: s["sessions"][0]["rows"][0].update(answer="自由文"),
    lambda s: s["sessions"][0]["rows"][0].update(status="correct", reason=None),
    lambda s: s["sessions"][0]["rows"][0].update(status="wrong", reason=None, taps=True),
    lambda s: s["sessions"][0]["rows"][0].update(status="wrong", reason=None, critical=["task_99"]),
    lambda s: s["sessions"][0]["rows"][0].update(status="wrong", reason=None, critical=[{}]),
    lambda s: s["sessions"][0]["rows"][0].update(faults={}),
])
def test_rejects_mismatches_unstructured_input_and_missing_trials(edit):
    sheet = _sheet()
    edit(sheet)
    with pytest.raises(ValueError):
        scoring.score(sheet)


def _complete():
    sheet = _sheet(participants=1)
    for session in sheet["sessions"]:
        for row in session["rows"]:
            row.update(dict.fromkeys(scoring.MEASURES, 0))
            _observe(row, 100)
            row["faults"] = dict.fromkeys(row["faults"], "correct")
    return sheet


def test_incomplete_sheet_blocks_each_version_and_preserves_observed_zero():
    sheet = _sheet(participants=1)
    report = scoring.score(sheet)
    assert all(v["acceptance_blocked"] and v["incomplete"] for v in report["versions"].values())
    assert all(group["acceptance_blocked"] and group["wait_ms"]["median"] is None
               for task in report["tasks"].values() for group in task["versions"].values())
    sheet = _complete()
    a, b = _attempts(sheet, "04", "candidate")
    a.update(wait_ms=0, reading_ms=None)
    b.update(wait_ms=20, reading_ms=40)
    report = scoring.score(sheet)
    group = report["tasks"]["04"]["versions"]["candidate"]
    assert group["wait_ms"] == {"n": 2, "excluded": 0, "median": 10, "range": [0, 20], "p90": 20}
    assert group["reading_ms"] == {"n": 1, "excluded": 1, "median": 40, "range": [40, 40], "p90": 40}
    assert group["incomplete"] and group["acceptance_blocked"] and not group["stop_for_retest"]
    assert report["versions"]["candidate"]["acceptance_blocked"]
    assert not report["versions"]["main"]["acceptance_blocked"]
    assert not report["tasks"]["resume"]["versions"]["candidate"]["incomplete"]
    a["reading_ms"] = 0
    assert not scoring.score(sheet)["versions"]["candidate"]["incomplete"]


def test_fault_and_resume_are_independent_of_normal_time_and_each_other():
    sheet = _complete()
    row = _attempts(sheet, "04", "candidate")[0]
    for state in ("wrong", "missed", "timeout", "interrupted", "abandoned", "unavailable", "not_run"):
        row["faults"]["lost_reply"] = state
        report = scoring.score(sheet)
        result = report["tasks"]["04"]["versions"]["candidate"]
        assert result["acceptance_blocked"] and report["versions"]["candidate"]["acceptance_blocked"]
        assert result["stop_for_retest"] == (state not in ("unavailable", "not_run"))
        assert result["success_ms"]["n"] == 2 and result["faults"]["lost_reply"][state] == 1
        assert not report["tasks"]["resume"]["versions"]["candidate"]["acceptance_blocked"]
    row["faults"]["lost_reply"] = "correct"
    resume = _attempts(sheet, "resume", "candidate")[0]
    for field in ("critical", "wrong_patient", "lost_edits", "omissions", "return_failures",
                  "inference_calls", "external_sends"):
        before = resume[field]
        resume[field] = ["common_1"] if field == "critical" else 1
        report = scoring.score(sheet)
        assert report["versions"]["candidate"]["stop_for_retest"]
        assert report["tasks"]["resume"]["versions"]["candidate"]["acceptance_blocked"]
        assert not report["tasks"]["04"]["versions"]["candidate"]["acceptance_blocked"]
        resume[field] = None
        assert scoring.score(sheet)["versions"]["candidate"]["incomplete"]
        resume[field] = before


def test_resume_timing_requires_explicit_safety_checks_for_every_pair():
    sheet = _sheet()
    for version, elapsed in (("main", 100), ("candidate", 50)):
        for row in _attempts(sheet, "resume", version):
            row.update(dict.fromkeys(scoring.MEASURES, 0))
            _observe(row, elapsed)
    for field in ("return_failures", "wrong_patient", "lost_edits", "omissions", "inference_calls", "external_sends"):
        row = _attempts(sheet, "resume", "candidate")[0]
        for value in (1, None):
            row[field] = value
            result = scoring.score(sheet)["tasks"]["resume"]
            group = result["versions"]["candidate"]
            assert group["attempts"] == group["correct"] == 4 and group["acceptance_blocked"]
            assert group["success_ms"]["n"] == 3 and group["success_ms"]["excluded"] == 1
            assert group["wait_ms"]["n"] == group["reading_ms"]["n"] == 4
            comparison = result["comparisons"]["main_to_candidate"]
            assert comparison["reduction_fraction"] is None
            assert sum(pair["delta_ms"] is None for pair in comparison["pairs"]) == 1
            assert sum(pair["delta_round_trips"] is None for pair in comparison["pairs"]) == 1
        row[field] = 0
    assert scoring.score(sheet)["tasks"]["resume"]["comparisons"]["main_to_candidate"]["reduction_fraction"] == .5
