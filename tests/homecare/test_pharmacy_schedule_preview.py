"""服用予定の変更前後プレビューと適用前再照合（#1782）の完全合成試験。

DB・実処方・外部通信を使わず、純粋計算の入出力だけを検証する。
"""
from __future__ import annotations

from copy import deepcopy
import json
from unittest import TestCase

from homecare_records import InvalidFields
import pharmacy_schedule_preview as preview_module

SCHEDULE_KEYS = {"status", "starts_on", "ends_on", "first_dose", "last_dose", "dosing_days", "planned_doses"}
DIFF_KEYS = {"added_doses", "removed_doses", "unchanged_dose_count", "comparison_status", "previous_end_diff_days"}


def line(position=1, rp_no=1, **overrides):
    row = {
        "position": position,
        "rp_no": rp_no,
        "row_uid": f"row-{position}",
        "drug_name": f"合成薬{position}",
        "code_system": "yj",
        "drug_code": f"9900000{position:03d}",
        "line_kind": "regular",
        "direction": {"form": "1", "supplements": []},
        "timings": ["morning", "evening"],
        "per_day": 2,
        "days": 28,
        "started_on": "2026-01-10",
        "extension": {"fixed_end": None, "findings": []},
        "basis": {"previous_ended_on": "2026-01-09"},
    }
    row.update(overrides)
    return row


def state(lines, **extra):
    return {"lines": lines, "instructions": [], "groups": [], **extra}


def operation(kind="days", *, positions=(), rp_nos=(1,), row_uids=(), drug_keys=(), value=None, days_input="prescription_days"):
    return {
        "kind": kind,
        "targets": {"positions": list(positions), "rp_nos": list(rp_nos), "row_uids": list(row_uids), "drug_keys": list(drug_keys)},
        "value": value or {},
        "days_input": days_input,
    }


def build(before_lines, after_lines, op=None, **state_extra):
    op = op or operation()
    before = state(before_lines, **state_extra)
    after = state(after_lines, **state_extra)
    return preview_module.build_schedule_preview(before, after, operation=op)


