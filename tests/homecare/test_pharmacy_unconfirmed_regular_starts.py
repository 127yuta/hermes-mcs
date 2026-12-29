"""前回期間未確定時の適格定期剤抽出・除外理由分離・手動一括開始日適用案（#1868）— 完全合成データ。"""
from __future__ import annotations

import ast
from copy import deepcopy
from pathlib import Path
import sys
import unittest

_MCS = str(Path(__file__).resolve().parents[2] / "mcs")
if _MCS not in sys.path:
    sys.path.insert(0, _MCS)
import _mcs_path  # noqa: E402,F401

from homecare_records import InvalidFields  # noqa: E402
import pharmacy_regular_continuation as cont  # noqa: E402
import pharmacy_unconfirmed_regular_starts as mod  # noqa: E402


def _entry(pos, rp_no, *, prev_end="2026-01-14", prev_start=None, prev_days=14, cur_days=14,
           prev_rx_extra=None, prev_extra=None, cur_extra=None, has_prev=True, **extra):
    prev_rx = None if not has_prev else {"prescription_id": 101, "version": 2, "prescription_kind": "regular",
                                         "period_confirmed": False, "period_confirmed_by": None, "period_confirmed_at": None, **(prev_rx_extra or {})}
    prev_line = None if not has_prev else {"position": pos, "stored_position": pos, "line_kind": "regular",
                                           "direction": {"form": "1", "supplements": []}, "started_on": prev_start,
                                           "ended_on": prev_end, "days": prev_days, **(prev_extra or {})}
    cur_line = {"position": pos, "rp_no": rp_no, "line_kind": "regular", "direction": {"form": "1", "supplements": []},
                "days": cur_days, **(cur_extra or {})}
    return {"current_line": cur_line, "previous_prescription": prev_rx, "previous_line": prev_line, **extra}


def _prn(pos, rp_no):
    return _entry(pos, rp_no, has_prev=False, cur_days=None,
                  cur_extra={"line_kind": "prn", "form": "2", "direction": {"form": "2", "supplements": []}, "started_on": None, "ended_on": None})


