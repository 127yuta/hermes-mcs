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
    return {"patient_id": 10, "line_no": 1, "role": role, "field": "days", "value": value, "unit": unit,
            "prescription_id": 300, "prescription_version": 2, **extra}


def row(*entries, **extra):
    return {"line_no": 1, "drug_name": "合成薬A", "entries": list(entries), **extra}


def build(*rows, context=CONTEXT, expected=None, **kwargs):
    return view.build(context, context if expected is None else expected, list(rows), **kwargs)


def shown(*entries):
    return build(row(*entries))["rows"][0]


def zero_dispense_result():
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
    return zero.evaluate(10, 300, prescriptions=papers, adjustments=[residual], decisions=[], confirmations=[])


def unlisted_pair(**options):
    """前々回のA・Cに残薬調整があり、今回の処方はBだけ。元の保存行には欠番がある。"""
    a = dict(drug_name="合成錠A", code_system="yj", drug_code="1124017F2030", strength="10mg", position=2)
    b = dict(drug_name="合成錠B", code_system="yj", drug_code="2149001F1020", strength="別の規格", position=4)
    c = dict(drug_name="合成錠C", code_system="yj", drug_code="1124017F2049", position=7, note="合成の非表示情報")
    base = dict(patient_id=10, authorized=True, voided_at=None, original_read=True, source_key=7,
                institution="合成医院", department="内科", prescription_kind="regular", version=1)
    old = dict(base, prescription_id=100, issued_on="2026-01-01", lines=[a, b, c])
    previous = dict(base, prescription_id=200, issued_on="2026-02-01", lines=[b])
    current = dict(base, prescription_id=300, version=2, issued_on="2026-03-01", lines=[b])
    adjustment = dict(patient_id=10, authorized=True, version=1, cancelled_at=None, category="residual",
                      outcome="not_dispensed", scope="linked", role="continue", prescription_id=200,
                      prescription_version=1, source_prescription_id=100, source_prescription_version=1)
    records = [dict(adjustment, adjustment_id=1, source_position=1),
               dict(adjustment, adjustment_id=2, source_position=3),
               dict(adjustment, adjustment_id=3, source_position=1, outcome="removed")]
    return zero.evaluate(10, 300, prescriptions=[old, previous, current], adjustments=records,
                         decisions=[], confirmations=[], **options)


