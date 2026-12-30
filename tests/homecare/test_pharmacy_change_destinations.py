"""変更の説明から、同じ比較で特定した今回行だけをたどる（#1805、#1884）。"""
from copy import deepcopy
from unittest import TestCase

import pharmacy_change_navigation as navigation
import test_pharmacy_carryover_registration as fixture


def _ref(key, n, position, *slots, reason="g1", status="current_line"):
    return dict(reference_id=key, group_key=reason, current_comparison_position=n, current_position=position,
                timings=list(slots), match_status=status, unit_kind="diff")


class Destinations(TestCase):
    def test_order_is_by_input_then_time_and_all_references_survive(self):
        rows = [_ref("c", 3, 4, "evening"), _ref("b", 1, 15, "evening", "morning"),
                _ref("a", 1, 15, "evening"), _ref("d", 1, 15, reason="g2")]
        before = deepcopy(rows)
        first, second = navigation.comparison_destinations(rows)["reasons"]
        self.assertEqual(rows, before)
        self.assertEqual([first["group_key"], second["group_key"]], ["g1", "g2"])
        self.assertEqual([(r["current_comparison_position"], r["current_position"], r["timing"],
                           r["reference_ids"]) for r in first["targets"]],
                         [(1, 15, "morning", ["b"]), (1, 15, "evening", ["b", "a"]), (3, 4, "evening", ["c"])])
        self.assertEqual(second["targets"], [dict(current_comparison_position=1, current_position=15,
                                                 timing=None, reference_ids=["d"])])

    def test_no_ordinal_fallback_for_conflicts_or_previous_only_rows(self):
        refs = [_ref("a", 1, 1, status=s) for s in ("previous_only", "conflicting", "unmatched")]
        refs += [_ref("b", None, 1), _ref("c", 1, False), _ref("d", 1, 1, reason=None),
                 dict(_ref("e", 1, 1), unit_kind="uncomparable")]
        self.assertEqual(navigation.comparison_destinations(refs), {"reasons": []})

    def test_one_preview_reuses_the_comparison_and_keeps_the_draft_and_database(self):
        case = fixture.CarryoverRegistration()
        self.addCleanup(case.doCleanups)
        case.setUp()
        values = case.values(None, None)
        values["lines"].reverse()
        values["prep_groups"] = [dict(group_no=1, kind="separate", positions=[2], timings=["morning"])]
        before = deepcopy(values)
        writes = case.db.total_changes
        raw = case.w.write("prescription.preview", dict(values=values))
        result = case.w.write("prescription.preview", dict(values=values, entry_summary=True))
        entry = result.pop("entry_summary")
        self.assertEqual(result, raw)
        self.assertEqual((values, case.db.total_changes), (before, writes))
        refs = {r["reference_id"]: r for r in entry["change_references"]}
        groups = {g["group_key"] for g in entry["grouped_changes"]["groups"]}
        reasons = entry["change_navigation"]["reasons"]
        self.assertTrue(reasons)
        for reason in reasons:
            self.assertIn(reason["group_key"], groups)
            for dest in reason["targets"]:
                self.assertEqual(dest["current_comparison_position"], 2)
                self.assertEqual(dest["timing"], "morning")
                for key in dest["reference_ids"]:
                    self.assertEqual(refs[key]["match_status"], "current_line")
                    self.assertEqual(refs[key]["current_position"], dest["current_position"])
                    self.assertEqual(refs[key]["group_key"], reason["group_key"])
        other = dict(values, institution="合成別施設")
        summary = case.w.write("prescription.preview", dict(values=other, entry_summary=True))["entry_summary"]
        self.assertEqual(summary["change_navigation"], {"reasons": []})
        self.assertEqual(case.db.total_changes, writes)
