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
    row.update(status="correct", reason=None, evidence=True, critical=[], elapsed_ms=ms, round_trips=ms // 100)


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
    lambda s: s["sessions"][0]["rows"][0].update(faults={}),
])
def test_rejects_mismatches_unstructured_input_and_missing_trials(edit):
    sheet = _sheet()
    edit(sheet)
    with pytest.raises(ValueError):
        scoring.score(sheet)