class UnconfirmedRegularStartsTest(unittest.TestCase):
    def setUp(self):
        self.current = {"issued_on": "2026-01-14", "prescription_kind": "regular"}

    def test_confirmed_previous_prescription_returns_empty_candidates(self):
        for rx_extra in ({"period_confirmed": True}, {"period_confirmed": None, "period_confirmed_by": 10, "period_confirmed_at": 1736800000.0}):
            entries = [_entry(1, 1, prev_rx_extra=rx_extra), _entry(2, 2, prev_rx_extra=rx_extra)]
            before = deepcopy((self.current, entries))
            plan = mod.plan_candidates(self.current, entries)
            self.assertEqual((self.current, entries), before)
            self.assertEqual((plan["applicable"], plan["ineligible_reason"], plan["confirm_periods"]), (False, "previous_period_confirmed", False))
            self.assertEqual((plan["eligible_rps"], plan["excluded_rps"], plan["preselected_rp_nos"], plan["initial_filled_count"]), ([], [], [], 0))

    def test_two_regular_rps_and_prn_batch_apply_and_no_next_auto_basis(self):
        entries = [_entry(1, 1), _entry(2, 2), _prn(3, 3)]
        before = deepcopy((self.current, entries))
        plan = mod.plan_candidates(self.current, entries)
        self.assertEqual((self.current, entries), before)
        self.assertEqual((plan["applicable"], plan["initial_filled_count"], plan["preselected_rp_nos"], plan["confirm_periods"]), (True, 0, [], False))
        self.assertEqual(([g["rp_no"] for g in plan["eligible_rps"]], plan["reference_previous_ended_on"]), ([1, 2], "2026-01-14"))
        self.assertTrue(all(g["selected"] is False for g in plan["eligible_rps"]))
        self.assertEqual([(g["rp_no"], g["reasons"]) for g in plan["excluded_rps"]], [(3, ["prn_not_eligible"])])
        self.assertTrue(all(r["started_on"] is None and r["ended_on"] is None for r in plan["lines"]))

        plan_before = deepcopy(plan)
        applied = mod.apply_batch_start(plan, [1, 2], "2026-01-15")
        self.assertEqual(plan, plan_before)
        self.assertEqual((applied["applied_rp_nos"], applied["origin"]), ([1, 2], "manual_batch_start"))
        self.assertNotEqual(applied["origin"], mod.ORIGIN_AUTO)
        self.assertFalse(applied["confirm_periods"] or applied["initial_confirm_periods"] or applied["period_confirmed_history"])
        self.assertIsNone(applied["next_continuation_basis"])
        by_rp = {r["rp_no"]: r for r in applied["lines"]}
        for rp_no in (1, 2):
            self.assertEqual((by_rp[rp_no]["started_on"], by_rp[rp_no]["ended_on"], by_rp[rp_no]["origin"]), ("2026-01-15", "2026-01-28", "manual_batch_start"))
        self.assertEqual((by_rp[3]["started_on"], by_rp[3]["ended_on"], by_rp[3]["origin"]), (None, None, None))
        next_eval = cont.evaluate_line(
            {"issued_on": "2026-01-28", "prescription_kind": "regular"},
            {"current_line": {"position": 1, "rp_no": 1, "line_kind": "regular", "direction": {"form": "1", "supplements": []}, "days": 14},
             "previous_prescription": {"prescription_id": 102, "version": 1, "prescription_kind": "regular",
                                       "period_confirmed": applied["confirm_periods"], "period_confirmed_by": None, "period_confirmed_at": None},
             "previous_line": {"position": 1, "stored_position": 1, "line_kind": "regular", "direction": {"form": "1", "supplements": []},
                               "days": 14, "started_on": by_rp[1]["started_on"], "ended_on": by_rp[1]["ended_on"]}},
        )
        self.assertEqual((next_eval["decision"], next_eval["auto_started_on"]), (cont.REFERENCE_ONLY, None))
        self.assertIn("period_unconfirmed", next_eval["reasons"])

    def test_all_exclusion_reasons_separated_per_rp_and_preserve_original_and_manual(self):
        entries = [
            _entry(1, 1), _entry(2, 2), _entry(3, 3, prev_end="2026-01-10"),
            _entry(4, 4, prev_extra={"dispensed_days": 10, "on_hand_days": 4}), _entry(5, 5, residual_conflict=True),
            _entry(6, 6, cur_extra={"start_timing": "evening"}), _entry(7, 7), _entry(8, 7, has_prev=False, cur_extra={"role": "new"}),
            _entry(9, 8, cur_extra={"original_started_on": "2026-01-12", "started_on": "2026-01-12", "ended_on": "2026-01-25"}),
            _entry(10, 9, cur_extra={"started_on": "2026-01-16", "ended_on": "2026-01-29", "origin": "manual"}),
            _entry(11, 10, cur_extra={"origin": "cleared", "started_on": None, "ended_on": None}),
            _entry(12, 11, cur_extra={"interval_days": 2}), _entry(13, 12, match_status="duplicate"),
            _entry(14, 13, period_eligibility_error=True), _prn(15, 14),
        ]
        plan = mod.plan_candidates(self.current, entries)
        self.assertEqual([g["rp_no"] for g in plan["eligible_rps"]], [1, 2])
        ex = {g["rp_no"]: g for g in plan["excluded_rps"]}
        for rp_no, reason in {3: "different_previous_end", 4: "residual_unknown", 5: "residual_conflict", 6: "mid_course_change",
                              7: "mixed_rp", 8: "original_start_specified", 9: "manual_edited", 10: "explicitly_cleared",
                              11: "schedule_unknown", 12: "duplicate", 13: "period_eligibility_error", 14: "prn_not_eligible"}.items():
            self.assertIn(reason, ex[rp_no]["reasons"])
        self.assertIn("new_or_added_line", ex[7]["reasons"])
        applied = mod.apply_batch_start(plan, list(range(1, 15)), "2026-01-15")
        self.assertEqual(applied["applied_rp_nos"], [1, 2])
        by_rp = {r["rp_no"]: r for r in applied["lines"] if r["position"] != 8}
        self.assertEqual((by_rp[8]["started_on"], by_rp[8]["original_started_on"], by_rp[8]["origin"]), ("2026-01-12", "2026-01-12", "original"))
        self.assertEqual((by_rp[9]["started_on"], by_rp[9]["origin"]), ("2026-01-16", "manual"))
        self.assertEqual((by_rp[10]["started_on"], by_rp[10]["origin"], by_rp[14]["started_on"]), (None, "cleared", None))
        tie = mod.plan_candidates(self.current, [_entry(1, 1, prev_end="2026-01-14"), _entry(2, 2, prev_end="2026-01-10")])
        self.assertEqual((tie["eligible_rps"], [g["reasons"] for g in tie["excluded_rps"]]), ([], [["different_previous_end"], ["different_previous_end"]]))
        dup = mod.plan_candidates(self.current, [_entry(1, 1, prev_extra={"stored_position": 5}), _entry(2, 2, prev_extra={"stored_position": 5})])
        self.assertTrue(all("duplicate" in g["reasons"] for g in dup["excluded_rps"]))

    def test_post_apply_edit_undo_version_correction_and_recovery_disable(self):
        entries = [_entry(1, 1), _entry(2, 2), _prn(3, 3)]
        applied = mod.apply_batch_start(mod.plan_candidates(self.current, entries), [1, 2], "2026-01-15")
        edited = mod.edit_rp_start(applied, 1, "2026-01-16")
        by_rp = {r["rp_no"]: r for r in edited["lines"]}
        self.assertEqual((by_rp[1]["started_on"], by_rp[1]["ended_on"], by_rp[1]["origin"]), ("2026-01-16", "2026-01-29", "manual"))
        self.assertEqual((by_rp[2]["started_on"], by_rp[2]["origin"]), ("2026-01-15", "manual_batch_start"))
        with_auto = deepcopy(edited)
        with_auto["lines"].append({**by_rp[3], "position": 4, "rp_no": 4, "started_on": "2026-01-15", "ended_on": "2026-01-28", "origin": "auto", "manual_edited": False})
        before = deepcopy(with_auto)
        for label, result, inv, reason in (
            ("undo", mod.undo_batch_start(with_auto), False, None),
            ("ver", mod.reconcile_previous_version(with_auto, 3, previous_prescription_id=101), True, "previous_version_mismatch"),
            ("conf", mod.reconcile_previous_version(with_auto, 2, previous_period_confirmed=True), True, "previous_period_confirmed"),
            ("dis", mod.reconcile_previous_version(with_auto, 2, disabled=True), True, "disabled"),
        ):
            with self.subTest(label=label):
                self.assertEqual((with_auto, result["invalidated"], result["invalidation_reason"]), (before, inv, reason))
                rp_map = {r["rp_no"]: r for r in result["lines"]}
                self.assertEqual((rp_map[1]["started_on"], rp_map[1]["origin"]), ("2026-01-16", "manual"))
                self.assertEqual((rp_map[2]["started_on"], rp_map[2]["origin"], rp_map[4]["started_on"], rp_map[4]["origin"]), (None, None, None, None))
                self.assertFalse(result["confirm_periods"] or result["period_confirmed_history"])
                self.assertIsNone(result["next_continuation_basis"])
        self.assertFalse(mod.reconcile_previous_version(edited, 2, previous_prescription_id=101)["invalidated"])
        self.assertEqual(mod.edit_rp_start(applied, 1, clear=True)["lines"][0]["origin"], "cleared")
        self.assertEqual(mod.plan_candidates(self.current, entries, disabled=True)["eligible_rps"], [])
        self.assertEqual(mod.apply_batch_start(mod.plan_candidates(self.current, entries), [1, 2], "2026-01-15", disabled=True)["applied_rp_nos"], [])

    def test_validation_uses_invalid_fields_and_raises_no_raw_value_error_codes(self):
        plan = mod.plan_candidates(self.current, [_entry(1, 1)])
        self.assertRaises(InvalidFields, mod.plan_candidates, "bad", [])
        self.assertRaises(InvalidFields, mod.apply_batch_start, plan, [1], "2026-02-30")
        self.assertRaises(InvalidFields, mod.edit_rp_start, plan, 99, "2026-01-15")
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        raw_val = [n for n in ast.walk(tree) if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call)
                   and (getattr(n.exc.func, "id", None) or getattr(n.exc.func, "attr", None)) == "ValueError"]
        self.assertEqual(raw_val, [])


if __name__ == "__main__":
    unittest.main()
