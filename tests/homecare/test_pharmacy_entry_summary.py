"""処方画面 36-1: 調剤・服用2行要約の純粋算出テスト（#1875）— 完全合成データ。"""
from __future__ import annotations

import copy
from pathlib import Path
import sys
import time
import unittest

_MCS = str(Path(__file__).resolve().parents[2] / "mcs")
if _MCS not in sys.path:
    sys.path.insert(0, _MCS)
import _mcs_path  # noqa: E402,F401

from homecare_records import InvalidFields  # noqa: E402
import pharmacy_copy as pcopy  # noqa: E402
import pharmacy_entry_summary as summary  # noqa: E402
import pharmacy_regular_continuation as cont  # noqa: E402


def _line(pos, rp_no, name, **extra):
    return {"position": pos, "rp_no": rp_no, "row_key": f"k{pos}", "drug_name": name, "line_kind": "regular",
        "usage": "1日1回朝食後", "timings": ["morning"], "direction": {"form": "1", "form_name": "", "supplements": []},
            "dose": "1錠", "days": 14, **extra}


def _cont_entry(pos, rp_no, *, prev_start="2026-12-18", prev_end="2026-12-31", prev_rx_extra=None, cur_extra=None):
    return {"current_line": {"position": pos, "rp_no": rp_no, "line_kind": "regular",
        "direction": {"form": "1", "supplements": []}, "days": 14, **(cur_extra or {})},
            "previous_prescription": {"prescription_id": 500, "version": 2, "prescription_kind": "regular",
                "period_confirmed_by": 10, "period_confirmed_at": 1735600000.0, **(prev_rx_extra or {})},
            "previous_line": {"position": pos, "stored_position": pos, "line_kind": "regular",
                "direction": {"form": "1", "supplements": []}, "started_on": prev_start, "ended_on": prev_end,
                    "days": 14}}


def _compared(previous, current):
    return {"previous": {"prescription_id": 500, "version": 2}, "comparison_state": "ok",
            **pcopy.course_details({"patient_id": 1, "lines": previous, "prep_groups": [], "mixes": []},
                                   {"patient_id": 1, "lines": current, "prep_groups": [], "mixes": []},
                                   generics=None, include_line_pairs=True)}


