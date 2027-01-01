"""登録前比較と変更指示束ねの合成・元行逆引きの検証（#1805）— 完全合成データ。"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
import unittest

_MCS_DIR = str(Path(__file__).resolve().parents[2] / "mcs")
if _MCS_DIR not in sys.path:
    sys.path.insert(0, _MCS_DIR)
import _mcs_path  # noqa: E402, F401
from homecare_records import InvalidFields  # noqa: E402
import pharmacy_change_summary as cs  # noqa: E402

PREVIOUS = {"prescription_id": 300, "version": 2}


def _line(position, rp_no, name, **extra):
    return {"position": position, "rp_no": rp_no, "row_key": f"k{position}", "drug_name": name,
            "line_id": f"A-{position}", "line_kind": "regular", "timings": ["morning"], **extra}


def _current(lines):
    return {"issued_on": "2027-01-01", "prescription_kind": "regular", "lines": lines}


def _comparison(lines, *, line_pairs=None, missing=(), omitted=()):
    return {"previous": dict(PREVIOUS), "comparison_state": "ok",
            "line_pairs": line_pairs if line_pairs is not None else [[i, i] for i in range(1, len(lines) + 1)],
            "marks": {"lines": lines, "groups": [], "mixes": [], "missing": list(missing)},
            "omitted_candidates": list(omitted)}


def _same(position):
    return {"position": position, "state": "same", "fields": []}


def _method_changed(position):
    return {"position": position, "previous_position": position, "state": "changed", "fields": ["pack_exclusion"]}


def _item(index, *, timings=("evening",), before_position=None, after_position=None, before_version=2,
          stored_position=None, drug_key=None):
    before_position = index if before_position is None else before_position
    before = {"prescription_id": 300, "version": before_version, "position": before_position,
              "line_id": f"B-{index}"}
    after = {"position": after_position, "line_id": f"A-{index}"} if after_position is not None else None
    if stored_position is not None and after is not None:
        after["stored_position"] = stored_position
    return {"stable_key": f"stable-{index}", "drug_key": drug_key or f"code:yj:{index}", "rp_no": 1,
            "drug": {"drug_key": drug_key or f"code:yj:{index}"}, "effective_period": {"starts_on": "2027-01-10"},
            "timings": list(timings), "before_ref": before, "after_ref": after,
            "instruction_ref": {"origin_kind": "inquiry", "instruction_id": f"inst-{index}", "instruction_version": 1},
            "differences": {"timing": {"before": ["morning"], "after": list(timings)}}, "diff_axes": ["timing"],
            "recreated": False}


def _grouped(items, *, patient_id=10):
    keys = sorted({item["drug_key"] for item in items})
    groups = [{"group_key": "inst:test", "unit_kind": "instruction", "proved": True,
               "unproved_reasons": [], "drug_count": len(items), "drug_keys": keys,
               "rp_numbers": [1], "diff_axes": ["timing"], "timings": ["evening"], "items": list(items)}] if items else []
    return {"patient_id": patient_id, "status": "ready" if items else "no_change", "no_change_confirmed": not items,
            "has_uncertainty": False,
            "summary": {"instruction_count": len(groups), "diff_count": 0, "total_change_units": len(groups),
                        "affected_drug_count": len(keys), "affected_drug_keys": keys, "uncomparable_count": 0,
                        "uncomparable_reasons": [], "comparison_fetch_count": 1},
            "groups": groups, "uncomparable": []}


def _raw_record(index, *, instruction_id="inst-pre"):
    return {"patient_id": 10, "source_key": 1, "department": "内科",
            "base_edition": {"prescription_id": 300, "version": 2},
            "instruction_id": instruction_id, "origin_kind": "inquiry", "instruction_version": 1,
            "change_kind": "timing", "timings": ["evening"], "rp_no": 1,
            "effective_period": {"starts_on": "2027-01-10", "ends_on": "2027-01-23"},
            "code_system": "yj", "drug_code": f"1111001F{index:04d}", "drug_name": f"合成薬{index}",
            "strength": "5mg",
            "before_ref": {"prescription_id": 300, "version": 2, "position": index, "origin_position": index,
                           "line_id": f"B-{index}", "rp_no": 1},
            "after_ref": {"position": index},
            "timing_diff": {"before": ["morning"], "after": ["evening"]}}


class TestPharmacyChangeSummary(unittest.TestCase):
    def test_twenty_drug_exclusive_counts_previous_only_dedupe_and_timing_reverse_index(self):
        current_lines = [_line(i, (i - 1) // 5 + 1, f"合成薬{i}") for i in range(1, 21)]
        current = _current(current_lines)
        marks = [_same(i) for i in range(1, 18)] + [_method_changed(i) for i in range(18, 21)]
        missing = [{"position": 30, "state": "missing", "text": "合成前回薬F"}]
        omitted = [{"prescription_id": 300, "version": 2, "position": 30, "drug_name": "合成前回薬F"},
                   {"prescription_id": 300, "version": 2, "position": 31, "drug_name": "合成前回薬G"}]
        comparison = _comparison(marks, missing=missing, omitted=omitted)
        grouped = _grouped([_item(18, timings=("evening", "morning"), after_position=18)])
        snapshot = deepcopy((current, comparison, grouped))

        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                grouped_changes=grouped)

        dispensing = result["dispensing"]
        self.assertEqual((dispensing["total_drugs"], dispensing["same_count"], dispensing["changed_count"],
                          dispensing["new_only_count"], dispensing["uncomparable_count"]), (20, 17, 3, 0, 0))
        previous_only = result["previous_only"]
        self.assertEqual((previous_only["total_count"], previous_only["omitted_count"],
                          previous_only["uncertain_count"], previous_only["asserted_discontinued"]), (2, 2, 0, False))
        self.assertEqual([item["source"]["position"] for item in previous_only["items"]], [30, 31])
        self.assertTrue(all("中止" not in item["label"] for item in previous_only["items"]))
        reference, = result["change_references"]
        self.assertEqual((reference["current_position"], reference["current_comparison_position"],
                          reference["dispensing_bucket"], reference["match_status"]),
                         (18, 18, "dispensing_changed", "current_line"))
        self.assertEqual(reference["timings"], ["morning", "evening"])
        timing_index = {entry["timing"]: entry["reference_ids"] for entry in result["reverse_index"]["timings"]}
        self.assertIn(reference["reference_id"], timing_index["morning"])
        self.assertIn(reference["reference_id"], timing_index["evening"])
        previous_index = {entry["source"]["position"]: entry for entry in result["reverse_index"]["previous_lines"]}
        self.assertEqual(previous_index[30]["previous_only_state"], "not_in_current")
        self.assertEqual(previous_index[30]["reference_ids"], [])
        self.assertNotIn("zero_dispense", result)
        self.assertEqual((current, comparison, grouped), snapshot)
        self.assertTrue(result["change_summary"]["counts_consistent"])

    def test_gap_reorder_and_edition_mismatch_use_comparison_numbers_without_inventing_current_edition(self):
        current = _current([_line(10, 1, "合成薬A"), _line(20, 1, "合成薬B", line_id="A-1"),
                            _line(30, 2, "合成薬C")])
        marks = [_same(1), {"position": 2, "state": "changed", "fields": ["pack_exclusion"]}, _same(3)]
        comparison = _comparison(marks, line_pairs=[[7, 2]])
        grouped = _grouped([
            _item(1, after_position=2, stored_position=20),
            _item(2, before_position=7, after_position=None),
            _item(3, before_position=7, before_version=1, after_position=None),
        ])
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                grouped_changes=grouped)
        direct, paired, wrong_version = result["change_references"]
        self.assertEqual((direct["current_comparison_position"], direct["current_position"],
                          direct["match_status"]), (2, 20, "current_line"))
        self.assertEqual((paired["current_comparison_position"], paired["current_position"],
                          paired["match_status"]), (2, 20, "current_line"))
        self.assertEqual((wrong_version["current_position"], wrong_version["previous_source"],
                          wrong_version["match_status"]), (None, None, "conflicting"))
        current_index = {entry["position"]: entry["reference_ids"] for entry in result["reverse_index"]["current_lines"]}
        self.assertEqual(set(current_index[20]), {direct["reference_id"], paired["reference_id"]})
        self.assertTrue(all("prescription_id" not in (ref["after_ref"] or {}) for ref in result["change_references"]))

    def test_missing_or_unclear_evidence_never_becomes_no_change(self):
        current = _current([_line(1, 1, "合成薬A")])
        comparison = _comparison([_same(1)])
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison)
        self.assertEqual((result["grouped_changes"]["status"], result["grouped_changes"]["no_change_confirmed"],
                          result["grouped_changes"]["uncomparable"][0]["detail_reason"]),
                         ("uncomparable", False, "missing_change_records"))
        with self.assertRaises(InvalidFields):
            cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                           change_records=[_raw_record(1)], grouped_changes=_grouped([_item(1)]))
        with self.assertRaises(InvalidFields):
            cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                           grouped_changes=_grouped([_item(1)]), grouping_options={})

    def test_raw_records_stay_independent_diffs_when_current_edition_is_not_proven(self):
        current_lines = [_line(1, 1, "合成薬1"), _line(2, 1, "合成薬2")]
        current = _current(current_lines)
        marks = [_method_changed(1), _method_changed(2)]
        comparison = _comparison(marks)
        records = [dict(_raw_record(n), comparison_item=("groups", 1)) for n in (1, 2)]
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                change_records=records)
        summary = result["grouped_changes"]["summary"]
        self.assertEqual((summary["instruction_count"], summary["diff_count"], summary["affected_drug_count"]),
                         (0, 2, 2))
        self.assertTrue(all(group["unit_kind"] == "diff" and not group["proved"]
                            for group in result["grouped_changes"]["groups"]))
        self.assertTrue(all(group["current_edition"] is None for group in result["grouped_changes"]["groups"]))
        self.assertEqual([ref["current_position"] for ref in result["change_references"]], [1, 2])
        self.assertTrue(all((ref["after_ref"] or {}).get("prescription_id") is None
                            for ref in result["change_references"]))

    def test_different_previous_rows_are_not_deduplicated_and_unknown_absence_is_not_non_delivery(self):
        current = _current([_line(1, 1, "合成薬A")])
        missing = [{"position": 9, "state": "missing", "text": "合成前回薬F"},
                   {"position": 10, "state": "uncertain", "text": "合成前回薬G"}]
        omitted = [{"prescription_id": 300, "version": 2, "position": 9, "drug_name": "合成前回薬F"},
                   {"prescription_id": 300, "version": 2, "position": 10, "drug_name": "合成前回薬G"},
                   {"prescription_id": 300, "version": 1, "position": 9, "drug_name": "合成旧版薬F"}]
        comparison = _comparison([_same(1)], missing=missing, omitted=omitted)
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                grouped_changes=_grouped([]))
        self.assertEqual((result["previous_only"]["total_count"], result["previous_only"]["omitted_count"],
                          result["previous_only"]["uncertain_count"]), (3, 2, 1))
        states = [entry["previous_only_state"] for entry in result["reverse_index"]["previous_lines"]]
        self.assertEqual(states.count("not_in_current"), 2)
        self.assertEqual(states.count("uncertain_match"), 1)
        self.assertFalse(result["previous_only"]["asserted_discontinued"])
        self.assertTrue(all("交付なし" not in item["label"] and "中止" not in item["label"]
                            for item in result["previous_only"]["items"]))

    def test_independent_evening_instructions_and_unresolved_item_keep_their_references(self):
        comparison = _comparison([_same(1), _same(2)])
        item = dict(kind="packing", status="different", current_positions=[1, 2], previous_positions=[1, 2],
                    timings=["evening"], changed_axes=["note"])
        comparison["instruction_comparison"] = {"items": [item, dict(item), dict(item, status="uncomparable",
                                                     current_positions=[1], previous_positions=[])]}
        current = dict(_current([_line(n, 1, f"合成薬{n}", timings=["morning", "evening"]) for n in (1, 2)]),
                       selection=comparison)
        result = cs.summarize_change_comparison(current, patient_id=10)
        groups = result["grouped_changes"]["groups"]
        self.assertCountEqual([g["comparison_item"]["number"] for g in groups], [1, 2])
        self.assertEqual(len({g["group_key"] for g in groups}), 2)
        self.assertEqual([g["drug_count"] for g in groups], [2, 2])
        self.assertEqual(len(result["change_navigation"]["reasons"]), 2)
        ref, = [r for r in result["change_references"] if r["unit_kind"] == "uncomparable"]
        self.assertIsNone(ref["group_key"])
        self.assertEqual(ref["comparison_item"], dict(collection="instruction_comparison", number=3))
        self.assertEqual((ref["change_kind"], ref["timings"]), ("packing", ["evening"]))
        self.assertNotIn(ref["reference_id"], result["reverse_index"]["timings"][0]["reference_ids"])
        self.assertTrue(result["change_summary"]["counts_consistent"])

    def test_removed_preparation_and_mix_marks_reach_grouping_references_and_navigation(self):
        for key, kind in (("groups", "separate"), ("mixes", "mix")):
            with self.subTest(key=key):
                current = _current([_line(1, 1, "合成薬A")])
                comparison = _comparison([_same(1)])
                comparison["marks"][key] = [{"state": "missing", "kind": kind, "positions": [],
                                             "previous_positions": [1], "number": None, "previous_number": 4,
                                             "fields": []}]
                current["selection"] = comparison
                result = cs.summarize_change_comparison(current, patient_id=10)
                self.assertEqual(result["dispensing"]["changed_count"], 1)
                self.assertEqual(result["grouped_changes"]["status"], "ready")
                reference, = result["change_references"]
                self.assertEqual((reference["match_status"], reference["current_comparison_position"],
                                  reference["current_position"]), ("current_line", 1, 1))
                self.assertEqual(len(result["change_navigation"]["reasons"]), 1)
                self.assertTrue(result["change_summary"]["counts_consistent"])

    def test_after_position_is_input_order_and_line_id_must_still_exist(self):
        reordered = _current([_line(2, 1, "合成薬A", line_id="A-1"), _line(1, 1, "合成薬B", line_id="A-2")])
        comparison = _comparison([_same(1), _same(2)])
        item = _item(1, after_position=1)
        result = cs.summarize_change_comparison(reordered, patient_id=10, comparison=comparison,
                                                grouped_changes=_grouped([item]))
        reference, = result["change_references"]
        self.assertEqual((reference["current_comparison_position"], reference["current_position"],
                          reference["match_status"]), (1, 2, "current_line"))

        sparse = _current([_line(5, 1, "合成薬A", line_id="A-1")])
        result = cs.summarize_change_comparison(sparse, patient_id=10, comparison=_comparison([_same(1)]),
                                                grouped_changes=_grouped([_item(1, after_position=5)]))
        self.assertEqual((result["change_references"][0]["current_position"],
                          result["change_references"][0]["match_status"]), (None, "conflicting"))

        replaced = _current([_line(1, 1, "合成薬A", line_id="L-NEW")])
        item = _item(1, after_position=1)
        item["after_ref"]["line_id"] = "L-OLD"
        result = cs.summarize_change_comparison(replaced, patient_id=10, comparison=_comparison([_same(1)]),
                                                grouped_changes=_grouped([item]))
        self.assertEqual(result["change_references"][0]["match_status"], "conflicting")
        self.assertEqual(result["change_navigation"], {"reasons": []})

    def test_nested_other_patient_or_denied_grouped_input_is_rejected(self):
        mutations = (
            lambda grouped: grouped.update(patient_id=0),
            lambda grouped: grouped["groups"][0].update(patient_id=99),
            lambda grouped: grouped["groups"][0]["items"][0].update(authorized=False),
            lambda grouped: grouped["groups"][0]["items"][0].update(void_kind="wrong_patient"),
            lambda grouped: grouped["groups"][0]["items"][0]["before_ref"].update(patient_id=99),
            lambda grouped: grouped["groups"][0]["items"][0]["after_ref"].update(scope="forbidden"),
            lambda grouped: grouped["uncomparable"].append({"patient_id": 99}),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                grouped = _grouped([_item(1, after_position=1)])
                mutate(grouped)
                with self.assertRaises(InvalidFields):
                    cs.summarize_change_comparison(_current([_line(1, 1, "合成薬A")]), patient_id=10,
                                                   comparison=_comparison([_same(1)]), grouped_changes=grouped)

    def test_current_or_comparison_scope_mismatch_does_not_leak_or_navigate(self):
        comparison = _comparison([_same(1)])
        current = dict(_current([_line(1, 1, "合成薬A")]), patient_id=99)
        with self.assertRaises(InvalidFields):
            cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                           grouped_changes=_grouped([]))
        for extra in ({"patient_id": 99}, {"authorized": False}, {"permitted": False}, {"scope": "forbidden"}):
            with self.subTest(extra=extra):
                scoped = dict(comparison, **extra)
                result = cs.summarize_change_comparison(
                    dict(_current([_line(1, 1, "合成薬A")]), patient_id=10), patient_id=10, comparison=scoped,
                    grouped_changes=_grouped([_item(1, after_position=1)]))
                self.assertEqual(result["status"], "not_fetched")
                self.assertEqual(result["change_navigation"], {"reasons": []})
                self.assertIsNone(result["change_summary"]["comparison_fetch_count"])

    def test_current_edition_mismatch_stays_conflicting_without_blocking_a_matching_edition(self):
        current = dict(_current([_line(1, 1, "合成薬A")]), patient_id=10, prescription_id=500, current_version=1)
        comparison = _comparison([_same(1)])

        matching = _grouped([_item(1, after_position=1)])
        matching["groups"][0]["current_edition"] = {"prescription_id": 500, "version": 1}
        matching["groups"][0]["items"][0]["after_ref"].update(prescription_id=500, version=1)
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                grouped_changes=matching)
        self.assertEqual(result["change_references"][0]["match_status"], "current_line")

        wrong_group = _grouped([_item(1, after_position=1)])
        wrong_group["groups"][0]["current_edition"] = {"prescription_id": 500, "version": 2}
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                grouped_changes=wrong_group)
        self.assertEqual(result["change_references"][0]["match_status"], "conflicting")

        wrong_after = _grouped([_item(1, after_position=1)])
        wrong_after["groups"][0]["current_edition"] = {"prescription_id": 500, "version": 1}
        wrong_after["groups"][0]["items"][0]["after_ref"].update(prescription_id=500, version=2)
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                grouped_changes=wrong_after)
        self.assertEqual(result["change_references"][0]["match_status"], "conflicting")
        self.assertEqual(result["change_navigation"], {"reasons": []})

    def test_same_drug_confirmed_items_with_distinct_instructions_are_not_deduplicated(self):
        comparison = _comparison([_same(1)])
        current = dict(_current([_line(1, 1, "合成薬A")]), source_id=1, department="内科", selection=comparison)

        def change(reason_id):
            return {"position": 1, "role": "continue", "relation": "replace",
                    "previous": {"prescription_id": 300, "version": 2, "position": 1},
                    "timings": ["evening"], "starts_on": "2027-01-10", "ends_on": "2027-01-23",
                    "evidence": "change_reason", "reason_id": reason_id, "reason_version": 1,
                    "confirmation": "confirmed"}

        current["medication_changes"] = [change(101), change(102)]
        result = cs.summarize_change_comparison(current, patient_id=10)
        summary = result["grouped_changes"]["summary"]
        self.assertEqual((summary["diff_count"], summary["affected_drug_count"]), (2, 1))
        self.assertEqual(len(result["change_references"]), 2)
        self.assertEqual({ref["instruction_ref"]["instruction_id"] for ref in result["change_references"]},
                         {101, 102})

    def test_change_position_is_an_ordinal_and_never_substitutes_a_missing_rp(self):
        item = dict(position=1, role="temporary", relation="replace", confirmation="confirmed",
                    previous=dict(PREVIOUS, position=1, rp_no=9), starts_on="2027-01-10", evidence="prescription")
        for rp in (4, None):
            with self.subTest(rp=rp):
                current = _current([_line(7, rp, "合成薬A"), _line(1, 2, "合成薬B")])
                current.update(selection=_comparison([_same(1), _same(2)]), medication_changes=[item])
                result = cs.summarize_change_comparison(current, patient_id=10)
                ref, = result["change_references"]
                self.assertEqual((ref["current_position"], ref["rp_no"]), (7, rp))
                self.assertEqual((ref["after_ref"]["position"], ref["after_ref"]["stored_position"]), (1, 7))

                group, = result["grouped_changes"]["groups"]
                self.assertEqual(group["items"][0]["drug"]["drug_name"], "合成薬A")
                self.assertEqual(group["rp_numbers"], [] if rp is None else [rp])

    def test_missing_change_target_cannot_be_replaced_by_a_pair_with_the_previous_row(self):
        before = dict(PREVIOUS, position=1, rp_no=9)
        for pos, name in ((7, "合成薬A"), (99, "合成薬A"), (1, ""), (None, "合成薬A")):
            with self.subTest(position=pos, name=name):
                item = dict(relation="stop", previous=before, confirmation="confirmed",
                            starts_on="2027-01-10", evidence="prescription")
                if pos is not None:
                    item.update(position=pos, role="temporary", relation="replace")
                current = _current([_line(7, 4, name), _line(1, 2, "合成薬B")])
                comparison = _comparison([_same(1), _same(2)]) if name else _comparison([_same(2)], line_pairs=[[1, 2]])
                current.update(selection=comparison, medication_changes=[item])
                result = cs.summarize_change_comparison(current, patient_id=10)
                ref, = result["change_references"]
                self.assertIsNone(ref["rp_no"])
                self.assertIsNone(ref["current_position"])
                self.assertEqual(ref["match_status"], "conflicting" if pos is not None else "unmatched")
                self.assertEqual(result["change_navigation"]["reasons"], [])

    def test_removed_group_without_a_valid_current_slot_keeps_only_the_row(self):
        for before, expected in (("夕", ["evening"]), ("（空）", [])):
            comparison = _comparison([_same(1)])
            comparison["marks"]["groups"] = [dict(state="missing", kind="separate", previous_positions=[1],
                positions=[], previous_number=2, number=None, fields=[dict(key="timings", before=before, after="（空）")])]
            current = dict(_current([_line(1, 1, "合成薬A")]), selection=comparison)
            result = cs.summarize_change_comparison(current, patient_id=10)
            ref, = result["change_references"]
            self.assertEqual(ref["timings"], [])
            self.assertEqual(ref.get("before_timings", []), expected)
            self.assertEqual(result["change_summary"]["affected_timing_count"], 0)
            target, = result["change_navigation"]["reasons"][0]["targets"]
            self.assertIsNone(target["timing"])

    def test_confirmed_role_alone_leaves_the_line_comparison_intact(self):
        for role, mark, status, count in (
            ("continue", _same(1), "no_change", 0), ("temporary", _same(1), "no_change", 0),
            ("continue", _method_changed(1), "ready", 1),
            ("new", dict(position=1, state="added", fields=[]), "ready", 1),
        ):
            with self.subTest(role=role, mark=mark):
                comparison = _comparison([mark], line_pairs=[] if role == "new" else [[1, 1]])
                change = dict(position=1, role=role, relation="none", starts_on="2027-01-01",
                              evidence="prescription", confirmation="confirmed")
                current = dict(_current([_line(1, 1, "合成薬A")]), selection=comparison, medication_changes=[change])
                result = cs.summarize_change_comparison(current, patient_id=10)
                self.assertEqual(result["grouped_changes"]["status"], status)
                self.assertEqual(result["grouped_changes"]["uncomparable"], [])
                self.assertEqual(result["change_summary"]["diff_count"], count)

    def test_generated_timing_change_uses_after_timing_for_navigation(self):
        line = _line(1, 1, "合成薬A", timings=["evening"])
        current = _current([line])
        mark = {"position": 1, "previous_position": 1, "state": "changed",
                "fields": [{"key": "timings", "before": "朝", "after": "夕"}]}
        comparison = _comparison([mark])
        current["selection"] = comparison
        result = cs.summarize_change_comparison(current, patient_id=10)
        reference, = result["change_references"]
        self.assertEqual(reference["timings"], ["evening"])
        self.assertEqual(reference["before_timings"], ["morning"])
        timing_index = {entry["timing"]: entry["reference_ids"] for entry in result["reverse_index"]["timings"]}
        self.assertEqual(list(timing_index), ["evening"])
        self.assertEqual(result["change_summary"]["affected_timing_count"], 1)
        targets = result["change_navigation"]["reasons"][0]["targets"]
        self.assertTrue(targets)
        self.assertTrue(all(target["timing"] == "evening" for target in targets))

    def test_unfetched_comparison_does_not_create_destinations_or_zero_fetch_count(self):
        result = cs.summarize_change_comparison(
            _current([_line(1, 1, "合成薬A")]), patient_id=10, comparison={"state": "not_fetched"},
            grouped_changes=_grouped([_item(1, after_position=1)]))
        self.assertEqual(result["change_navigation"], {"reasons": []})
        self.assertEqual(result["reverse_index"]["current_lines"], [])
        self.assertIsNone(result["change_summary"]["comparison_fetch_count"])
        self.assertNotEqual(result["change_references"][0]["match_status"], "current_line")

    def test_previous_only_source_key_treats_prescription_id_text_and_int_as_same_source(self):
        current = _current([_line(1, 1, "合成薬A")])
        omitted = [{"prescription_id": "300", "version": 2, "position": 9, "drug_name": "合成前回薬F"}]
        comparison = _comparison([_same(1)], omitted=omitted)
        item = _item(9, before_position=9, after_position=None)
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                grouped_changes=_grouped([item]))
        reference, = result["change_references"]
        self.assertEqual(reference["match_status"], "previous_only")
        previous_entry, = [entry for entry in result["reverse_index"]["previous_lines"]
                           if entry["source"]["position"] == 9]
        self.assertEqual(previous_entry["reference_ids"], [reference["reference_id"]])

    def test_uncomparable_references_do_not_count_as_affected_timings(self):
        grouped = _grouped([_item(1, timings=("evening",), after_position=1)])
        uncomparable = dict(_item(1, timings=("morning",), after_position=1),
                            reason="undecidable", detail_reason="synthetic_uncomparable")
        grouped["uncomparable"] = [uncomparable]
        grouped["summary"]["uncomparable_count"] = 1
        grouped["summary"]["uncomparable_reasons"] = ["undecidable"]
        result = cs.summarize_change_comparison(_current([_line(1, 1, "合成薬A")]), patient_id=10,
                                                comparison=_comparison([_same(1)]), grouped_changes=grouped)
        self.assertEqual([entry["timing"] for entry in result["reverse_index"]["timings"]], ["evening"])
        self.assertEqual(result["change_summary"]["affected_timing_count"], 1)
        self.assertTrue(result["change_summary"]["counts_consistent"])

    def test_disabled_result_has_complete_null_change_summary(self):
        result = cs.summarize_change_comparison(None, patient_id=10, disabled=True)
        self.assertEqual(result["status"], "disabled")
        self.assertIsNone(result["grouped_changes"])
        expected = {"total_drugs", "same_count", "changed_count", "new_only_count", "uncomparable_count",
                    "previous_only_total_count", "previous_only_omitted_count", "previous_only_uncertain_count",
                    "instruction_count", "diff_count", "total_change_units", "affected_drug_count",
                    "affected_timing_count", "comparison_fetch_count", "counts_consistent"}
        self.assertEqual(set(result["change_summary"]), expected)
        self.assertTrue(all(value is None for value in result["change_summary"].values()))
        self.assertEqual(result["reverse_index"], {"current_lines": [], "previous_lines": [], "timings": []})

    def test_previous_only_change_reference_uses_deduplicated_basis_and_reverse_link(self):
        current = _current([_line(1, 1, "合成薬A")])
        missing = [{"position": 9, "state": "missing", "text": "合成前回薬F"}]
        omitted = [{"prescription_id": 300, "version": 2, "position": 9, "drug_name": "合成前回薬F"}]
        comparison = _comparison([_same(1)], missing=missing, omitted=omitted)
        item = _item(9, before_position=9, after_position=None)
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                grouped_changes=_grouped([item]))
        reference, = result["change_references"]
        self.assertEqual((reference["match_status"], reference["dispensing_bucket"]),
                         ("previous_only", "previous_only_omitted"))
        self.assertEqual(reference["basis_kinds"], ["marks_missing", "omitted_candidate"])
        previous_entry, = [entry for entry in result["reverse_index"]["previous_lines"]
                           if entry["source"]["position"] == 9]
        self.assertEqual(previous_entry["reference_ids"], [reference["reference_id"]])
        self.assertTrue(result["change_summary"]["counts_consistent"])

    def test_bound_selection_derives_unsaved_diff_without_inventing_edition_or_patient(self):
        current = dict(_current([_line(1, 1, "合成薬A")]), patient_id=10, source_id=1, department="内科")
        comparison = _comparison([_method_changed(1)])
        current["selection"] = comparison
        result = cs.summarize_change_comparison(current, patient_id=10)
        grouped = result["grouped_changes"]
        self.assertEqual((grouped["status"], grouped["summary"]["diff_count"],
                          grouped["summary"]["affected_drug_count"]), ("ready", 1, 1))
        self.assertIsNone(grouped["groups"][0]["current_edition"])
        self.assertNotIn("patient_id", grouped)
        self.assertEqual(result["change_summary"]["comparison_fetch_count"], 0)
        self.assertTrue(result["change_summary"]["counts_consistent"])

    def test_grouped_input_is_stripped_recursively_and_empty_records_conflict(self):
        grouped = _grouped([_item(1, after_position=1)])
        grouped["groups"][0]["patient_id"] = 10
        grouped["groups"][0]["items"][0]["before_ref"]["patient_id"] = 10
        current = _current([_line(1, 1, "合成薬A")])
        comparison = _comparison([_method_changed(1)])
        result = cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                                grouped_changes=grouped)
        self.assertNotIn("patient_id", result["grouped_changes"]["groups"][0])
        self.assertNotIn("patient_id", result["change_references"][0]["before_ref"])
        with self.assertRaises(InvalidFields):
            cs.summarize_change_comparison(current, patient_id=10, comparison=comparison,
                                           change_records=[], grouped_changes=_grouped([]))


if __name__ == "__main__":
    unittest.main()
