"""#1879 根拠別対比モデルの完全合成単体試験。"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: E402,F401

from homecare_records import InvalidFields  # noqa: E402
import pharmacy_source_comparison_view as view  # noqa: E402
import pharmacy_zero_dispense_followups as zero  # noqa: E402

CONTEXT = {"patient_id": 10, "prescription_id": 300, "version": 2, "allowed": True, "issued_on": "2026-03-01",
           "source_key": 7, "original_revision": "o1", "answer_revision": "a1"}


def entry(role, value, unit="日", **extra):
    return {"patient_id": 10, "line_no": 1, "role": role, "field": "days", "value": value, "unit": unit, **extra}


def row(*entries, **extra):
    return {"line_no": 1, "drug_name": "合成薬A", "entries": list(entries), **extra}


def build(*rows, context=CONTEXT, expected=None, **kwargs):
    return view.build(context, context if expected is None else expected, list(rows), **kwargs)


def shown(*entries):
    return build(row(*entries))["rows"][0]


class SourceComparisonViewTest(unittest.TestCase):
    def test_late_actual_keeps_original_input_and_actual_separate(self):
        context = dict(CONTEXT, inquiry_status="unanswered")
        entries = [entry("original", 28), entry("draft", 21), entry("proposal", 21), entry("effective", 21)]
        before = build(row(*entries), context=context)["rows"][0]
        self.assertEqual("日数 原指示28日→入力21日（実績記録なし）", before["summary"])
        self.assertNotIn("交付済", str(before))
        for status in (None, "sent", "partial", "answered", "unknown"):
            with self.subTest(status=status):
                held = build(row(*entries), context=dict(CONTEXT, inquiry_status=status))["rows"][0]
                self.assertEqual(before["summary"], held["summary"])
        reflected = dict(CONTEXT, inquiry_status="reflected")
        self.assertIsNone(build(row(*entries), context=reflected)["rows"][0]["summary"])
        after = build(row(*entries, entry("actual", 20)), context=context)["rows"][0]
        self.assertEqual("日数 原指示28日→入力21日（実績20日）", after["summary"])
        values = {item["role"]: (item["value"], item["unit"]) for item in after["evidence"]}
        self.assertEqual([(28, "日"), (21, "日"), (20, "日")], [values[r] for r in ("original", "draft", "actual")])
        self.assertEqual({"prescription_id": 300, "version": 2, "old_line": 1}, after["return_ref"])

    def test_unlisted_drug_follows_zero_dispense_candidates_only(self):
        line = {"drug_name": "合成薬F", "code_system": "yj", "drug_code": "1124017F2030", "one_pack": False}
        other = dict(line, drug_name="合成薬G", drug_code="2149001F1020")
        base = {"patient_id": 10, "authorized": True, "voided_at": None, "original_read": True, "source_key": 7,
                "institution": "合成医院", "department": "内科", "prescription_kind": "regular", "version": 1}
        papers = [dict(base, prescription_id=100, issued_on="2026-01-01", lines=[line]),
                  dict(base, prescription_id=200, issued_on="2026-02-01", lines=[other]),
                  dict(base, prescription_id=300, version=2, issued_on="2026-03-01", lines=[other])]
        residual = {"adjustment_id": 1, "version": 1, "patient_id": 10, "authorized": True, "cancelled_at": None,
                    "category": "residual", "outcome": "not_dispensed", "scope": "linked", "role": "continue",
                    "prescription_id": 200, "prescription_version": 1, "source_prescription_id": 100,
                    "source_prescription_version": 1, "source_position": 1}
        found = zero.evaluate(10, 300, prescriptions=papers, adjustments=[residual], decisions=[], confirmations=[])
        result = build(row(), followups=found)
        self.assertEqual(("ok", 1, 0), (result["unlisted_status"], result["row_count"], result["unlisted_held"]))
        item, = result["unlisted"]
        self.assertEqual(["previous_regular", "non_dispensed_basis", "current_listing"], list(item)[:3])
        self.assertEqual([{"prescription_id": 200, "version": 1}], item["previous_regular"])
        self.assertEqual(("not_listed", None), (item["current_listing"], item["return_ref"]))
        for word in ("中止", "再開", "resume", "stop"):
            self.assertNotIn(word, str(result))
        self.assertEqual("unfetched", build(row())["unlisted_status"])
        self.assertEqual("unfetched", build(row(), followups={"status": "failed"})["unlisted_status"])
        self.assertEqual("stale", build(row(), followups=dict(found, current_id=999))["unlisted_status"])
        broken = dict(found, candidates=[{}])
        self.assertEqual("unfetched", build(row(), followups=broken)["unlisted_status"])
        self.assertEqual(1, build(row(), followups=dict(found, unresolved=[{}]))["unlisted_held"])

    def test_distinguishes_history_kinds_and_cancellation(self):
        result = shown(
            entry("do_source", 14, prescription_id=100, issued_on="2026-01-01", source_key=8),
            entry("previous_temporary", 14, prescription_id=200, issued_on="2026-02-01"),
            entry("previous_regular", 14, prescription_id=100, issued_on="2026-01-01"),
            entry("original", 28, issued_on="2026-03-01", cancelled=True), entry("draft", 14),
            entry("residual_applied", 7), entry("supply_reduction", 7))
        by_role = {item["role"]: item for item in result["evidence"]}
        self.assertEqual(["other_source", "latest_is_other_temporary"], by_role["do_source"]["flags"])
        self.assertEqual(["same_day_cancelled"], by_role["original"]["flags"])
        self.assertEqual(["previous_regular", "previous_temporary", "do_source"],
                         [item["role"] for item in result["evidence"]][:3])
        self.assertTrue({"residual_applied", "supply_reduction"} <= set(by_role))
        self.assertIsNone(result["summary"])
        self.assertIsNone(result["return_ref"])

    def test_four_value_states(self):
        cases = {"blank": entry("draft", None), "unfetched": entry("draft", 0, fetched=False),
                 "unconfirmed": entry("draft", 0, confirmed=False), "explicit_zero": entry("draft", 0),
                 "recorded": entry("draft", 1)}
        for state, item in cases.items():
            with self.subTest(state):
                self.assertEqual(state, shown(item)["evidence"][0]["state"])
        for item, expected in ((entry("draft", 0), "入力0日"), (entry("draft", ""), "入力空欄")):
            self.assertIn(expected, shown(entry("original", 28), item)["summary"])
        self.assertIsNone(shown(entry("original", 28), entry("draft", 21, fetched=False))["summary"])

    def test_notebook_and_manual_only_paths(self):
        book = shown(entry("notebook_actual", 20), entry("draft", 21))
        self.assertEqual(("notebook_only", None), (book["input_path"], book["summary"]))
        self.assertEqual({"draft", "notebook_actual"}, {item["role"] for item in book["evidence"]})
        noted = shown(entry("original", 28), entry("saved", 21), entry("notebook_actual", 20))
        self.assertEqual("日数 原指示28日→保存版21日（手帳実績20日）", noted["summary"])
        manual = build(row(manual={"days": 21}))["rows"][0]
        self.assertEqual(("manual_only", {"days": 21}), (manual["input_path"], manual["manual"]))

    def test_stale_evidence_is_dropped_and_manual_input_kept(self):
        source = row(entry("original", 28), entry("draft", 21), manual={"days": 21})
        cases = (({"allowed": False}, {}, "permission_lost"), ({}, {"patient_id": 11}, "patient_mismatch"),
                 ({}, {"version": 1}, "version_conflict"), ({}, {"prescription_id": 9}, "version_conflict"),
                 ({}, {"original_revision": "o0"}, "source_replaced"),
                 ({}, {"answer_revision": "a0"}, "answer_corrected"), ({"disabled": True}, {}, "turned_off"),
                 ({"patient_id": 1}, {"patient_id": True}, "patient_mismatch"))
        for now, then, reason in cases:
            with self.subTest(reason):
                item = deepcopy(source)
                for one in item["entries"]:
                    one["patient_id"] = now.get("patient_id", one["patient_id"])
                result = build(item, context=dict(CONTEXT, **now), expected=dict(CONTEXT, **then))
                self.assertEqual((True, [reason]), (result["disabled"], result["reasons"]))
                self.assertEqual([[], None, {"days": 21}],
                                 [result["rows"][0][key] for key in ("evidence", "return_ref", "manual")])
                self.assertEqual([], result["unlisted"])
        foreign = build(row(entry("original", 28, patient_id=11), manual={"days": 21}))
        self.assertEqual(["patient_mismatch"], foreign["reasons"])
        other_drug = shown(entry("original", 28, line_no=2), entry("draft", 21))
        self.assertEqual((1, ["draft"]), (other_drug["excluded_entries"], [e["role"] for e in other_drug["evidence"]]))

    def test_reads_without_side_effects_or_actions(self):
        context, rows = dict(CONTEXT), [row(entry("original", 28), entry("draft", 21), manual={"days": [21]})]
        before = deepcopy((context, rows))
        result = view.build(context, context, rows)
        result["rows"][0]["manual"]["days"].append(1)
        self.assertEqual(before, (context, rows))
        self.assertEqual({"disabled", "reasons", "rows", "row_count", "unlisted_status", "unlisted",
                          "unlisted_held"}, set(result))
        self.assertFalse({"action", "save", "adopt"} & set(result["rows"][0]))

    def test_invalid_input_is_rejected(self):
        for bad in ([row(entry("draft", True))], [row(entry("draft", 1, issued_on=1))], [row(entry("unknown", 1))], [row(), row()], [{"line_no": True}]):
            with self.subTest(bad=bad), self.assertRaises(InvalidFields):
                view.build(CONTEXT, CONTEXT, bad)
        with self.assertRaises(InvalidFields):
            view.build(dict(CONTEXT, version=True), CONTEXT, [])


if __name__ == "__main__":
    unittest.main()
