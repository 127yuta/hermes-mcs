"""Q19・U01の合成試行。失敗を除いた分母や合成時間による達成表示を防ぐ。"""
from io import StringIO
import json
from pathlib import Path
import sys

import pytest

from scripts.development import score_rx_entry as scoring


def trial(case="B", **changes):
    row = scoring.template(case)
    row.update(source="dom", role="clerk", device="desktop", browser="chrome", width=1440, height=900,
               input="keyboard", phase="first", order="AB", version="before", outcome="correct", elapsed_ms=50000,
               wait_ms=2000, corrected_fields=2, keys=5, characters=4, taps=0, reviews=1, safety_checks=0,
               scrolls=2, reentries=0, hesitations=0, fatigue=1, retakes=0, extra_pages=0)
    if case == "C":
        row.update(reason="camera_denied", fallback=True)
    elif row["medium"] in scoring.QR:
        row.update(complete_ms=5000, corrected_ms=15000, matched_after=0)
    return {**row, **changes}


def unavailable(outcome="unreachable"):
    row = trial()
    return {**row, **dict.fromkeys((*scoring.COUNTS, *scoring.TIMES, "matched_after", "fatigue")),
            "outcome": outcome, "reason": "unavailable"}


def test_8_direct_1_interruption_and_1_fallback_are_ten_starts(db):
    before = db.total_changes
    rows = [trial()] * 8 + [
        trial(outcome="interrupted", reason="cancelled", elapsed_ms=23000),
        trial(fallback=True, reason="unreadable", retakes=2, matched_after=None, complete_ms=None,
              wait_ms=40000, corrected_ms=75000, elapsed_ms=90000)]
    result, = scoring.summarize(rows)
    assert result["started"] == 10 and result["correct_rate"] == 9 / 10
    assert result["qr"]["correct_rate"] == 8 / 10 and result["fallbacks"] == 1
    assert result["interruptions"] == {"cancelled": 1}
    assert result["correct_ms"]["n"] == 9 and result["correct_ms"]["values"][-1] == 90000
    assert result["other_ms"]["values"] == [23000]
    assert result["workload"]["wait_ms"]["n"] == 10
    assert db.total_changes == before
    assert db.execute("SELECT COUNT(*) FROM pharmacy_rx_entry_stats").fetchone()[0] == 0


def test_wrong_completion_never_counts_as_correct_and_no_attempt_is_not_a_failure():
    rows = [trial()] * 8 + [trial(outcome="wrong", reason="mistake", incidents=["wrong_strength"]),
                           trial(outcome="interrupted", reason="network"), unavailable(), unavailable("not_run")]
    group, = scoring.summarize(rows)
    assert group["correct_rate"] == 8 / 10
    assert group["outcomes"] == {"correct": 8, "wrong": 1, "interrupted": 1, "failed": 0,
                                 "unreachable": 1, "not_run": 1}
    assert group["safety_stop"] and group["incidents"] == {"wrong_strength": 1}
    assert group["other_ms"]["n"] == 2


def test_continuations_retries_and_the_final_result_are_three_different_measures():
    rows = [trial(extra_pages=2), trial(matched_after=1, retakes=1), trial(matched_after=2, retakes=2),
            trial(matched_after=None, complete_ms=None, outcome="failed", reason="unreadable", retakes=2)]
    group, = scoring.summarize(rows)
    assert (group["started"], group["qr"]["first"], group["qr"]["within_one_retake"]) == (4, 1, 2)
    assert group["qr"]["first_rate"] == .25 and group["qr"]["within_one_rate"] == .5
    assert group["qr"]["correct_rate"] == .75 and group["qr"]["complete_ms"]["missing"] == 1
    assert group["workload"]["retakes"]["values"] == [0, 1, 2, 2]
    assert group["workload"]["extra_pages"]["values"] == [0, 0, 0, 2]
    assert len(group["trials"]) == 4


def test_empty_unreachable_and_no_correct_attempts_are_not_timed_as_zero():
    assert scoring.report([])["groups"] == []
    blocked, = scoring.summarize([unavailable()])
    assert blocked["started"] == 0 and blocked["correct_rate"] is None and blocked["qr"]["first_rate"] is None
    failed, = scoring.summarize([trial(outcome="failed", reason="validation", elapsed_ms=None)])
    assert failed["correct_rate"] == 0 and failed["correct_ms"]["median"] is failed["correct_ms"]["p90"] is None
    assert failed["other_ms"]["missing"] == 1
    pair, = scoring.report([unavailable(), trial(version="after")])["comparisons"]
    assert pair["reason"] == "unreachable" and pair["speed_target_met"] is None


