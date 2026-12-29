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

def _entry(pos, rp_no, *, prev_end="2026-01-14", prev_start=None, prev_days=14, cur_days=14, prev_rx_extra=None, prev_extra=None, cur_extra=None, has_prev=True, **extra):
    prev_rx = None if not has_prev else {"prescription_id": 101, "version": 2, "prescription_kind": "regular", "period_confirmed": False, "period_confirmed_by": None, "period_confirmed_at": None, **(prev_rx_extra or {})}
    prev_line = None if not has_prev else {"position": pos, "stored_position": pos, "line_kind": "regular", "direction": {"form": "1", "supplements": []}, "started_on": prev_start, "ended_on": prev_end, "days": prev_days, **(prev_extra or {})}
    return {"current_line": {"position": pos, "rp_no": rp_no, "line_kind": "regular", "direction": {"form": "1", "supplements": []}, "days": cur_days, **(cur_extra or {})}, "previous_prescription": prev_rx, "previous_line": prev_line, **extra}

def _prn(pos, rp_no):
    prn = {"line_kind": "prn", "form": "2", "direction": {"form": "2", "supplements": []}, "started_on": None, "ended_on": None}
    return _entry(pos, rp_no, cur_days=None, cur_extra=prn, prev_extra=dict(prn))

def _carried(row, **kw):
    """前回の適用結果の行を今回行として渡し直す。"""
    keys = ("started_on", "ended_on", "origin", "reference_prescription_id", "reference_previous_version", "reference_previous_ended_on")
    return _entry(row["position"], row["rp_no"], cur_extra={k: row[k] for k in keys if k in row}, **kw)