class PharmacySchedulePreviewTests(TestCase):
    def test_supply_inputs_are_separate_and_do_not_shorten_the_schedule(self):
        base = line(on_hand_days=7, dispensing_plan_days=21)
        before_input = state([base], patient_id=10)
        after_input = state([deepcopy(base)], patient_id=10)
        original = deepcopy((before_input, after_input))
        result = preview_module.build_schedule_preview(
            before_input, after_input,
            operation=operation(days_input="dispensing_plan_days", value={"days": 21}))
        self.assertEqual((before_input, after_input), original)
        row = result["lines"][0]
        self.assertEqual((row["position"], row["decision"], row["diff"]["comparison_status"]), (1, "eligible", "same"))
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"], row["after"]["dosing_days"]), (56, 56, 28))
        self.assertEqual((row["after"]["starts_on"], row["after"]["ends_on"]), ("2026-01-10", "2026-02-06"))
        inputs = row["input"]["after"]["days_inputs"]
        self.assertEqual((inputs["prescription_days"], inputs["on_hand_days"], inputs["dispensing_plan_days"], inputs["effective_days"]), (28, 7, 21, None))
        self.assertEqual(row["diff"]["previous_end_diff_days"], 1)
        self.assertEqual(set(row["before"]), SCHEDULE_KEYS)
        self.assertEqual(set(row["after"]), SCHEDULE_KEYS)
        self.assertEqual(set(row["diff"]), DIFF_KEYS)
        self.assertTrue(result["auto_applicable"])

    def test_confirmed_effective_days_shorten_but_unconfirmed_shortening_is_held(self):
        confirmed_after = line(effective_days=21, effective_days_confirmed=True)
        confirmed = build([line()], [confirmed_after], op=operation(days_input="effective_days", value={"days": 21}))
        row = confirmed["lines"][0]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"], row["after"]["ends_on"]), (56, 42, "2026-01-30"))
        self.assertEqual((len(row["diff"]["removed_doses"]), row["diff"]["added_doses"], row["diff"]["comparison_status"]), (14, [], "changed"))
        self.assertEqual(row["diff"]["removed_doses"][0], {"date": "2026-01-31", "timing": "morning"})
        self.assertEqual(row["diff"]["removed_doses"][-1], {"date": "2026-02-06", "timing": "evening"})
        self.assertEqual(len({(dose["date"], dose["timing"]) for dose in row["diff"]["removed_doses"]}), 14)
        self.assertEqual(row["decision"], "eligible")

        unconfirmed_after = line(days=21, effective_days=21)
        unconfirmed = build([line()], [unconfirmed_after], op=operation(days_input="effective_days", value={"days": 21}))
        row = unconfirmed["lines"][0]
        self.assertEqual((row["after"]["planned_doses"], row["diff"]["comparison_status"]), (42, "changed"))
        self.assertEqual(row["decision"], "hold")
        self.assertIn("effective_days_unconfirmed", row["reasons"])
        self.assertNotIn("unconfirmed_shortening_basis", row["reasons"])
        self.assertFalse(unconfirmed["auto_applicable"])

    def test_unconfirmed_effective_days_field_does_not_block_an_ordinary_prescription_days_change(self):
        after = line(days=21, effective_days=18)
        result = build([line()], [after], op=operation(value={"days": 21}))
        row = result["lines"][0]
        self.assertEqual((row["decision"], row["after"]["planned_doses"]), ("eligible", 42))
        self.assertNotIn("effective_days_unconfirmed", row["reasons"])
        self.assertTrue(result["auto_applicable"])

    def test_same_total_still_keeps_a_morning_to_evening_change(self):
        before = line(days=7, timings=["morning"], per_day=1)
        after = line(days=7, timings=["evening"], per_day=1)
        result = build([before], [after], op=operation("line", positions=(1,), rp_nos=()))
        row = result["lines"][0]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (7, 7))
        self.assertEqual((len(row["diff"]["added_doses"]), len(row["diff"]["removed_doses"]), row["diff"]["unchanged_dose_count"]), (7, 7, 0))
        self.assertEqual(row["diff"]["added_doses"][0], {"date": "2026-01-10", "timing": "evening"})
        self.assertEqual(row["diff"]["removed_doses"][0], {"date": "2026-01-10", "timing": "morning"})
        self.assertEqual(row["diff"]["comparison_status"], "changed")

    def test_fixed_end_is_not_moved_and_an_earlier_first_dose_stops_the_automatic_plan(self):
        fixed = "2026-01-12"
        before = line(days=3, first_timing="evening", extension={"fixed_end": fixed, "findings": []})
        after = line(days=3, first_timing="morning", extension={"fixed_end": fixed, "findings": []})
        result = build([before], [after], op=operation("started_on", rp_nos=(1,)))
        row = result["lines"][0]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (5, 6))
        self.assertEqual(row["diff"]["added_doses"], [{"date": "2026-01-10", "timing": "morning"}])
        self.assertEqual((row["input"]["before"]["fixed_end"], row["input"]["after"]["fixed_end"]), (fixed, fixed))
        self.assertEqual(row["decision"], "hold")
        self.assertIn("earlier_start_adds_dose", row["reasons"])
        self.assertNotIn("fixed_end_moved", row["reasons"])

        moved_after = line(days=3, first_timing="morning", extension={"fixed_end": "2026-01-11", "findings": []})
        moved = build([before], [moved_after], op=operation("started_on", rp_nos=(1,)))
        self.assertIn("fixed_end_moved", moved["lines"][0]["reasons"])

    def test_interval_with_no_day_unit_never_treats_new_days_as_calendar_days(self):
        before = line(days=14, interval_days=2, extension={"fixed_end": "2026-02-06", "findings": []})
        result = build([before], [dict(before, days=28)], op=operation("line"))
        row, = result["lines"]
        self.assertEqual((row["before"]["dosing_days"], row["after"]["dosing_days"]), (14, 14))
        self.assertIn("manual_input_conflict", row["reasons"])
        self.assertFalse(result["auto_applicable"])

    def test_new_overlap_with_a_future_stop_holds_only_the_changed_line(self):
        for reason in ("stop", "total"):
            with self.subTest(reason=reason):
                finding = {"kind": "medication-change", "reference": "synthetic-change", "reasons": [reason], "timing": None,
                           "starts_on": "2026-01-20", "ends_on": None}
                before_first, before_other = line(days=7), line(2, 2, days=7)
                after_first = line(days=14, extension={"fixed_end": None, "findings": [finding]})
                after_other = line(2, 2, days=7)
                result = build([before_first, before_other], [after_first, after_other])
                first, other = result["lines"]
                self.assertEqual(first["decision"], "hold")
                self.assertIn("schedule_intersection_new", first["reasons"])
                self.assertEqual((other["decision"], other["diff"]["comparison_status"], other["reasons"]),
                                 ("outside_scope", "same", []))


    def test_unreadable_history_is_not_cancelled_out_or_applied_to_other_rows(self):
        finding = {"kind": "changes", "reasons": ["history_unchecked"]}
        uncertain = line(extension={"findings": [finding]})
        outside = line(2, 2, line_kind="prn")
        for before, after in ((uncertain, line()), (line(), uncertain), (uncertain, uncertain)):
            result = build([before, outside], [after, outside])
            first, second = result["lines"]
            self.assertEqual(first["decision"], "hold")
            self.assertIn("history_unchecked", first["reasons"])
            self.assertEqual(second["decision"], "outside_scope")
            self.assertEqual(second["diff"]["comparison_status"], "excluded")
            self.assertFalse(result["auto_applicable"])

    def test_many_rows_keep_their_own_dose_differences(self):
        before_rows = [line(i, (i - 1) // 2 + 1, days=14) for i in range(1, 61)]
        after_rows = [line(i, (i - 1) // 2 + 1, days=21) for i in range(1, 61)]
        result = build(before_rows, after_rows, op=operation(rp_nos=list(range(1, 31)), value={"days": 21}))
        json.dumps(result, ensure_ascii=False)
        self.assertEqual(len(result["lines"]), 60)
        for row in result["lines"]:
            with self.subTest(position=row["position"]):
                self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (28, 42))
                self.assertEqual((len(row["diff"]["added_doses"]), len(row["diff"]["removed_doses"])), (14, 0))
                self.assertEqual(row["diff"]["added_doses"][0], {"date": "2026-01-24", "timing": "morning"})
                self.assertEqual(row["diff"]["added_doses"][-1], {"date": "2026-01-30", "timing": "evening"})

    def test_unresolved_comparison_is_never_reported_as_no_difference(self):
        base = line(started_on=None)
        result = build([base], [deepcopy(base)])
        row = result["lines"][0]
        self.assertEqual((row["before"]["status"], row["after"]["status"], row["diff"]["comparison_status"]), ("unresolved", "unresolved", "unresolved"))
        self.assertEqual(row["decision"], "hold")
        self.assertIn("comparison_unresolved", row["reasons"])
        self.assertIsNone(row["diff"]["previous_end_diff_days"])

    def test_mixed_day_groups_change_only_their_target_and_new_matches_stay_unselected(self):
        target = line(1, 1, days=14)
        unrelated = line(2, 2, days=7)
        new_match_before = line(3, 3, started_on=None, days=28)
        new_match_after = line(3, 3, started_on="2026-01-10", days=28)
        after_target = line(1, 1, days=21)
        result = build([target, unrelated, new_match_before], [after_target, deepcopy(unrelated), new_match_after],
                       op=operation(rp_nos=(1,), value={"days": 21}))
        rows = {row["position"]: row for row in result["lines"]}
        self.assertEqual(rows[1]["decision"], "eligible")
        self.assertEqual((rows[1]["before"]["planned_doses"], rows[1]["after"]["planned_doses"]), (28, 42))
        self.assertEqual(rows[2]["diff"]["comparison_status"], "same")
        self.assertEqual(rows[3]["diff"]["comparison_status"], "unresolved")
        self.assertEqual([row["position"] for row in result["newly_eligible_lines"]], [3])
        self.assertEqual(rows[3]["decision"], "outside_scope")
        self.assertIn("comparison_unresolved", rows[3]["reasons"])
        self.assertNotIn("added_after_selection", rows[3]["reasons"])

    def test_shared_rp_holds_partial_selection_and_divergent_changed_shared_fields(self):
        before_rows = [line(1, 1), line(2, 1)]

        partial_after = [line(1, 1, days=21), line(2, 1)]
        partial = build(before_rows, partial_after, op=operation(positions=(1,), rp_nos=(), value={"days": 21}))
        rows = {row["position"]: row for row in partial["lines"]}
        self.assertEqual(rows[1]["decision"], "hold")
        self.assertIn("shared_rp", rows[1]["reasons"])
        self.assertIn("shared_scope_changed", rows[1]["reasons"])
        self.assertEqual(rows[2]["decision"], "outside_scope")
        self.assertEqual(partial["target_groups"][0]["status"], "hold")
        self.assertFalse(partial["auto_applicable"])
        self.assertEqual((partial["summary"]["target_line_count"], partial["summary"]["held_line_count"],
                          partial["summary"]["continued_target_count"], partial["summary"]["dropped_target_count"]), (1, 1, 0, 1))

        divergent_after = [line(1, 1, days=14), line(2, 1, days=21)]
        divergent = build(before_rows, divergent_after,
                          op=operation(positions=(1, 2), rp_nos=(), value={"days": 21}))
        self.assertEqual([row["decision"] for row in divergent["lines"]], ["hold", "hold"])
        for row in divergent["lines"]:
            self.assertIn("shared_scope_changed", row["reasons"])
            self.assertNotIn("shared_rp", row["reasons"])
        self.assertEqual(divergent["target_groups"][0]["status"], "hold")
        self.assertFalse(divergent["auto_applicable"])
        self.assertEqual((divergent["summary"]["held_line_count"], divergent["summary"]["continued_target_count"],
                          divergent["summary"]["dropped_target_count"]), (2, 0, 1))

        consistent_after = [line(1, 1, days=21), line(2, 1, days=21)]
        consistent = build(before_rows, consistent_after,
                           op=operation(positions=(1, 2), rp_nos=(), value={"days": 21}))
        self.assertEqual([row["decision"] for row in consistent["lines"]], ["eligible", "eligible"])
        self.assertTrue(consistent["auto_applicable"])

    def test_added_and_removed_lines_are_not_partial_automatic_targets(self):
        before_rows = [line(1, 1), line(2, 2)]
        after_rows = [line(3, 3)]
        result = build(before_rows, after_rows, op=operation(rp_nos=(1,)))
        rows = {row["position"]: row for row in result["lines"]}
        self.assertEqual((rows[1]["diff"]["comparison_status"], rows[1]["decision"]), ("removed", "excluded"))
        self.assertIn("target_missing_after", rows[1]["reasons"])
        self.assertEqual((rows[3]["diff"]["comparison_status"], rows[3]["decision"]), ("added", "outside_scope"))
        self.assertIn("added_after_selection", rows[3]["reasons"])

    def test_previous_end_difference_uses_only_after_first_dose_and_confirmed_previous_end(self):
        for reason in ("period_conflict", "previous_period_unknown", "explicit_end_mismatch", "previous_days_invalid",
                       "substituted_date_forbidden", "previous_period_reversed"):
            with self.subTest(reason=reason):
                result = build([line()], [line(reasons=[reason])])
                self.assertIsNone(result["lines"][0]["diff"]["previous_end_diff_days"])
        for previous, expected in (("2026-01-09", 1), ("2026-01-10", 0), ("2026-01-11", -1)):
            row = line(basis={"previous_ended_on": previous})
            result = build([row], [deepcopy(row)])
            self.assertEqual(result["lines"][0]["diff"]["previous_end_diff_days"], expected)
        no_basis = line(basis={}, issued_on="2026-01-10")
        result = build([no_basis], [deepcopy(no_basis)], patient_id=7, issued_on="2026-01-10")
        self.assertIsNone(result["lines"][0]["diff"]["previous_end_diff_days"])
        for basis in ({"previous_ended_on": "2026-01-09", "previous_period_confirmed": False},
                      {"previous_ended_on": "2026-01-09", "previous_end_confirmed": False}):
            unconfirmed = line(basis=basis)
            result = build([unconfirmed], [deepcopy(unconfirmed)])
            self.assertIsNone(result["lines"][0]["diff"]["previous_end_diff_days"])
        unresolved = line(started_on=None, basis={"previous_ended_on": "2026-01-09"})
        result = build([unresolved], [deepcopy(unresolved)])
        self.assertIsNone(result["lines"][0]["diff"]["previous_end_diff_days"])
        removed = build([line()], [], op=operation(rp_nos=(1,)))
        self.assertIsNone(removed["lines"][0]["diff"]["previous_end_diff_days"])

    def test_validate_accepts_a_rebuilt_identical_preview_and_reports_each_stale_category(self):
        before_rows = [line(on_hand_days=7)]
        after_rows = [deepcopy(before_rows[0])]
        op = operation()
        shown = build(before_rows, after_rows, op=op, patient_id=10, generation=3, change_date="2026-01-10")
        rebuilt = build(deepcopy(before_rows), deepcopy(after_rows), op=op, patient_id=10, generation=3, change_date="2026-01-10")
        self.assertEqual(preview_module.validate_schedule_preview(shown, rebuilt), {
            "applicable": True, "stale": False, "stale_reasons": [],
            "expected_revision": shown["revision"], "current_revision": rebuilt["revision"], "partial_allowed": False,
        })

        def changed_result(mutate):
            before, after = deepcopy(before_rows), deepcopy(after_rows)
            extra = {"patient_id": 10, "generation": 3, "change_date": "2026-01-10"}
            mutate(before, after, extra)
            current = build(before, after, op=op, **extra)
            return preview_module.validate_schedule_preview(shown, current)["stale_reasons"]

        self.assertIn("versions_mismatch", changed_result(lambda b, a, e: e.update(generation=4)))
        self.assertIn("change_date_mismatch", changed_result(lambda b, a, e: e.update(change_date="2026-01-11")))
        self.assertIn("usage_mismatch", changed_result(lambda b, a, e: a[0].update(usage="合成用法")))
        self.assertIn("period_mismatch", changed_result(lambda b, a, e: a[0].update(days=21)))
        self.assertIn("supply_mismatch", changed_result(lambda b, a, e: a[0].update(on_hand_days=8)))
        self.assertIn("shared_mismatch", changed_result(lambda b, a, e: a[0].update(rp_no=2)))
        self.assertIn("exclusions_mismatch", changed_result(lambda b, a, e: a[0].update(pack_exclusion=True)))
        self.assertIn("basis_mismatch", changed_result(
            lambda b, a, e: a[0].update(extension={"fixed_end": None, "findings": [{"kind": "synthetic", "reference": "r", "reasons": ["stop"], "starts_on": "2026-01-10"}]})))
        other_operation = operation(rp_nos=(2,))
        current = preview_module.build_schedule_preview(state(before_rows), state(after_rows), operation=other_operation)
        reasons = preview_module.validate_schedule_preview(shown, current)["stale_reasons"]
        self.assertIn("operation_mismatch", reasons)
        self.assertFalse(preview_module.validate_schedule_preview(shown, current)["applicable"])
        self.assertFalse(preview_module.validate_schedule_preview(shown, current)["partial_allowed"])

    def test_input_validation_and_immutability(self):
        for op in (None, {}, operation(rp_nos=()), operation(kind="unknown"), operation(rp_nos=(0,))):
            with self.subTest(operation=op), self.assertRaises(InvalidFields):
                preview_module.build_schedule_preview(state([line()]), state([line()]), operation=op)
        invalid_fixed = line(extension={"fixed_end": "2026-02-30", "findings": []})
        with self.assertRaises(InvalidFields):
            build([invalid_fixed], [deepcopy(invalid_fixed)])