def test_nearest_rank_includes_ties_and_uses_only_measured_correct_attempts():
    rows = [trial("D", elapsed_ms=t, wait_ms=0) for t in (2, 1, 9, 2, 4, 6, 5, 9, 8, 50, 12, None)]
    rows.append(trial("D", outcome="wrong", reason="mistake", elapsed_ms=60000))
    group, = scoring.summarize(rows)
    assert group["qr"] is None and "trials" not in group
    assert group["correct_ms"] == {"n": 11, "missing": 1, "median": 6, "p90": 12}
    assert group["other_ms"]["values"] == [60000]


def paired(*, source="field", n=10, old=50000, new=40000, **conditions):
    return [trial("D", source=source, version=version, elapsed_ms=duration, wait_ms=0, **conditions)
            for version, duration in (("before", old), ("after", new)) for _ in range(n)]


def test_order_reversal_and_cohorts_cannot_cancel_each_other_out():
    # すべて架空の測定値。現場票を読む経路だけを試す。
    rows = paired() + paired(order="BA", old=40000, new=50000) + paired(role="pharmacist", new=47000)
    report = scoring.report(rows)
    verdicts = {(r["role"], r["order"]): (r["reduction_pct"], r["speed_target_met"]) for r in report["comparisons"]}
    assert verdicts == {("clerk", "AB"): (20, True), ("clerk", "BA"): (-25, False), ("pharmacist", "AB"): (6, False)}
    assert len(report["groups"]) == 6


@pytest.mark.parametrize("changes,reason", [
    ({"n": 9}, "small_sample"), ({"old": 0}, "zero_baseline"), ({"new": None}, "unmeasured"),
    ({"source": "dom"}, "not_field"), ({"source": "browser"}, "not_field"), ({"source": "prototype"}, "not_field"),
])
def test_synthetic_or_insufficient_observations_cannot_claim_a_time_saving(changes, reason):
    comparison, = scoring.report(paired(**changes))["comparisons"]
    assert comparison["reason"] == reason
    assert comparison["reduction_pct"] is None and comparison["speed_target_met"] is None


@pytest.mark.parametrize("problem", ["accuracy_down", "p90_up", "safety_stop"])
def test_a_better_median_does_not_cancel_regressions(problem):
    rows = paired()
    if problem == "accuracy_down":
        rows.append({**rows[-1], "outcome": "wrong", "reason": "mistake"})
    elif problem == "p90_up":
        rows[-1]["elapsed_ms"] = rows[-2]["elapsed_ms"] = 51000
    else:
        rows[-1]["incidents"] = ["duplicate"]
    comparison, = scoring.report(rows)["comparisons"]
    assert comparison["reduction_pct"] == 20 and comparison["speed_target_met"] is False
    assert comparison["reason"] == problem


def test_case_defaults_and_other_input_routes_stay_separate():
    rows = [trial(case) for case in ("A", "B", "C", "D", "E7", "E14", "F", "G", "H", "I", "J")]
    assert [row["medium"] for row in rows] == ["handbook"] * 3 + ["manual", "copy", "copy"] + ["handbook"] * 4 + ["manual"]
    assert [row["goal"] for row in rows] == ["create"] * 9 + ["link", "edit"]
    rows.extend([trial(medium="paper"), trial(device="phone", width=390, height=844, input="touch"),
                 trial(phase="practiced"), trial(input="assistive"), trial(source="field"), trial(browser="safari")])
    assert len(scoring.summarize(rows)) == len(rows)


@pytest.mark.parametrize("changes", [
    {"patient_id": 10}, {"actor": 10}, {"image": "synthetic"}, {"reason": "Q19PRIVATE"}, {"incidents": ["private"]},
    {"keys": True}, {"taps": -1}, {"elapsed_ms": 1800000000000}, {"width": 0}, {"case": "Z"}, {"fallback": 1},
    {"elapsed_ms": 14999}, {"wait_ms": 51000}, {"matched_after": 1}, {"corrected_ms": 2000},
    {"outcome": "interrupted"}, {"outcome": "unreachable", "reason": "unavailable"}, {"medium": "manual"},
])
def test_invalid_observations_are_rejected_without_the_contents(changes):
    with pytest.raises(ValueError, match="^invalid observation 2$"):
        scoring.report([trial(), {**trial(), **changes}])