class UnconfirmedRegularStartsTest(unittest.TestCase):
    def setUp(self):
        self.current = {"issued_on": "2026-01-14", "prescription_kind": "regular"}

    def test_confirmed_previous_prescription_returns_empty_candidates(self):
        for rx_extra in ({"period_confirmed": True}, {"period_confirmed": None, "period_confirmed_by": 10, "period_confirmed_at": 1736800000.0}):
            entries = [_entry(1, 1, prev_rx_extra=rx_extra), _entry(2, 2, prev_rx_extra=rx_extra)]
            before = deepcopy((self.current, entries))
            plan = mod.plan_candidates(self.current, entries)
            self.assertEqual(((self.current, entries), plan["applicable"], plan["ineligible_reason"], plan["unconfirmed_reason"], plan["confirm_periods"]), (before, False, "previous_period_confirmed", None, False))
            self.assertEqual((plan["eligible_rps"], plan["excluded_rps"], plan["preselected_rp_nos"], plan["initial_filled_count"]), ([], [], [], 0))

    def test_two_regular_rps_and_prn_batch_apply_unconfirmed_reason_and_undo_snapshot(self):
        self.assertEqual(mod.plan_candidates(self.current, [_entry(1, 1), _entry(2, 2)])["unconfirmed_reason"], {"code": "previous_period_unconfirmed", "has_non_regular_mix": False, "non_regular_reasons": []})
        current_only = _entry(3, 3, has_prev=False, cur_extra={"line_kind": "prn"})
        self.assertEqual(mod.plan_candidates(self.current, [_entry(1, 1), current_only])["unconfirmed_reason"]["code"], "previous_period_unconfirmed")
        entries = [_entry(1, 1), _entry(2, 2), _prn(3, 3)]
        before, plan = deepcopy((self.current, entries)), mod.plan_candidates(self.current, entries)
        self.assertEqual(((self.current, entries), plan["applicable"], plan["initial_filled_count"], plan["preselected_rp_nos"], plan["confirm_periods"]), (before, True, 0, [], False))
        self.assertEqual(plan["unconfirmed_reason"], {"code": "non_regular_mixed", "has_non_regular_mix": True, "non_regular_reasons": ["prn_not_eligible"]})
        self.assertEqual(([g["rp_no"] for g in plan["eligible_rps"]], plan["reference_previous_ended_on"], [(g["rp_no"], g["reasons"]) for g in plan["excluded_rps"]]), ([1, 2], "2026-01-14", [(3, ["prn_not_eligible"])]))
        self.assertTrue(all(g["selected"] is False for g in plan["eligible_rps"]) and all(r["started_on"] is None and r["ended_on"] is None for r in plan["lines"]))
        plan_before, applied = deepcopy(plan), mod.apply_batch_start(plan, [1, 2], "2026-01-15")
        self.assertEqual((plan, applied["applied_rp_nos"], applied["origin"], applied["undo_snapshot"]["lines"]), (plan_before, [1, 2], "manual_batch_start", plan["lines"]))
        self.assertFalse(applied["confirm_periods"] or applied["initial_confirm_periods"] or applied["period_confirmed_history"] or applied["next_continuation_basis"] is not None)
        by_rp = {r["rp_no"]: r for r in applied["lines"]}
        for rp_no in (1, 2):
            self.assertEqual((by_rp[rp_no]["started_on"], by_rp[rp_no]["ended_on"], by_rp[rp_no]["origin"]), ("2026-01-15", "2026-01-28", "manual_batch_start"))
        self.assertEqual((by_rp[3]["started_on"], by_rp[3]["ended_on"], by_rp[3]["origin"]), (None, None, None))
        next_eval = cont.evaluate_line(
            {"issued_on": "2026-01-28", "prescription_kind": "regular"},
            {"current_line": {"position": 1, "rp_no": 1, "line_kind": "regular", "direction": {"form": "1", "supplements": []}, "days": 14},
             "previous_prescription": {"prescription_id": 102, "version": 1, "prescription_kind": "regular", "period_confirmed": applied["confirm_periods"], "period_confirmed_by": None, "period_confirmed_at": None},
             "previous_line": {"position": 1, "stored_position": 1, "line_kind": "regular", "direction": {"form": "1", "supplements": []}, "days": 14, "started_on": by_rp[1]["started_on"], "ended_on": by_rp[1]["ended_on"]}})
        self.assertEqual((next_eval["decision"], next_eval["auto_started_on"], "period_unconfirmed" in next_eval["reasons"]), (cont.REFERENCE_ONLY, None, True))

    def test_exclusion_reasons_match_status_and_existing_date_preservation(self):
        entries = [
            _entry(1, 1), _entry(2, 2, cur_extra={"started_on": "2026-01-15", "ended_on": "2026-01-28", "origin": "auto"}), _entry(3, 3, prev_end="2026-01-10"),
            _entry(4, 4, prev_extra={"dispensed_days": 10, "on_hand_days": 4}), _entry(5, 5, residual_conflict=True), _entry(6, 6, cur_extra={"start_timing": "evening"}),
            _entry(7, 7), _entry(8, 7, has_prev=False, cur_extra={"role": "new"}), _entry(9, 8, cur_extra={"original_started_on": "2026-01-12", "started_on": "2026-01-12", "ended_on": "2026-01-25"}),
            _entry(10, 9, cur_extra={"started_on": "2026-01-16", "ended_on": "2026-01-29", "origin": "manual"}), _entry(11, 10, cur_extra={"origin": "cleared"}), _entry(12, 11, cur_extra={"interval_days": 2}),
            _entry(13, 12, match_status="duplicate"), _entry(14, 13, period_eligibility_error=True), _prn(15, 14), _entry(16, 15, match_status="interrupted"),
            _entry(17, 16, match_status="resumed"), _entry(18, 17, match_status="unresolved_change"), _entry(19, 18, match_status="other"), _entry(20, 19, match_status=None),
            _entry(21, 20, cur_extra={"ended_on": "2026-01-28"}), _entry(22, 21, cur_extra={"original_ended_on": "2026-01-28"}), _entry(23, 22, cur_extra={"started_on": "2026-01-16", "origin": "imported"}),
        ]
        plan = mod.plan_candidates(self.current, entries)
        ex = {g["rp_no"]: g for g in plan["excluded_rps"]}
        self.assertEqual([g["rp_no"] for g in plan["eligible_rps"]], [1, 2])
        for rp_no, reason in {3: "different_previous_end", 4: "residual_unknown", 5: "residual_conflict", 6: "mid_course_change", 7: "mixed_rp", 8: "original_start_specified",
                              9: "manual_edited", 10: "explicitly_cleared", 11: "schedule_unknown", 12: "duplicate", 13: "period_eligibility_error", 14: "prn_not_eligible",
                              15: "match_interrupted", 16: "match_resumed", 17: "match_unresolved_change", 18: "match_unconfirmed", 19: "match_unconfirmed",
                              20: "existing_period_preserved", 21: "existing_period_preserved", 22: "existing_period_preserved"}.items():
            self.assertIn(reason, ex[rp_no]["reasons"])
        applied = mod.apply_batch_start(plan, list(range(1, 23)), "2026-01-15")
        by_rp = {r["rp_no"]: r for r in applied["lines"] if r["position"] != 8}
        self.assertEqual((applied["applied_rp_nos"], by_rp[8]["started_on"], by_rp[8]["origin"], by_rp[20]["ended_on"], by_rp[21]["original_ended_on"], by_rp[22]["started_on"], by_rp[22]["origin"]),
                         ([1, 2], "2026-01-12", "original", "2026-01-28", "2026-01-28", "2026-01-16", "imported"))
        self.assertIn("new_or_added_line", ex[7]["reasons"])
        self.assertEqual((by_rp[9]["started_on"], by_rp[9]["origin"], by_rp[10]["started_on"], by_rp[10]["origin"], by_rp[14]["started_on"]), ("2026-01-16", "manual", None, "cleared", None))
        tie = mod.plan_candidates(self.current, [_entry(1, 1, prev_end="2026-01-14"), _entry(2, 2, prev_end="2026-01-10")])
        picked = mod.plan_candidates(self.current, [_entry(1, 1), _entry(2, 2, prev_end="2026-01-10")], reference_ended_on="2026-01-10")
        self.assertEqual([g["rp_no"] for g in picked["eligible_rps"]], [2])
        replan = mod.plan_candidates(self.current, [_entry(1, 1, cur_extra={"started_on": "2026-01-15", "ended_on": "2026-01-28", "origin": "manual_batch_start",
                                                                       "reference_prescription_id": 101, "reference_previous_version": 2, "reference_previous_ended_on": "2026-01-14"})])
        self.assertEqual((replan["eligible_rps"], replan["excluded_rps"][0]["reasons"], replan["lines"][0]["started_on"]), ([], ["existing_period_preserved"], "2026-01-15"))
        dup = mod.plan_candidates(self.current, [_entry(1, 1, prev_extra={"stored_position": 5}), _entry(2, 2, prev_extra={"stored_position": 5})])
        self.assertEqual((tie["eligible_rps"], [g["reasons"] for g in tie["excluded_rps"]], all("duplicate" in g["reasons"] for g in dup["excluded_rps"])), ([], [["different_previous_end"], ["different_previous_end"]], True))

    def test_edit_protection_reapply_permanent_invalidation_and_undo(self):
        entries = [_entry(1, 1), _entry(2, 2), _prn(3, 3)]
        plan = mod.plan_candidates(self.current, entries)
        for label, edited_plan, exp_reason, exp_start, exp_origin in (
            ("manual", mod.edit_rp_start(plan, 1, "2026-01-20"), "manual_edited", "2026-01-20", "manual"),
            ("cleared", mod.edit_rp_start(plan, 1, clear=True), "explicitly_cleared", None, "cleared"),
        ):
            with self.subTest(pre_edit=label):
                res = mod.apply_batch_start(edited_plan, [1, 2], "2026-01-15")
                by_rp = {r["rp_no"]: r for r in res["lines"]}
                self.assertEqual((res["applied_rp_nos"], res["rejected_rp_nos"], by_rp[1]["started_on"], by_rp[1]["origin"], by_rp[2]["started_on"]), ([2], [{"rp_no": 1, "reasons": [exp_reason]}], exp_start, exp_origin, "2026-01-15"))
        app1 = mod.apply_batch_start(plan, [1], "2026-01-15")
        re_rej, re_add = mod.apply_batch_start(app1, [99], "2026-01-20"), mod.apply_batch_start(app1, [2], "2026-01-20")
        self.assertEqual((re_rej["applied_rp_nos"], re_rej["origin"], re_rej["applied_started_on"], re_rej["undo_snapshot"], re_add["applied_rp_nos"], re_add["applied_started_on"]),
                         ([1], "manual_batch_start", "2026-01-15", None, [1, 2], None))
        applied = mod.apply_batch_start(plan, [1, 2], "2026-01-15")
        applied_before = deepcopy(applied)
        edited = mod.edit_rp_start(applied, 1, "2026-01-16")
        self.assertEqual((applied, edited["lines"][0]["ended_on"], edited["lines"][1]["started_on"]), (applied_before, "2026-01-29", "2026-01-15"))
        with_auto = deepcopy(edited)
        with_auto["lines"].append({**edited["lines"][2], "position": 4, "rp_no": 4, "started_on": "2026-01-15", "ended_on": "2026-01-28", "origin": "auto"})
        with_auto_before = deepcopy(with_auto)
        for label, result, inv, reason in (("undo", mod.undo_batch_start(with_auto), False, None), ("ver", mod.reconcile_previous_version(with_auto, 3, previous_prescription_id=101), True, "previous_version_mismatch"),
                                           ("conf", mod.reconcile_previous_version(with_auto, 2, previous_prescription_id=101, previous_period_confirmed=True), True, "previous_period_confirmed"), ("dis", mod.reconcile_previous_version(with_auto, 2, previous_prescription_id=101, disabled=True), True, "disabled")):
            with self.subTest(label=label):
                self.assertEqual(with_auto, with_auto_before)
                rp_map = {r["rp_no"]: r for r in result["lines"]}
                self.assertEqual((result["invalidated"], result["invalidation_reason"], rp_map[1]["started_on"], rp_map[1]["origin"], rp_map[2]["started_on"], rp_map[2]["origin"], rp_map[4]["started_on"], rp_map[4]["origin"], result["confirm_periods"], result["period_confirmed_history"], result["next_continuation_basis"]),
                                 (inv, reason, "2026-01-16", "manual", None, None, None, None, False, False, None))
                if inv:
                    for revived in (mod.undo_batch_start(result), mod.reconcile_previous_version(result, 2, previous_prescription_id=101)):
                        blocked = mod.apply_batch_start(revived, [1, 2], "2026-01-15")
                        self.assertEqual((revived["invalidated"], blocked["applicable"], blocked["applied_rp_nos"], blocked["undo_snapshot"]), (True, False, [], None))
        self.assertEqual((mod.reconcile_previous_version(edited, 2, previous_prescription_id=101)["invalidated"],
                          mod.plan_candidates(self.current, entries, disabled=True)["eligible_rps"], mod.apply_batch_start(plan, [1, 2], "2026-01-15", disabled=True)["applied_rp_nos"]), (False, [], []))

    def test_validation_guards_types_bool_and_no_raw_value_error(self):
        plan = mod.plan_candidates(self.current, [_entry(1, 1)])
        applied = mod.apply_batch_start(plan, [1], "2026-01-15")
        for fn, args, kw in (
            (mod.plan_candidates, ("bad", []), {}), (mod.plan_candidates, (self.current, [_entry(1, 1, cur_extra={"origin": ["manual"]})]), {}),
            (mod.plan_candidates, (self.current, [_entry(1, 1, cur_extra={"started_on": 123})]), {}), (mod.plan_candidates, (self.current, [_entry(1, 1, cur_extra={"original_ended_on": "2026-02-30"})]), {}),
            (mod.plan_candidates, (self.current, [_entry(1, 1, match_status=["unique"])]), {}), (mod.plan_candidates, (self.current, [_entry(1, 1, prev_rx_extra={"prescription_id": [101]})]), {}),
            (mod.plan_candidates, (self.current, [_entry(1, 1, prev_rx_extra={"prescription_id": True})]), {}), (mod.plan_candidates, (self.current, [_entry(1, 1, prev_rx_extra={"period_confirmed": "true"})]), {}),
            (mod.plan_candidates, (self.current, [_entry(1, 1, prev_extra={"stored_position": [1]})]), {}), (mod.apply_batch_start, (plan, [1], "2026-02-30"), {}),
            (mod.apply_batch_start, ({**plan, "lines": ["broken"]}, [1], "2026-01-15"), {}), (mod.apply_batch_start, ({**plan, "eligible_rps": [{"rp_no": 1}]}, [1], "2026-01-15"), {}),
            (mod.edit_rp_start, (plan, 99, "2026-01-15"), {}), (mod.edit_rp_start, (plan, True, "2026-01-15"), {}), (mod.edit_rp_start, (applied, 1), {}),
            (mod.edit_rp_start, (applied, 1, "2026-01-16"), {"clear": True}), (mod.edit_rp_start, (applied, 1), {"ended_on": "2026-01-29", "clear": True}),
            (mod.reconcile_previous_version, (applied, 2), {"previous_prescription_id": 101, "previous_period_confirmed": 1}),
            (mod.reconcile_previous_version, (applied, 2), {}), (mod.reconcile_previous_version, (applied, 2), {"previous_prescription_id": True}),
        ):
            self.assertRaises(InvalidFields, fn, *args, **kw)
        self.assertEqual((mod.apply_batch_start(plan, [True], "2026-01-15")["rejected_rp_nos"], mod.reconcile_previous_version(applied, True, previous_prescription_id=101)["invalidated"]),
                         ([{"rp_no": True, "reasons": ["invalid_rp_no"]}], True))
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        self.assertEqual([n for n in ast.walk(tree) if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call) and (getattr(n.exc.func, "id", None) or getattr(n.exc.func, "attr", None)) == "ValueError"], [])

    def _applied(self):
        return mod.apply_batch_start(mod.plan_candidates(self.current, [_entry(1, 1), _entry(2, 2)]), [1, 2], "2026-01-15")

    def test_replan_drops_stale_batch_dates_without_restamping(self):
        row = self._applied()["lines"][0]
        no_ref = {k: v for k, v in row.items() if k != "reference_previous_version"}
        for label, source, kw in (
            ("corrected", row, {"prev_rx_extra": {"version": 3}, "prev_end": "2026-01-10"}), ("version", row, {"prev_rx_extra": {"version": 3}}),
            ("id", row, {"prev_rx_extra": {"prescription_id": 102}}), ("end", row, {"prev_end": "2026-01-10"}), ("missing", no_ref, {}),
            ("voided", row, {"prev_rx_extra": {"voided_at": 1736800000.0}}), ("superseded", row, {"prev_rx_extra": {"current_version": 3}}),
            ("inconsistent", row, {"prev_rx_extra": {"period_consistent": False}}),
        ):
            with self.subTest(label):
                line = mod.plan_candidates(self.current, [_carried(source, **kw)])["lines"][0]
                self.assertEqual((line["started_on"], line["ended_on"], line["origin"]), (None, None, None))
        kept = mod.plan_candidates(self.current, [_carried(row)])["lines"][0]
        keys = ("started_on", "origin", "reference_prescription_id", "reference_previous_version", "reference_previous_ended_on")
        self.assertEqual([kept[k] for k in keys], ["2026-01-15", "manual_batch_start", 101, 2, "2026-01-14"])
        manual = mod.edit_rp_start(self._applied(), 1, "2026-01-20")["lines"][0]
        line = mod.plan_candidates(self.current, [_carried(manual, prev_rx_extra={"version": 3})])["lines"][0]
        self.assertEqual((line["started_on"], line["reference_previous_version"], line["reference_previous_ended_on"]), ("2026-01-20", 2, None))

    def test_early_return_drops_batch_dates_and_keeps_manual(self):
        state = mod.edit_rp_start(self._applied(), 2, "2026-01-20")
        batch, manual = state["lines"]
        for label, current, rx, kw in (("confirmed", self.current, {"period_confirmed": True}, {}), ("disabled", self.current, None, {"disabled": True}),
                                       ("temporary", {**self.current, "prescription_kind": "temporary"}, None, {})):
            with self.subTest(label):
                plan = mod.plan_candidates(current, [_carried(batch, prev_rx_extra=rx), _carried(manual, prev_rx_extra=rx)], **kw)
                self.assertEqual([(r["started_on"], r["origin"]) for r in plan["lines"]], [(None, None), ("2026-01-20", "manual")])

    def test_edit_leaves_non_regular_lines_empty(self):
        plan = mod.plan_candidates(self.current, [_entry(1, 1), _prn(2, 1)])
        for kw in ({"started_on": "2026-01-20"}, {"clear": True}):
            with self.subTest(**kw):
                prn = mod.edit_rp_start(plan, 1, **kw)["lines"][1]
                self.assertEqual(prn, plan["lines"][1])
        for label, entry in (("prn", _prn(1, 1)), ("form", _entry(1, 1, cur_extra={"form": "2"}))):
            with self.subTest(label):
                self.assertRaises(InvalidFields, mod.edit_rp_start, mod.plan_candidates(self.current, [entry]), 1, "2026-01-20")

    def test_blank_dates_are_not_filled_from_original(self):
        for key, filled in (("original_ended_on", "ended_on"), ("original_started_on", "started_on")):
            with self.subTest(key):
                line = mod.plan_candidates(self.current, [_entry(1, 1, cur_extra={key: "2026-01-28"})])["lines"][0]
                self.assertEqual((line["started_on"], line["ended_on"], line[key]), (None, None, "2026-01-28"), filled)

    def test_cleared_marker_with_dates_is_rejected(self):
        dates = {"started_on": "2026-01-15", "ended_on": "2026-01-28"}
        for marker in ({"explicitly_cleared": True, "origin": "manual"}, {"cleared": True}, {"origin": "cleared"}):
            with self.subTest(**marker):
                self.assertRaises(InvalidFields, mod.plan_candidates, self.current, [_entry(1, 1, cur_extra={**dates, **marker})])
        cleared = mod.edit_rp_start(self._applied(), 1, clear=True)["lines"][0]
        self.assertEqual(mod.plan_candidates(self.current, [_carried(cleared)])["lines"][0]["origin"], "cleared")

    def test_apply_rejects_rp_rows_that_differ_from_eligibility(self):
        plan = mod.plan_candidates(self.current, [_entry(1, 1)])
        row = plan["lines"][0]
        for label, lines in (("added_position", [row, {**row, "position": 9, "days": 30}]), ("changed_days", [{**row, "days": 7}])):
            with self.subTest(label):
                result = mod.apply_batch_start({**plan, "lines": lines}, [1], "2026-01-15")
                self.assertEqual((result["applied_rp_nos"], result["rejected_rp_nos"], [(r["started_on"], r["ended_on"]) for r in result["lines"]]),
                                 ([], [{"rp_no": 1, "reasons": ["eligible_rp_mismatch"]}], [(None, None)] * len(lines)))

    def test_cleared_marker_on_applied_state_is_rejected_by_every_operation(self):
        state = self._applied()
        state["lines"][0]["explicitly_cleared"] = True
        for fn, args, kw in ((mod.apply_batch_start, (state, [2], "2026-01-20"), {}), (mod.edit_rp_start, (state, 2, "2026-01-20"), {}),
                             (mod.undo_batch_start, (state,), {}), (mod.reconcile_previous_version, (state, 3), {"previous_prescription_id": 101})):
            with self.subTest(fn.__name__):
                self.assertRaises(InvalidFields, fn, *args, **kw)

    def test_unrecognized_residual_status_is_not_eligible(self):
        for status in ("pending", "unconfirmed", "", 1):
            for label, entry in (("entry", _entry(1, 1, residual_status=status)), ("previous_line", _entry(1, 1, prev_extra={"residual_status": status}))):
                with self.subTest(status=status, source=label):
                    plan = mod.plan_candidates(self.current, [entry])
                    self.assertEqual((plan["eligible_rps"], plan["excluded_rps"][0]["reasons"]), ([], ["residual_unknown"]))
        self.assertEqual(len(mod.plan_candidates(self.current, [_entry(1, 1, residual_status=None)])["eligible_rps"]), 1)

    def test_apply_rechecks_line_kind_and_returns_copies(self):
        plan = mod.plan_candidates(self.current, [_entry(1, 1), _entry(2, 2), _prn(3, 3)])
        for change in ({"line_kind": "prn"}, {"form": "2"}):
            with self.subTest(**change):
                changed = deepcopy(plan)
                changed["lines"][0].update(change)
                result = mod.apply_batch_start(changed, [1], "2026-01-15")
                self.assertEqual((result["applied_rp_nos"], result["lines"][0]["started_on"]), ([], None))
        before, result = deepcopy(plan), mod.apply_batch_start(plan, [1], "2026-01-15")
        result["eligible_rps"][0]["lines"][0]["position"] = 99
        result["excluded_rps"][0]["reasons"].append("mutated")
        self.assertEqual(plan, before)

    def test_previous_prescription_without_id_is_not_eligible(self):
        plan = mod.plan_candidates(self.current, [_entry(1, 1, prev_rx_extra={"prescription_id": None})])
        self.assertEqual((plan["eligible_rps"], plan["excluded_rps"][0]["reasons"]), ([], ["period_eligibility_error"]))

    def test_non_string_role_is_rejected(self):
        for kw in ({"cur_extra": {"role": 1}}, {"prev_extra": {"role": ["new"]}}):
            with self.subTest(**kw):
                self.assertRaises(InvalidFields, mod.plan_candidates, self.current, [_entry(1, 1, **kw)])

if __name__ == "__main__":
    unittest.main()