class PharmacyEntrySummaryTest(unittest.TestCase):
    def test_dispensing_4buckets_targets_packing_unspecified_and_course_details_12drugs_4rps(self):
        prev_lines = [_line(i, (i - 1) // 3 + 1, f"合成薬{i}") for i in range(1, 12)]
        cur_lines = [_line(i, (i - 1) // 3 + 1, f"合成薬{i}", days=28 if i == 2 else 14) for i in range(1,
            12)] + [_line(12, 4, "合成新規薬12")]
        prev_rx = {"patient_id": 1, "lines": prev_lines, "prep_groups": [{"group_no": 1, "kind": "one_pack",
            "label": "", "timings": ["morning"], "note": "", "positions": [1]}], "mixes": []}
        cur_rx = {"patient_id": 1, "lines": cur_lines, "prep_groups": [{"group_no": 1, "kind": "one_pack", "label": "",
            "timings": ["morning", "evening"], "note": "", "positions": [1]}], "mixes": []}
        cd = pcopy.course_details(prev_rx, cur_rx, generics=None, include_line_pairs=True)
        cd["marks"]["lines"].append({"position": 4, "state": "uncertain", "fields": []})
        cmp_d = {"previous": {"prescription_id": 500, "version": 2}, "state": "ok", **cd,
            "line_pairs": {i: i for i in range(1, 12)},
                 "instruction_comparison": {"items": [{"kind": "processing", "status": "different",
                     "current_positions": [1], "timings": ["morning"]},
                                                      {"kind": "residual_adjustment", "status": "different",
                                                          "current_positions": [2], "timings": ["evening"]}]}}
        current = {"issued_on": "2026-12-28", "prescription_kind": "regular", "lines": cur_lines,
            "prep_groups": cur_rx["prep_groups"],
                   "instructions": [{"kind": "packing", "targets": [{"scope": "line", "number": 1}],
                       "timings": ["morning"], "_needsReconfirm": True},
                                    {"kind": "processing", "targets": [{"scope": "rp", "number": 2}],
                                        "_needsReconfirm": True},
                                    {"kind": "packing", "targets": [{"scope": "prescription"}],
                                        "_needsReconfirm": True},
                                    {"kind": "residual_adjustment", "targets": [{"scope": "line", "number": 2}],
                                        "timings": ["evening"]}]}
        carry = {"history": {"source": "present"}, "rows": [{"position": p,
            "source": None if p == 12 else {"prescription_id": 500, "version": 2, "position": p, "stored_position": p},
                 "period": {"eligible": True, "next_start": "2027-01-01", "reasons": []},
                     "packing": [{"timing": "morning", "reasons": ["no_source"] if p == 12 else ["packing_unspecified"],
                         "previous": [], "current": [], "eligible": False}]} for p in range(1, 13)]}
        before = copy.deepcopy((current, cmp_d, carry))
        res = summary.summarize_entry(current, comparison=cmp_d, carryover=carry,
            missing_inputs=[{"position": 3, "field": "amount", "reason": "missing_required"}])
        self.assertEqual((current, cmp_d, carry), before)
        d = res["dispensing"]
        self.assertEqual((d["total_drugs"], d["same_count"], d["changed_count"], d["new_only_count"],
            d["uncomparable_count"], d["residual_adjustment_count"], d["days_only_diff_count"]), (12, 9, 1, 1, 1, 1, 1))
        self.assertEqual((res["administration"]["total_rps"], res["attention"]),
            (4, {"missing_input_count": 1, "reconfirm_count": 3}))
        chg = res["references"]["dispensing_changed"][0]
        self.assertEqual((chg["position"], chg["rp_no"], chg["drug_name"], chg["timings"], chg["basis_kinds"],
            chg["source"]),
                         (1, 1, "合成薬1", ["morning", "evening"], ["one_pack", "processing"],
                             {"prescription_id": 500, "version": 2, "position": 1, "stored_position": 1}))
        self.assertEqual((res["references"]["new_only"][0]["position"], res["references"]["new_only"][0]["drug_name"]),
            (12, "合成新規薬12"))
        rc = res["references"]["reconfirm"]
        self.assertEqual(([rc[0]["position"], rc[0]["drug_name"]], rc[1]["positions"], rc[1]["drugs"],
            len(rc[2]["positions"])), ([1, "合成薬1"], [4, 5, 6], ["合成薬4", "合成薬5", "合成薬6"], 12))
        renumbered = [{**x, "position": 100 - x["position"]} for x in current["lines"]]
        self.assertEqual(summary.summarize_entry({**current, "lines": renumbered}, comparison=cmp_d,
            carryover=carry)["dispensing"], d)
        prio = summary.summarize_entry({"issued_on": "2026-12-28", "prescription_kind": "regular",
            "lines": [_line(1, 1, "合成薬1")]}, comparison={"previous": {"prescription_id": 500, "version": 2},
                "state": "ok", "marks": {"lines": [{"position": 1, "state": "added", "fields": []}],
                    "groups": [{"state": "uncertain", "kind": "one_pack", "positions": [1]}], "mixes": [],
                        "missing": []}})
        self.assertEqual((prio["dispensing"]["uncomparable_count"], prio["dispensing"]["new_only_count"]), (1, 0))

    def test_previous_only_dedup_no_partner_and_carryover_only(self):
        cur = {"issued_on": "2026-12-28", "prescription_kind": "regular",
            "lines": [_line(1, 1, "合成薬A"), _line(2, 2, "合成薬B")]}
        empty_marks = {"lines": [], "groups": [], "mixes": [], "missing": []}
        for st, exp in (("first", "new_patient"), ("unlinked", "no_comparison"), ("no_same_source", "no_comparison"),
            ("unknown_state", "no_comparison"), ("ok", "no_comparison")):
            r = summary.summarize_entry(cur, comparison={"previous": None, "state": st, "marks": empty_marks})
            self.assertEqual((r["status"], r["dispensing"]["show_comparison"], r["dispensing"]["same_count"]),
                (exp, False, None))

        def src(p):
            return {"prescription_id": 500, "version": 2, "position": p}

        for carry, exp in (({"history": {"source": "none"}, "rows": []}, (0, 2)),
            ({"history": {"source": "unknown"}, "rows": []}, (0, 2)),
                           ({"history": {"source": "present"},
                               "rows": [{"position": 1, "source": src(1),
                                   "packing": [{"timing": "morning", "reasons": ["packing_unspecified"], "previous": [],
                                       "current": []}]}]}, (1, 1)),
                           ({"history": {"source": "present"},
                               "rows": [{"position": 1, "source": src(1), "packing": []},
                                   {"position": 2, "source": src(2),
                                       "packing": [{"timing": "morning", "reasons": ["dosage"], "previous": [],
                                           "current": []}]}]}, (0, 2)),
                           ({"history": {"source": "present"},
                               "rows": [{"position": 1, "source": None, "packing": []},
                                   {"position": 2, "source": src(2),
                                       "packing": [{"timing": "morning", "reasons": ["processing_review"],
                                           "previous": [], "current": []}]}]}, (0, 2)),
                           ({"history": {"source": "present"},
                               "rows": [{"position": 1, "source": src(1),
                                   "packing": [{"timing": "morning", "reasons": ["mix_unknown"], "previous": [],
                                       "current": []}]}, {"position": 2, "source": src(2),
                                           "packing": [{"timing": "morning", "reasons": ["packing_conflict"],
                                               "previous": ["one_pack"], "current": ["separate"]}]}]}, (0, 2))):
            r = summary.summarize_entry(cur, carryover=carry)
            self.assertEqual((r["dispensing"]["same_count"], r["dispensing"]["uncomparable_count"]), exp)
        unknown = summary.summarize_entry(cur, comparison={"previous": {"prescription_id": 500, "version": 2},
            "state": "unknown_state", "marks": empty_marks})
        self.assertEqual((unknown["dispensing"]["same_count"], unknown["dispensing"]["uncomparable_count"]), (0, 2))
        comparison = {"previous": {"prescription_id": 300, "version": 2}, "comparison_state": "ok",
                      "marks": {"lines": [{"position": 1, "state": "same", "fields": []},
                          {"position": 2, "state": "added", "fields": []}], "groups": [], "mixes": [],
                                "missing": [{"position": 9, "state": "missing", "text": "合成前回薬X"},
                                    {"position": 10, "state": "uncertain", "text": "合成前回薬Y"}]},
                      "omitted_candidates": [{"prescription_id": 300, "version": 2, "position": 9,
                          "drug_name": "合成前回薬X"}, {"prescription_id": 300, "version": 1, "position": 9,
                              "drug_name": "合成旧版薬X"},
                                             {"prescription_id": 300, "version": 2, "position": 10, "state": "missing"},
                                                 {"prescription_id": 299, "version": 1, "position": 9,
                                                     "drug_name": "合成別処方薬Z"}]}
        res = summary.summarize_entry(cur, comparison=comparison)
        po = res["previous_only"]
        self.assertEqual((po["total_count"], po["omitted_count"], po["uncertain_count"], po["asserted_discontinued"],
            res["dispensing"]["same_count"], res["dispensing"]["new_only_count"]), (4, 3, 1, False, 1, 1))
        self.assertTrue(all("中止" not in item["label"] for item in po["items"]))
        diff_stored = summary.summarize_entry({"issued_on": "2026-12-28", "prescription_kind": "regular",
            "lines": [_line(1, 1, "合成薬A")]}, comparison={"previous": {"prescription_id": 300, "version": 2},
                "comparison_state": "ok",
            "marks": {"lines": [{"position": 1, "state": "added", "fields": []}],
                "missing": [{"position": 9, "stored_position": 4, "state": "missing"}]},
            "omitted_candidates": [{"prescription_id": 300, "version": 2, "position": 9, "stored_position": 5}]})
        self.assertEqual((diff_stored["previous_only"]["omitted_count"], diff_stored["dispensing"]["new_only_count"],
            diff_stored["dispensing"]["uncomparable_count"]), (1, 1, 0))

    def test_administration_rp_classification_year_crossing_and_standalone_continuation(self):
        cur_h = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
        entries = [_cont_entry(1, 1, prev_start="2026-12-16", prev_end="2026-12-29"), _cont_entry(2, 2),
            _cont_entry(3, 3), _cont_entry(4, 4),
                   _cont_entry(5, 4, cur_extra={"role": "temporary"}),
                       _cont_entry(6, 5, cur_extra={"role": "temporary"}),
                           _cont_entry(7, 6, prev_rx_extra={"period_confirmed_by": ""}),
                   _cont_entry(8, 7, cur_extra={"line_kind": "prn", "direction": {"form": "2", "supplements": []}}),
                   _cont_entry(9, 8, cur_extra={"line_kind": "topical", "direction": {"form": "3", "supplements": []}}),
                   _cont_entry(10, 9, cur_extra={"line_kind": "injection",
                       "direction": {"form": "5", "supplements": []}}), _cont_entry(11, 10)]
        current = {**cur_h, "lines": [_line(1, 1, "合成定期1"), _line(2, 2, "合成定期2"), _line(3, 3, "合成定期3"),
            _line(4, 4, "合成混在定期"),
                                      _line(5, 4, "合成混在臨時", role="temporary"), _line(6, 5, "合成臨時単独", role="temporary"),
                                          _line(7, 6, "合成未確定"),
                                      _line(8, 7, "合成頓服", line_kind="prn", form="2"),
                                          _line(9, 8, "合成外用", line_kind="topical", form="3"),
                                      _line(10, 9, "合成注射", line_kind="injection", form="5"), _line(11, 10, "合成途中変更")]}
        carry = {"history": {"source": "present"}, "rows": [{"position": p,
            "source": {"prescription_id": 500, "version": 2, "position": p, "stored_position": p},
                "period": {"eligible": ok, "next_start": dt, "reasons": rs}, "packing": []}
                 for p, ok, dt, rs in ((1, True, "2026-12-30", []), (2, True, "2027-01-01", []),
                     (3, True, "2027-01-01", []), (11, False, None, ["mid_course_change"]))]}
        res = summary.summarize_entry(current, comparison={"previous": {"prescription_id": 500, "version": 2},
            "comparison_state": "ok", "marks": {"lines": [], "groups": [], "mixes": [], "missing": []}},
                continuation=cont.plan_continuation(cur_h, entries), carryover=carry)
        adm = res["administration"]
        self.assertEqual((adm["total_rps"], adm["continuable_count"], adm["individual_count"], adm["temporary_count"],
            adm["undecided_count"], adm["excluded_count"], adm["crosses_year"]), (10, 3, 2, 1, 1, 3, True))
        self.assertEqual(adm["start_date_groups"], [{"started_on": "2026-12-30", "rp_count": 1, "rp_nos": [1],
            "positions": [1], "show_year": True}, {"started_on": "2027-01-01", "rp_count": 2, "rp_nos": [2, 3],
                "positions": [2, 3], "show_year": True}])
        indiv = {r["rp_no"]: r["basis_kinds"] for r in res["references"]["admin_individual"]}
        self.assertTrue("rp_mixed_roles" in indiv[4] and "mid_course_change" in indiv[10])
        solo = summary.summarize_entry({**cur_h, "lines": [_line(1, 1, "合成定期1")]},
            continuation=cont.plan_continuation(cur_h, [_cont_entry(1, 1)]))
        self.assertEqual((solo["dispensing"]["status"], solo["administration"]["status"],
            solo["administration"]["continuable_count"], solo["administration"]["undecided_count"]),
                ("not_fetched", "ready", 1, 0))

        head = {**cur_h, "lines": [_line(1, 1, "合成定期1")]}
        plan = cont.plan_continuation(cur_h, [_cont_entry(1, 1)])
        for kwargs, exp in (({"continuation": plan, "comparison": {"comparison_state": "loading"}}, ("loading", 0, 1)),
            ({"continuation": {}}, ("not_fetched", 0, 1))):
            a = summary.summarize_entry(head, **kwargs)["administration"]
            self.assertEqual((a["status"], a["continuable_count"], a["undecided_count"]), exp)
        mixed = summary.summarize_entry({**cur_h, "lines": [_line(1, 1, "合成定期"),
            _line(2, 1, "合成頓服", line_kind="prn")]})["references"]["admin_individual"]
        self.assertEqual((len(mixed), "rp_mixed_roles" in mixed[0]["basis_kinds"]), (1, True))

    def test_acceptance_12drugs_start_groups_and_mixed_a_to_e(self):
        def real(prev_lines, cur_lines, groups):
            prev = {"patient_id": 1, "lines": prev_lines, "prep_groups": groups[0], "mixes": []}
            now = {"patient_id": 1, "lines": cur_lines, "prep_groups": groups[1], "mixes": []}
            return {"previous": {"prescription_id": 500, "version": 2}, "comparison_state": "ok",
                    **pcopy.course_details(prev, now, generics=None, include_line_pairs=True)}

        def group(timings, pos):
            return [{"group_no": 1, "kind": "one_pack", "label": "", "timings": timings, "note": "",
                "positions": [pos]}]

        lines = [_line(i, (i - 1) // 3 + 1, f"合成薬{i}") for i in range(1, 13)]
        carry = {"history": {"source": "present"}, "rows": [{"position": i,
            "source": {"prescription_id": 500, "version": 2, "position": i},
                 "period": {"eligible": True, "next_start": "2027-01-01" if i <= 9 else "2027-01-08", "reasons": []},
                 "packing": [{"timing": "morning", "reasons": ["packing_unspecified"], "previous": [],
                     "current": []}]} for i in range(1, 13)]}
        head = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
        res = summary.summarize_entry({**head, "lines": lines},
            comparison=real(lines, lines, (group(["morning"], 12), group(["morning", "evening"], 12))), carryover=carry)
        d, changed = res["dispensing"], res["references"]["dispensing_changed"]
        self.assertEqual((d["total_drugs"], d["same_count"], d["changed_count"], d["uncomparable_count"]),
            (12, 11, 1, 0))
        self.assertEqual((changed[0]["position"], changed[0]["rp_no"], changed[0]["timings"]),
            (12, 4, ["morning", "evening"]))
        self.assertEqual([(g["started_on"], g["rp_count"]) for g in res["administration"]["start_date_groups"]],
            [("2027-01-01", 3), ("2027-01-08", 1)])

        a, b, d_line, e = (_line(i, i, n) for i, n in ((1, "合成薬A"), (2, "合成薬B"), (3, "合成薬D"), (4, "合成薬E")))
        now = [{**a, "days": 7}, b, _line(3, 3, "合成臨時C", role="temporary"), {**d_line, "position": 4, "rp_no": 4}]
        cmp_d = real([a, b, d_line, e], now, (group(["morning"], 2), group(["morning", "evening"], 2)))
        residual = [{"kind": "residual_adjustment", "targets": [{"scope": "line", "number": 1}]}]
        res = summary.summarize_entry({**head, "lines": now, "instructions": residual}, comparison=cmp_d)
        d, refs = res["dispensing"], res["references"]
        self.assertEqual((d["total_drugs"], d["same_count"], d["changed_count"], d["new_only_count"],
            d["uncomparable_count"], d["residual_adjustment_count"]), (4, 2, 1, 1, 0, 1))
        self.assertEqual(([r["position"] for r in refs["dispensing_changed"]],
            [r["position"] for r in refs["new_only"]], [r["position"] for r in refs["residual_adjustment"]]),
                ([2], [3], [1]))
        self.assertEqual((res["previous_only"]["omitted_count"], refs["previous_only_omitted"][0]["source"]["position"],
            res["administration"]["temporary_count"]), (1, 4, 1))

    def test_matching_uses_line_order_not_stored_position(self):
        head = {"issued_on": "2026-12-28", "prescription_kind": "regular"}

        def run(prev_lines, cur_lines, stored, **current):
            cmp_d = {"previous": {"prescription_id": 500, "version": 2}, "comparison_state": "ok",
                     **pcopy.course_details({"patient_id": 1, "lines": prev_lines, "prep_groups": [], "mixes": []},
                                            {"patient_id": 1, "lines": cur_lines, "prep_groups": [], "mixes": []},
                                            generics=None, include_line_pairs=True)}
            lines = [{**line, "position": p} for line, p in zip(cur_lines, stored)]
            res = summary.summarize_entry({**head, "lines": lines, **current}, comparison=cmp_d)
            d, refs = res["dispensing"], res["references"]
            return (d["same_count"], d["changed_count"], d["new_only_count"]), refs

        lines = [_line(i, i, f"合成薬{i}") for i in range(1, 4)]
        changed = [*lines[:2], {**lines[2], "pack_exclusion": "light"}]
        counts, refs = run(lines, changed, (1, 2, 4), instructions=[
            {"kind": "packing", "targets": [{"scope": "line", "number": 3}], "_needsReconfirm": True}])
        self.assertEqual((counts, refs["dispensing_changed"][0]["position"], refs["reconfirm"][0]["positions"]),
                         ((2, 1, 0), 4, [4]))
        counts, refs = run(lines[:2], lines, (1, 2, 5))
        self.assertEqual((counts, refs["new_only"][0]["position"]), ((2, 0, 1), 5))

    def test_plan_is_matched_by_stored_position_when_positions_have_gaps(self):
        head = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
        for stored in ((1, 3, 4), (2, 3)):
            lines = [{**_line(p, None, f"合成薬{p}")} for p in stored]
            entries = [_cont_entry(p, None, prev_rx_extra={"period_confirmed_by": ""} if p == stored[-1] else None)
                       for p in stored]
            res = summary.summarize_entry({**head, "lines": lines}, continuation=cont.plan_continuation(head, entries))
            refs = res["references"]
            self.assertEqual([r["positions"] for r in refs["admin_continuable"]], [[p] for p in stored[:-1]])
            self.assertEqual([r["positions"] for r in refs["admin_undecided"]], [[stored[-1]]])
        plan = cont.plan_continuation(head, [_cont_entry(1, None), _cont_entry(2, None)])
        adm = summary.summarize_entry({**head, "lines": [_line(1, None, "合成薬1")]}, continuation=plan)
        self.assertEqual((adm["administration"]["continuable_count"], adm["administration"]["undecided_count"]), (0, 1))

    def test_plan_matches_stored_positions_within_an_rp_and_requires_blank_rows(self):
        head = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
        plan = cont.plan_continuation(head, [_cont_entry(2, 1), _cont_entry(5, 1)])
        res = summary.summarize_entry({**head, "lines": [_line(2, 1, "合成薬2"), _line(5, 1, "合成薬5")]},
                                      continuation=plan)
        self.assertEqual([r["positions"] for r in res["references"]["admin_continuable"]], [[2, 5]])

        def run(blank_rp, *, listed):
            entry = _cont_entry(1, blank_rp)
            del entry["previous_prescription"], entry["previous_line"]
            entries = [*([entry] if listed else []), _cont_entry(2, 1)]
            lines = [_line(1, blank_rp, ""), _line(2, 1, "合成薬1")]
            adm = summary.summarize_entry({**head, "lines": lines},
                                          continuation=cont.plan_continuation(head, entries))["administration"]
            return adm["continuable_count"], adm["individual_count"], adm["undecided_count"]

        # 空行も計画に必要。薬と同じ剤番号の空行は、作る側が剤ごと参考扱いにする。
        self.assertEqual((run(9, listed=True), run(9, listed=False), run(1, listed=True)),
                         ((1, 0, 0), (0, 0, 1), (0, 1, 0)))

    def test_blank_row_keeps_its_number_and_stray_numbers_are_uncomparable(self):
        head = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
        previous = [_line(1, 1, "合成薬1"), _line(2, 2, "合成薬2")]
        current = [_line(1, 3, ""), _line(2, 1, "合成薬1"), _line(3, 2, "合成薬2", pack_exclusion="light")]
        cmp_d = _compared(previous, current)
        res = summary.summarize_entry({**head, "lines": current}, comparison=cmp_d)
        d = res["dispensing"]
        self.assertEqual((d["total_drugs"], d["same_count"], d["changed_count"], d["new_only_count"],
                          d["uncomparable_count"], res["administration"]["total_rps"]), (2, 1, 1, 0, 0, 2))
        self.assertEqual(res["references"]["dispensing_changed"][0]["position"], 3)

        plan = cont.plan_continuation(head, [_cont_entry(1, 1), _cont_entry(2, 2)])
        short = {**head, "lines": previous}
        carry = {"history": {"source": "present"}, "rows": [{"position": 3}]}
        for kwargs in ({"comparison": cmp_d, "continuation": plan},
                       {"comparison": _compared(previous, previous), "carryover": carry, "continuation": plan}):
            res = summary.summarize_entry(short, **kwargs)
            d, adm = res["dispensing"], res["administration"]
            self.assertEqual((d["same_count"], d["changed_count"], d["uncomparable_count"]), (0, 0, 2))
            self.assertEqual((adm["continuable_count"], adm["undecided_count"]), (0, 2))

    def test_two_marks_on_one_line_are_uncomparable(self):
        head = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
        previous = [_line(1, 1, "合成薬1")]
        current = [_line(1, 1, "合成薬1", pack_exclusion="light")]
        cmp_d = _compared(previous, current)
        changed = cmp_d["marks"]["lines"][0]
        for marks in ([{**changed, "state": "same", "fields": []}, changed],
                      [changed, {**changed, "state": "same", "fields": []}]):
            d = summary.summarize_entry({**head, "lines": current},
                                        comparison={**cmp_d, "marks": {**cmp_d["marks"], "lines": marks}})["dispensing"]
            self.assertEqual((d["same_count"], d["uncomparable_count"]), (0, 1))

    def test_plan_not_covering_every_line_of_rp_is_undecided(self):
        head = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
        cur = {**head, "lines": [_line(1, 1, "合成定期1"), _line(2, 1, "合成未評価")]}
        hand = {"rp_groups": [{"rp_no": 1, "positions": [9], "decision": "auto_initial",
                               "auto_started_on": "2027-01-01"}]}
        for plan in (cont.plan_continuation(head, [_cont_entry(1, 1)]), hand):
            adm = summary.summarize_entry(cur, continuation=plan)["administration"]
            self.assertEqual((adm["continuable_count"], adm["undecided_count"], adm["start_date_groups"]), (0, 1, []))
        with self.assertRaises(InvalidFields):
            summary.summarize_entry(cur, continuation={"rp_groups": [{"rp_no": 1}]})

    def test_carryover_alone_compares_current_packing_even_when_empty(self):
        cur = {"issued_on": "2026-12-28", "prescription_kind": "regular", "lines": [_line(1, 1, "合成薬A")]}
        source = {"prescription_id": 500, "version": 2, "position": 1, "stored_position": 1}
        for reasons, previous, current, exp in ((["current_packing"], ["one_pack"], [], (0, 1, 0)),
                                                (["current_packing"], ["one_pack"], ["separate"], (0, 1, 0)),
                                                (["current_packing"], ["one_pack"], ["one_pack"], (1, 0, 0)),
                                                (["packing_unspecified"], [], [], (1, 0, 0))):
            carry = {"history": {"source": "present"}, "rows": [{"position": 1, "source": source, "packing": [
                {"timing": "morning", "reasons": reasons, "previous": previous, "current": current}]}]}
            d = summary.summarize_entry(cur, carryover=carry)["dispensing"]
            self.assertEqual((d["same_count"], d["changed_count"], d["uncomparable_count"]), exp)

    def test_unknown_mark_missing_marks_and_failed_status_are_not_same(self):
        cur = {"issued_on": "2026-12-28", "prescription_kind": "regular", "lines": [_line(1, 1, "合成薬A")]}
        base = {"previous": {"prescription_id": 500, "version": 2}, "comparison_state": "ok"}
        for marks in ({}, {"lines": [{"position": 1, "state": "future_state", "fields": []}]}):
            d = summary.summarize_entry(cur, comparison={**base, "marks": marks})["dispensing"]
            self.assertEqual((d["same_count"], d["uncomparable_count"]), (0, 1))
        res = summary.summarize_entry(cur, comparison={**base, "state": "failed", "marks": {"lines": []}})
        self.assertEqual(res["status"], "failed")

    def test_states_disabled_invalid_types_and_scale(self):
        cur = {"issued_on": "2026-05-10", "prescription_kind": "regular", "lines": [_line(1, 1, "合成薬1")]}
        for st, exp in (("not_fetched", "not_fetched"), ("loading", "loading"), ("failed", "failed")):
            r = summary.summarize_entry(cur, comparison={"comparison_state": st})
            self.assertEqual((r["status"], r["dispensing"]["changed_count"], r["dispensing"]["same_count"],
                r["administration"]["undecided_count"]), (exp, None, None, 1))
        r_hf = summary.summarize_entry(cur, comparison={"previous": {"prescription_id": 500, "version": 2},
            "comparison_state": "ok"}, carryover={"history": {"changes": "failed"}, "rows": []})
        self.assertEqual((r_hf["status"], r_hf["dispensing"]["changed_count"], r_hf["administration"]["status"]),
            ("failed", None, "failed"))
        for cur_c, cmp_c, exp in (({**cur, "is_new_patient": True}, {"comparison_state": "ok"}, "new_patient"),
            ({"issued_on": "2026-05-10", "prescription_kind": "temporary", "lines": [_line(1, 1, "合成臨時")]}, None,
                "temporary_only")):
            r = summary.summarize_entry(cur_c, comparison=cmp_c)
            self.assertEqual((r["status"], r["dispensing"]["show_comparison"], r["dispensing"]["same_count"]),
                (exp, False, None))
        r_same = summary.summarize_entry(cur, comparison={"previous": {"prescription_id": 500, "version": 2},
            "comparison_state": "ok", "marks": {"lines": [], "groups": [], "mixes": [], "missing": []}},
                continuation=cont.plan_continuation(cur, [_cont_entry(1, 1, prev_start="2026-05-01",
                    prev_end="2026-05-14")]))
        self.assertEqual((r_same["administration"]["crosses_year"],
            r_same["references"]["admin_continuable"][0]["source"]["prescription_id"]), (False, 500))
        snap = copy.deepcopy(cur)
        dis = summary.summarize_entry(cur, disabled=True)
        self.assertEqual((dis["disabled"], dis["status"], dis["dispensing"], dis["references"]["new_only"], cur),
            (True, "disabled", None, [], snap))
        for c_in, kw in (({**cur, "lines": [_line(1, 1, "薬", role=[])]}, {}),
            ({**cur, "lines": [_line(1, 1, "薬", line_kind=[])]}, {}), ({**cur, "instructions": [{"kind": []}]}, {}),
                ({**cur, "instructions": 5}, {}),
                         ({**cur, "instructions": [{"kind": "packing", "positions": [[1]]}]}, {}),
                             (cur, {"comparison": {"previous": {"prescription_id": 1}, "state": "ok",
                                 "marks": {"lines": [{"position": [1]}]}}}),
                         (cur, {"comparison": {"previous": {"prescription_id": 1}, "state": "ok",
                             "marks": {"lines": 5}}}), (cur,
                                 {"comparison": {"previous": {"prescription_id": 1}, "state": "ok",
                                     "omitted_candidates": 3}}),
                         ({**cur, "instructions": [{"kind": "packing", "targets": [{"scope": "rx"}]}]}, {}),
                             (cur, {"continuation": {"rp_groups": [{"rp_no": 1, "decision": "auto_initial",
                                 "auto_started_on": []}]}}),
                         (cur, {"carryover": {"rows": [{"position": 1,
                             "period": {"eligible": True, "next_start": []}}]}}), (cur, {"disabled": "yes"}),
                                 (cur, {"comparison": "bad"}), (cur, {"missing_inputs": "bad"})):
            with self.assertRaises(InvalidFields):
                summary.summarize_entry(c_in, **kw)
        big_cur = {"issued_on": "2026-06-01", "prescription_kind": "regular",
            "lines": [_line(i, (i + 1) // 2, f"合成薬{i}") for i in range(1, 61)],
                "instructions": [{"kind": "packing", "positions": [(i % 60) + 1], "timings": ["morning"],
                    "_needsReconfirm": i % 30 == 0} for i in range(240)]}
        big_cmp = {"previous": {"prescription_id": 900, "version": 1}, "comparison_state": "ok",
            "line_pairs": [[i, i] for i in range(1, 61)], "marks": {"lines": [{"position": i, "state": "same",
                "fields": []} for i in range(1, 61)], "groups": [], "mixes": [], "missing": []},
                    "instruction_comparison": {"items": [{"kind": "processing",
                        "status": "different" if i < 20 else "same", "current_positions": [(i % 60) + 1],
                            "timings": ["morning"]} for i in range(240)]}}
        t0 = time.perf_counter()
        big = summary.summarize_entry(big_cur, comparison=big_cmp)
        self.assertLess(time.perf_counter() - t0, 0.5)
        self.assertEqual((big["dispensing"]["total_drugs"], big["dispensing"]["changed_count"],
            big["dispensing"]["same_count"], big["administration"]["total_rps"], big["attention"]["reconfirm_count"]),
                (60, 20, 40, 30, 8))


if __name__ == "__main__":
    unittest.main()