def test_cli_blank_form_valid_stream_and_malformed_or_duplicate_keys(monkeypatch, capsys):
    assert scoring.main(["--template", "I"]) == 0
    empty = json.loads(capsys.readouterr().out)
    assert empty == scoring.template("I") and empty["elapsed_ms"] is None
    row = json.dumps(trial())
    monkeypatch.setattr(sys, "stdin", StringIO(row + "\n" + row + "\n"))
    assert scoring.main([]) == 0
    assert json.loads(capsys.readouterr().out)["groups"][0]["started"] == 2
    for bad in (json.dumps(empty), "Q19PRIVATE", '{"reason":"Q19PRIVATE",' + row[1:], json.dumps(trial(name="Q19PRIVATE"))):
        monkeypatch.setattr(sys, "stdin", StringIO(row + "\n" + bad))
        assert scoring.main([]) == 2
        out, err = capsys.readouterr()
        assert not out and "Q19PRIVATE" not in err


def test_denied_camera_can_end_in_manual_success_or_started_failure_but_not_qr_success():
    finished = trial("C", fallback=True, reason="camera_denied", elapsed_ms=90000, wait_ms=30000)
    failed = trial("C", fallback=False, reason="camera_denied", outcome="failed", elapsed_ms=40000)
    group, = scoring.summarize([finished, failed])
    assert group["started"] == 2 and group["outcomes"]["failed"] == 1
    assert group["fallbacks"] == 1 and group["correct_rate"] == .5
    assert group["qr"]["first"] == group["qr"]["correct_without_fallback"] == group["qr"]["correct_rate"] == 0
    assert group["correct_ms"]["values"] == [90000] and group["other_ms"]["values"] == [40000]
    with pytest.raises(ValueError, match="invalid observation 1"):
        scoring.report([{**finished, "fallback": False}])


@pytest.mark.parametrize("row", [
    trial("C", matched_after=0), trial("C", retakes=1), trial("C", complete_ms=5000), trial("C", extra_pages=1),
    trial("C", reason="unreadable"), trial("C", medium="manual"), trial("C", outcome="unreachable", fallback=False),
    trial("A", complete_ms=None, matched_after=None), trial("B", matched_after=False), trial("B", matched_after=2, retakes=1),
    trial("D", reason="camera_denied"), trial("E14", medium="manual"), trial("D", extra_pages=1),
    trial("H", fallback=True, reason="network"), trial("I", fallback=True, reason="camera_denied", matched_after=None,
                                                       complete_ms=None),
    trial("I", create_requests=1), trial("J", goal="create"), trial("J", medium="copy"),
    trial("J", update_requests=0), trial("J", create_requests=1), trial("D", goal="edit"),
    trial("F", selects="1"), trial("F", clicks=True), trial("F", scroll_px=-1), trial("F", tabs=1800000000000),
])
def test_invalid_route_or_optional_measurement_is_rejected(row):
    with pytest.raises(ValueError, match="invalid observation 1"):
        scoring.summarize([row])


def test_old_browser_counts_and_saved_edit_survive_without_treating_missing_as_zero():
    sheet = json.loads((Path(__file__).resolve().parents[2] / "evaluation/rx_entry_cases.json").read_text(encoding="utf-8"))
    for case, spec in sheet["cases"].items():
        blank = scoring.template(case)
        assert (blank["medium"], blank["goal"]) == (spec["medium"], spec["goal"])
    old, = sheet["cases"]["F"]["baseline"]
    values = {k: v for k, v in old.items() if k in scoring.COUNTS}
    row = trial("F", source="browser", role="pharmacist", input="mouse", scrolls=None, **values)
    legacy = {k: v for k, v in row.items() if k not in scoring.ADDED_COUNTS}
    measured, = scoring.summarize([legacy, row])
    assert measured["correct_rate"] == 1 and measured["started"] == 2
    for field, expected in (("clicks", 13), ("selects", 1), ("scroll_px", 26713)):
        stat = measured["workload"][field]
        assert stat["missing"] == 1 and stat["values"] == [expected]
    assert measured["workload"]["scrolls"]["missing"] == 2
    assert measured["workload"]["keys"]["values"] == [12, 12]
    assert "clicks" not in legacy
    edited, = scoring.summarize([trial("J", create_requests=0, update_requests=1)])
    assert edited["goal"] == "edit" and edited["medium"] == "manual" and edited["qr"] is None
    assert edited["workload"]["update_requests"]["values"] == [1]
