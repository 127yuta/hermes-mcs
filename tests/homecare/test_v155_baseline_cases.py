"""Validate the hand-computed synthetic baseline cases of #1812.

The expectations in the fixture are hand-computed constants. This suite checks
their internal consistency with independent datetime arithmetic. It never calls
product code, so a wrong answer in the fixture cannot be reproduced here by
reusing the implementation under test.
"""
import json
from datetime import date, timedelta
from pathlib import Path

FIXTURE = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "v155_baseline_cases.json").read_text("utf-8"))


def day(iso):
    return date.fromisoformat(iso)


def dose_day(dose):
    return day(dose.split(" ")[0])


def test_fixture_is_synthetic_and_ordered():
    assert FIXTURE["synthetic"] is True
    assert FIXTURE["case_order"] == ["A", "B", "E", "C", "D", "F"]
    assert len(set(FIXTURE["case_order"])) == 6


def test_case_a_supply_arithmetic_is_consistent():
    line = FIXTURE["lines"]["A"]
    hand = line["hand_computed"]
    assert hand["total_doses"] == hand["doses_per_day"] * line["days"] == 56
    assert hand["total_quantity"] == hand["total_doses"]
    assert hand["on_hand"]["tablets"] == hand["on_hand"]["days"] * hand["doses_per_day"] == 14
    assert hand["dispensing_plan"]["tablets"] == hand["dispensing_plan"]["days"] * hand["doses_per_day"] == 42


def test_case_a_coverage_chain_has_no_gap_or_overlap():
    hand = FIXTURE["lines"]["A"]["hand_computed"]
    on_hand_last = dose_day(hand["on_hand"]["covers_last_dose"])
    dispensing_first = dose_day(hand["dispensing_plan"]["covers_first_dose"])
    assert dispensing_first == on_hand_last + timedelta(days=1)
    on_hand_first = dose_day(hand["on_hand"]["covers_first_dose"])
    assert on_hand_last == on_hand_first + timedelta(days=hand["on_hand"]["days"] - 1)
    dispensing_last = dose_day(hand["dispensing_plan"]["covers_last_dose"])
    assert dispensing_last == dispensing_first + timedelta(days=hand["dispensing_plan"]["days"] - 1)
    # Runout is the first timing after the last covered evening dose.
    assert hand["runout_without_more_dispensing"] == "2027-02-12 morning"
    assert day("2027-02-12") == dispensing_last + timedelta(days=1)


def test_course_end_dates_match_hand_computed_values():
    line_a = FIXTURE["lines"]["A"]
    start = day(line_a["started_on"])
    assert dose_day(line_a["hand_computed"]["course_last_dose"]) == start + timedelta(days=line_a["days"] - 1)
    line_c = FIXTURE["lines"]["C"]
    start_c = day(line_c["started_on"])
    assert dose_day(line_c["hand_computed"]["course_last_dose"]) == start_c + timedelta(days=line_c["days"] - 1)
    assert line_c["hand_computed"]["total_doses"] == line_c["days"] == 3
    line_f = FIXTURE["lines"]["F"]
    start_f = day(line_f["started_on"])
    assert dose_day(line_f["hand_computed"]["course_last_dose"]) == start_f + timedelta(days=line_f["days"] - 1)


def test_previous_and_current_line_sets_keep_f_out_of_current():
    assert FIXTURE["prescriptions"]["current"]["lines"] == ["A", "B", "E", "C", "D"]
    assert "F" in FIXTURE["prescriptions"]["previous"]["lines"]
    assert "F" not in FIXTURE["prescriptions"]["current"]["lines"]
    assert FIXTURE["lines"]["F"]["in_current"] is False
    assert FIXTURE["answers"]["F_rows_in_current"] == 0
    assert FIXTURE["answers"]["rows_in_current"] == len(FIXTURE["answers"]["current_row_order"]) == 5


def test_pack_change_counts_once_for_b_and_e():
    assert FIXTURE["lines"]["B"]["hand_computed"]["change_events_with_E"] == 1
    assert FIXTURE["lines"]["E"]["hand_computed"]["change_events_with_B"] == 1
    assert FIXTURE["answers"]["pack_change_events_BE"] == 1
    pack = FIXTURE["lines"]["B"]["pack"]
    assert pack["one_pack_with"] == ["E"]
    # The boundary dose is the 4th dose of the course: 1/9 morning+evening, 1/10 morning, then 1/10 evening.
    assert FIXTURE["lines"]["B"]["hand_computed"]["pack_boundary_dose_index"] == 4
    assert pack["separate_from_dose"] == "2027-01-10 evening"


def test_visit_ids_are_unique_and_dates_parse():
    items = FIXTURE["visits"]["items"]
    ids = [item["id"] for item in items]
    assert len(ids) == len(set(ids))
    for item in items:
        day(item["visit_date"])
    am = next(item for item in items if item["id"] == "v155-visit-am")
    pm = next(item for item in items if item["id"] == "v155-visit-pm")
    assert am["visit_date"] == pm["visit_date"] and am["start_time"] < pm["start_time"]


def test_report_cases_cover_required_states_and_denominators():
    states = next(item for item in FIXTURE["report_cases"]["items"] if item["id"] == "v155-report-states")
    assert states["states"] == ["confirmed", "draft", "no_record"]
    ids = [item["id"] for item in FIXTURE["report_cases"]["items"]]
    assert len(ids) == len(set(ids)) == 4
    for key in ("v1921_all_visits", "v1924_remaining", "v1927_facts"):
        assert key in FIXTURE["report_cases"]["denominators"]


def test_measurement_points_are_shared_and_unmeasured_is_not_zeroed():
    points = FIXTURE["measurement"]["measurement_points"]
    ids = [point["id"] for point in points]
    assert len(ids) == len(set(ids))
    targets = FIXTURE["measurement"]["observation_targets"]
    target_ids = [target["id"] for target in targets]
    assert len(target_ids) == len(set(target_ids)) == 6
    unmeasured = FIXTURE["measurement"]["unmeasured"]
    # Every observation target has an explicit unmeasured entry; nothing is silently treated as zero.
    assert len(unmeasured) == len(targets)
    for target in targets:
        assert any(target["id"] in entry for entry in unmeasured)


def test_reuse_map_points_at_sections_that_exist():
    for key in ("v1906", "v1911", "v1921", "v1924", "v1927", "v1942"):
        for section in FIXTURE["reuse"][key]:
            assert section in FIXTURE, section


def test_drug_keys_and_names_are_unique_per_line():
    keys = [FIXTURE["lines"][c]["drug_key"] for c in FIXTURE["case_order"]]
    names = [FIXTURE["lines"][c]["drug_name"] for c in FIXTURE["case_order"]]
    assert len(keys) == len(set(keys))
    assert len(names) == len(set(names))
