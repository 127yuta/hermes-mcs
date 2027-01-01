"""#1876 通常の確認結果と同じ処方・版を使った調剤および服用の要約。"""
from copy import deepcopy
from unittest import TestCase

from homecare_records import InvalidFields
import test_pharmacy_carryover_registration as fixture


class EntryPreview(TestCase):
    def setUp(self):
        self.case = fixture.CarryoverRegistration()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def preview(self, body):
        return self.case.w.write("prescription.preview", body)

    def summary(self, body):
        return self.preview(dict(body, entry_summary=True))["entry_summary"]

    def test_summary_is_optional_and_leaves_registration_and_draft_unchanged(self):
        body = self.case.start_request()
        original = deepcopy(body)
        count = self.case.db.total_changes
        default = self.preview(body)
        actual = self.preview(dict(body, entry_summary=True))
        summary = actual.pop("entry_summary")
        zero = actual.pop("zero_dispense")
        self.assertEqual((zero["status"], zero["candidates"]), ("ok", []))
        self.assertEqual(default, actual)
        self.assertEqual(body, original)
        self.assertEqual(count, self.case.db.total_changes)
        self.assertEqual(summary["dispensing"]["same_count"], 2)
        for key in ("grouped_changes", "change_summary", "change_references", "reverse_index"):
            self.assertIn(key, summary)
        self.assertNotIn("patient_id", summary["grouped_changes"])
        self.assertEqual(set(summary["change_summary"]), {
            "total_drugs", "same_count", "changed_count", "new_only_count", "uncomparable_count",
            "previous_only_total_count", "previous_only_omitted_count", "previous_only_uncertain_count",
            "instruction_count", "diff_count", "total_change_units", "affected_drug_count",
            "affected_timing_count", "comparison_fetch_count", "counts_consistent"})
        dosing = summary["administration"]
        self.assertEqual((dosing["total_rps"], dosing["continuable_count"]), (1, 1))
        first, = dosing["start_date_groups"]
        self.assertEqual((first["started_on"], first["positions"]), (fixture.START, [1, 2]))
        for arg in (1, False, "true", None):
            with self.subTest(arg=arg), self.assertRaises(InvalidFields):
                self.preview(dict(body, entry_summary=arg))

    def test_reference_or_equal_manual_date_does_not_prove_carryover(self):
        blank = self.summary({"values": self.case.values(None, None)})
        self.assertEqual(blank["administration"]["undecided_count"], 1)
        self.assertEqual(blank["administration"]["start_date_groups"], [])
        values = self.case.values()
        typed = self.summary({"values": values})
        self.assertEqual(typed["administration"]["individual_count"], 1)
        verified = self.summary({"values": values, **self.case.declared(self.case.adopted())})
        self.assertEqual(verified["administration"]["continuable_count"], 1)
        self.assertEqual(verified["administration"]["start_date_groups"][0]["started_on"], fixture.START)

    def test_separate_organization_and_temporary_hide_empty_comparison(self):
        for change in ({"institution": "合成別施設"}, {"prescription_kind": "temporary"}):
            with self.subTest(change=change):
                values = dict(self.case.values(None, None), **change)
                result = self.summary({"values": values})
                self.assertFalse(result["dispensing"]["show_comparison"])
                self.assertIsNone(result["dispensing"]["changed_count"])
                self.assertEqual(result["administration"]["start_date_groups"], [])

    def test_change_reference_uses_current_ordinal_after_reorder(self):
        values = self.case.values(None, None)
        values["lines"].reverse()
        values["lines"][1]["dosage"]["amount"] = "2"
        # 用量だけの差は調剤方法の変更に数えない。並べ替えた2行目だけ別包にする。
        self.assertEqual(self.summary({"values": values})["dispensing"]["same_count"], 2)
        values["prep_groups"] = [dict(group_no=1, kind="separate", positions=[2], timings=["morning"])]
        result = self.summary({"values": values})
        self.assertEqual(result["dispensing"]["changed_count"], 1)
        changed, = result["references"]["dispensing_changed"]
        self.assertEqual(changed["position"], 2)
        self.assertTrue(changed["basis_kinds"])