class SourceComparisonViewTest(unittest.TestCase):
    def test_two_missing_drugs_retain_only_their_recorded_names_and_evidence(self):
        earlier = unlisted_pair()
        display = unlisted_pair(for_display=True)
        self.assertEqual([item["revision"] for item in earlier["candidates"]],
                         [item["revision"] for item in display["candidates"]])
        result = build(row(), followups=display)
        self.assertEqual(result["row_count"], 1)
        a, c = result["unlisted"]
        self.assertEqual([a["source"]["drug_name"], c["source"]["drug_name"]], ["合成錠A", "合成錠C"])
        self.assertEqual((a["source"]["strength"], c["source"]["strength"]), ("10mg", None))
        self.assertEqual(a["source"]["issued_on"], "2026-01-01")
        self.assertEqual([e["adjustment_id"] for e in a["non_dispensed_basis"]], [1, 3])
        self.assertEqual(c["non_dispensed_basis"][0]["issued_on"], "2026-02-01")
        self.assertNotIn("合成の非表示情報", str(result))
        for other in (dict(patient_id=11), dict(issued_on="2026-03-02"), dict(allowed=False)):
            hidden = build(row(), followups=display, context=dict(CONTEXT, **other))
            self.assertEqual((hidden["unlisted_status"], hidden["unlisted"], hidden["unlisted_held"]),
                             ("stale", [], None))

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
        found = zero_dispense_result()
        result = build(row(), followups=found)
        self.assertEqual(("ok", 1, 0), (result["unlisted_status"], result["row_count"], result["unlisted_held"]))
        item, = result["unlisted"]
        self.assertEqual(["non_dispensed_prescription", "non_dispensed_basis", "current_listing"], list(item)[:3])
        self.assertEqual([{"prescription_id": 200, "version": 1}], item["non_dispensed_prescription"])
        self.assertEqual(("not_listed", None), (item["current_listing"], item["return_ref"]))
        for word in ("中止", "再開", "resume", "stop"):
            self.assertNotIn(word, str(result))
        self.assertEqual(set(zero._EVIDENCE), set(view._BASIS))
        noisy = deepcopy(found)
        noisy["candidates"][0]["evidence"][0]["note"] = "合成の追加項目"
        self.assertNotIn("note", build(row(), followups=noisy)["unlisted"][0]["non_dispensed_basis"][0])
        self.assertEqual("stale", build(row(), followups=dict(found, issue_versions=[[300, 1]]))["unlisted_status"])
        lost = build(row(), context=dict(CONTEXT, allowed=False), followups=found)
        self.assertEqual(("stale", []), (lost["unlisted_status"], lost["unlisted"]))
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
        self.assertEqual("日数 原指示28日→保存版21日（電子お薬手帳の調剤記録20日・交付実績は未確認）", noted["summary"])
        manual = build(row(manual={"days": 21}))["rows"][0]
        self.assertEqual(("manual_only", {"days": 21}), (manual["input_path"], manual["manual"]))

    def test_notebook_does_not_confirm_handover_or_replace_actual(self):
        base = [entry("original", 28), entry("saved", 21), entry("proposal", 21)]
        for extra in ({"cancelled": True}, {"prescription_version": 1}, {"source_key": 8}):
            with self.subTest(extra=extra):
                skipped = shown(*base, entry("notebook_actual", 20, **extra))
                self.assertEqual(shown(*base)["summary"], skipped["summary"])
        for value, options, expected in ((0, {}, "0日"), (None, {}, "空欄"), (20, {"fetched": False}, "未取得"),
                                         (20, {"confirmed": False}, "未確認")):
            with self.subTest(expected=expected):
                result = shown(*base, entry("notebook_actual", value, **options))
                self.assertIn(f"電子お薬手帳の調剤記録{expected}・交付実績は未確認", result["summary"])
                self.assertNotIn("交付済", result["summary"])
        both = shown(*base, entry("actual", 19), entry("notebook_actual", 20))
        self.assertIn("調剤実績19日・電子お薬手帳の調剤記録20日", both["summary"])
        self.assertNotIn("交付済", both["summary"])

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

    def assert_rejected(self, field, rows, context=CONTEXT):
        with self.assertRaises(InvalidFields) as caught:
            view.build(context, context, rows)
        self.assertEqual([field], caught.exception.fields)

    def test_rejects_untyped_values_instead_of_ignoring_them(self):
        for key, bad in (("fetched", 0), ("confirmed", 0), ("cancelled", 1), ("cancelled", "true"), ("unit", 5),
                         ("prescription_id", True), ("prescription_version", "2"), ("source_key", True),
                         ("value", float("nan")), ("value", float("inf")), ("value", "　 "), ("issued_on", "zzz")):
            with self.subTest(key=key, bad=bad):
                self.assert_rejected(f"rows.entries.{key}", [row(dict(entry("draft", 1), **{key: bad}))])
        self.assert_rejected("rows.drug_name", [row(drug_name=5)])
        for key, bad in (("issued_on", "zzz"), ("source_key", True)):
            self.assert_rejected("context", [], dict(CONTEXT, **{key: bad}))
        for key, bad in (("disabled", "yes"), ("disabled", 1), ("allowed", "yes"), ("allowed", 1)):
            with self.subTest(key=key, bad=bad):
                self.assert_rejected("context", [], dict(CONTEXT, **{key: bad}))

    def test_other_prescription_or_source_is_not_used_for_summary(self):
        for extra, flag in (({"prescription_id": 999}, "other_prescription"),
                            ({"prescription_version": 1}, "other_prescription"), ({"source_key": 8}, "other_source"),
                            ({"prescription_id": None}, "unidentified"),
                            ({"prescription_version": None}, "unidentified")):
            with self.subTest(extra=extra):
                result = shown(entry("original", 28, **extra), entry("draft", 21))
                self.assertEqual((None, None, "not_compared"),
                                 (result["summary"], result["return_ref"], result["summary_status"]))
                self.assertEqual([{"field": "days", "reason": "no_base"}], result["not_compared"])
                self.assertIn(flag, result["evidence"][0]["flags"])
                other_input = shown(entry("original", 28), entry("draft", 21, **extra), entry("saved", 14))
                self.assertEqual([{"field": "days", "reason": "no_input"}], other_input["not_compared"])
                actual = shown(entry("original", 28), entry("draft", 21), entry("actual", 20, **extra))
                self.assertIn("実績記録なし", actual["summary"])
        same = {"source_key": 7}
        self.assertIsNotNone(shown(entry("original", 28, **same), entry("draft", 21, **same))["summary"])
        unsourced = {key: value for key, value in CONTEXT.items() if key != "source_key"}
        result = build(row(entry("original", 28, **same), entry("draft", 21)), context=unsourced)["rows"][0]
        self.assertEqual((None, ["unidentified"]), (result["summary"], result["evidence"][0]["flags"]))

    def test_reflected_instruction_without_usable_value_is_not_replaced_by_original(self):
        reflected = dict(CONTEXT, inquiry_status="reflected")

        def compare(effective, draft=28, context=reflected):
            entries = [entry("original", 28), entry("draft", draft)] + ([effective] if effective else [])
            result = build(row(*entries), context=context)["rows"][0]
            return result["summary_status"], result["summary"], result["return_ref"], result["not_compared"]

        held = ("not_compared", None, None, [{"field": "days", "reason": "no_base"}])
        unusable = (entry("effective", 14, fetched=False), entry("effective", None),
                    entry("effective", 14, confirmed=False), entry("effective", 14, prescription_id=None))
        for effective in unusable:
            for draft in (28, 21):
                with self.subTest(effective=effective, draft=draft):
                    self.assertEqual(held, compare(effective, draft))
        # 照会が未反映、反映済みでも照会後指示がないか取消・別処方・別処方元なら、原指示を基準にする。
        for effective, context in ((unusable[0], CONTEXT), (None, reflected),
                                   (entry("effective", 14, cancelled=True), reflected),
                                   (entry("effective", 14, prescription_id=999), reflected),
                                   (entry("effective", 14, source_key=8), reflected)):
            with self.subTest(effective=effective, status=context.get("inquiry_status")):
                self.assertEqual("unchanged", compare(effective, context=context)[0])
                self.assertIn("原指示28日→入力21日", compare(effective, 21, context)[1])

    def test_values_of_different_types_are_not_compared_as_values(self):
        for base, now in (("28", 28), (28, "28")):
            with self.subTest(base=base, now=now):
                result = shown(entry("original", base), entry("draft", now))
                self.assertEqual((None, "not_compared", [{"field": "days", "reason": "type_mismatch"}]),
                                 (result["summary"], result["summary_status"], result["not_compared"]))
        self.assertEqual("unchanged", shown(entry("original", 28), entry("draft", 28.0))["summary_status"])

    def test_conflicting_values_are_not_resolved_by_order(self):
        for first, second, field_rows in (("original", "original", [entry("draft", 21)]),
                                          ("draft", "draft", [entry("original", 28)])):
            pair = [entry(first, 28), entry(second, 14)]
            for ordered in (pair, pair[::-1]):
                with self.subTest(role=first, values=[e["value"] for e in ordered]):
                    result = shown(*ordered, *field_rows)
                    self.assertEqual((None, "not_compared"), (result["summary"], result["summary_status"]))
                    self.assertEqual([{"field": "days", "reason": "value_conflict"}], result["not_compared"])
        kept = shown(entry("original", 28, cancelled=True), entry("original", 14), entry("draft", 21))
        self.assertIn("原指示14日→入力21日", kept["summary"])

    def test_no_summary_tells_unchanged_from_not_compared(self):
        same = shown(entry("original", 28), entry("draft", 28))
        self.assertEqual(("unchanged", []), (same["summary_status"], same["not_compared"]))
        for extra in ({"fetched": False}, {"confirmed": False}):
            with self.subTest(extra=extra):
                held = shown(entry("original", 28), entry("draft", 21, **extra), entry("saved", 28))
                self.assertEqual(("not_compared", [{"field": "days", "reason": "no_input"}]),
                                 (held["summary_status"], held["not_compared"]))
        self.assertEqual("not_compared", build(row())["rows"][0]["summary_status"])
        self.assertEqual("changed", shown(entry("original", 28), entry("draft", 21))["summary_status"])

    def test_cancellation_and_temporary_order_need_known_dates(self):
        for context_day, entry_day, flag in ((None, None, "cancelled"), ("2026-03-01", "2026-02-01", "cancelled"),
                                             ("2026-03-01", "2026-03-01", "same_day_cancelled")):
            with self.subTest(context_day=context_day, entry_day=entry_day):
                item = entry("original", 28, cancelled=True, issued_on=entry_day)
                result = build(row(item), context=dict(CONTEXT, issued_on=context_day))
                self.assertEqual([flag], result["rows"][0]["evidence"][0]["flags"])
        for mine, other in ((None, "2026-02-01"), ("2026-01-01", None)):
            with self.subTest(mine=mine, other=other):
                result = shown(entry("do_source", 14, prescription_id=100, issued_on=mine),
                               entry("previous_temporary", 14, prescription_id=200, issued_on=other))
                self.assertEqual(["temporary_order_unknown"], result["evidence"][1]["flags"])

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
        for bad in ([row(entry("draft", True))], [row(entry("draft", 1, issued_on=1))], [row(entry("unknown", 1))],
                    [row(), row()], [{"line_no": True}]):
            with self.subTest(bad=bad), self.assertRaises(InvalidFields):
                view.build(CONTEXT, CONTEXT, bad)
        with self.assertRaises(InvalidFields):
            view.build(dict(CONTEXT, version=True), CONTEXT, [])


if __name__ == "__main__":
    unittest.main()
