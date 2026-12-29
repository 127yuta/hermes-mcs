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
import pharmacy_entry_summary as summary  # noqa: E402
import pharmacy_regular_continuation as cont  # noqa: E402


def _line(pos, rp_no, name, **extra):
    return {"position": pos, "rp_no": rp_no, "row_key": f"k{pos}", "drug_name": name, "line_kind": "regular", "direction": {"form": "1", "supplements": []}, "days": 14, **extra}


def _cont_entry(pos, rp_no, *, prev_start="2026-12-18", prev_end="2026-12-31", prev_rx_extra=None, cur_extra=None):
    return {"current_line": {"position": pos, "rp_no": rp_no, "line_kind": "regular", "direction": {"form": "1", "supplements": []}, "days": 14, **(cur_extra or {})},
            "previous_prescription": {"prescription_id": 500, "version": 2, "prescription_kind": "regular", "period_confirmed_by": 10, "period_confirmed_at": 1735600000.0, **(prev_rx_extra or {})},
            "previous_line": {"position": pos, "stored_position": pos, "line_kind": "regular", "direction": {"form": "1", "supplements": []}, "started_on": prev_start, "ended_on": prev_end, "days": 14}}


class PharmacyEntrySummaryTest(unittest.TestCase):
    def test_dispensing_exclusive_dedup_days_only_and_residual_separation(self):
        current = {"issued_on": "2026-12-28", "prescription_kind": "regular",
                   "lines": [_line(1, 1, "合成薬A"), _line(2, 1, "合成薬B", residual_adjustment=True), _line(3, 2, "合成薬C"), _line(4, 3, "合成薬D"), _line(5, 4, "合成薬E", deleted=True)],
                   "instructions": [{"kind": "packing", "positions": [1], "timings": ["morning"], "_needsReconfirm": True}, {"kind": "residual_adjustment", "positions": [2], "timings": ["evening"]}]}
        comparison = {"previous": {"prescription_id": 500, "version": 2}, "comparison_state": "ok", "line_pairs": [[1, 1], [2, 2], [3, 3], [4, 4]],
                      "marks": {"lines": [{"position": 1, "previous_position": 1, "state": "same", "fields": []}, {"position": 2, "previous_position": 2, "state": "changed", "fields": [{"key": "days"}]},
                                          {"position": 3, "previous_position": 3, "state": "same", "fields": []}, {"position": 4, "previous_position": 4, "state": "uncertain", "fields": []}],
                                "groups": [{"state": "changed", "kind": "separate_pack", "positions": [1], "timings": ["morning"]}], "mixes": [], "missing": []},
                      "instruction_comparison": {"items": [{"kind": "processing", "status": "different", "current_positions": [1], "timings": ["morning", "evening"]},
                                                           {"kind": "residual_adjustment", "status": "different", "current_positions": [2], "timings": ["evening"]}]}}
        before = copy.deepcopy((current, comparison))
        res = summary.summarize_entry(current, comparison=comparison, missing_inputs=[{"position": 3, "field": "amount", "reason": "missing_required"}])
        self.assertEqual((current, comparison), before)
        d = res["dispensing"]
        self.assertEqual((d["total_drugs"], d["same_count"], d["changed_count"], d["uncomparable_count"], d["residual_adjustment_count"], d["days_only_diff_count"]), (4, 2, 1, 1, 1, 1))
        self.assertEqual(res["attention"], {"missing_input_count": 1, "reconfirm_count": 1})
        chg = res["references"]["dispensing_changed"][0]
        self.assertEqual((chg["position"], chg["rp_no"], chg["drug_name"], chg["timings"], chg["basis_kinds"], chg["source"]),
                         (1, 1, "合成薬A", ["morning", "evening"], ["processing", "separate_pack"], {"prescription_id": 500, "version": 2, "position": 1, "stored_position": None}))
        self.assertEqual((res["references"]["residual_adjustment"][0]["position"], res["references"]["reconfirm"][0]["basis_kinds"]), (2, ["needs_reconfirm", "packing"]))
        self.assertEqual(summary.summarize_entry({**current, "lines": list(reversed(current["lines"]))}, comparison=comparison)["dispensing"], d)

    def test_previous_only_dedup_by_rx_version_line_and_non_discontinued(self):
        current = {"issued_on": "2026-12-28", "prescription_kind": "regular", "lines": [_line(1, 1, "合成薬A")]}
        comparison = {"previous": {"prescription_id": 300, "version": 2}, "comparison_state": "ok",
                      "marks": {"lines": [{"position": 1, "state": "same", "fields": []}], "groups": [], "mixes": [],
                                "missing": [{"position": 9, "state": "missing", "text": "合成前回薬X"}, {"position": 10, "state": "uncertain", "text": "合成前回薬Y"}]},
                      "omitted_candidates": [{"prescription_id": 300, "version": 2, "position": 9, "drug_name": "合成前回薬X"},
                                             {"prescription_id": 300, "version": 1, "position": 9, "drug_name": "合成旧版薬X"},
                                             {"prescription_id": 300, "version": 2, "position": 10, "state": "missing"},
                                             {"prescription_id": 299, "version": 1, "position": 9, "drug_name": "合成別処方薬Z"}]}
        res = summary.summarize_entry(current, comparison=comparison)
        po = res["previous_only"]
        self.assertEqual((po["total_count"], po["omitted_count"], po["uncertain_count"], po["asserted_discontinued"]), (4, 3, 1, False))
        self.assertTrue(all("中止" not in item["label"] for item in po["items"]))
        self.assertEqual((res["dispensing"]["total_drugs"], res["attention"]["missing_input_count"], len(res["references"]["previous_only_omitted"]), len(res["references"]["previous_only_uncertain"])), (1, 0, 3, 1))
        diff_stored = summary.summarize_entry(current, comparison={"previous": {"prescription_id": 300, "version": 2}, "comparison_state": "ok",
            "marks": {"lines": [{"position": 1, "state": "added", "fields": []}], "missing": [{"position": 9, "stored_position": 4, "state": "missing"}]},
            "omitted_candidates": [{"prescription_id": 300, "version": 2, "position": 9, "stored_position": 5}]})
        self.assertEqual((diff_stored["previous_only"]["omitted_count"], diff_stored["dispensing"]["uncomparable_count"]), (2, 1))

    def test_administration_rp_classification_year_crossing_mixed_rp_and_carryover(self):
        cur_h = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
        entries = [_cont_entry(1, 1, prev_start="2026-12-16", prev_end="2026-12-29"), _cont_entry(2, 2), _cont_entry(3, 3), _cont_entry(4, 4),
                   _cont_entry(5, 4, cur_extra={"role": "temporary"}), _cont_entry(6, 5, cur_extra={"role": "temporary"}), _cont_entry(7, 6, prev_rx_extra={"period_confirmed_by": ""}),
                   _cont_entry(8, 7, cur_extra={"line_kind": "prn", "direction": {"form": "2", "supplements": []}}),
                   _cont_entry(9, 8, cur_extra={"line_kind": "topical", "direction": {"form": "3", "supplements": []}}),
                   _cont_entry(10, 9, cur_extra={"line_kind": "injection", "direction": {"form": "5", "supplements": []}}), _cont_entry(11, 10)]
        current = {**cur_h, "lines": [_line(1, 1, "合成定期1"), _line(2, 2, "合成定期2"), _line(3, 3, "合成定期3"), _line(4, 4, "合成混在定期"),
                                      _line(5, 4, "合成混在臨時", role="temporary"), _line(6, 5, "合成臨時単独", role="temporary"), _line(7, 6, "合成未確定"),
                                      _line(8, 7, "合成頓服", line_kind="prn", form="2"), _line(9, 8, "合成外用", line_kind="topical", form="3"),
                                      _line(10, 9, "合成注射", line_kind="injection", form="5"), _line(11, 10, "合成途中変更")]}
        carry = {"history": {"source": "present"}, "rows": [{"position": p, "source": {"prescription_id": 500, "version": 2, "position": p, "stored_position": p}, "period": {"eligible": ok, "next_start": dt, "reasons": rs}, "packing": []}
                 for p, ok, dt, rs in ((1, True, "2026-12-30", []), (2, True, "2027-01-01", []), (3, True, "2027-01-01", []), (11, False, None, ["mid_course_change"]))]}
        cmp_ok = {"previous": {"prescription_id": 500, "version": 2}, "comparison_state": "ok", "marks": {"lines": [], "groups": [], "mixes": [], "missing": []}}
        res = summary.summarize_entry(current, comparison=cmp_ok, continuation=cont.plan_continuation(cur_h, entries), carryover=carry)
        adm = res["administration"]
        self.assertEqual((adm["total_rps"], adm["continuable_count"], adm["individual_count"], adm["temporary_count"], adm["undecided_count"], adm["excluded_count"], adm["crosses_year"]), (10, 3, 2, 1, 1, 3, True))
        self.assertEqual(adm["start_date_groups"], [{"started_on": "2026-12-30", "rp_count": 1, "rp_nos": [1], "positions": [1], "show_year": True},
                                                    {"started_on": "2027-01-01", "rp_count": 2, "rp_nos": [2, 3], "positions": [2, 3], "show_year": True}])
        indiv = {r["rp_no"]: r["basis_kinds"] for r in res["references"]["admin_individual"]}
        self.assertTrue("rp_mixed_roles" in indiv[4] and "mid_course_change" in indiv[10])
        carry_only = summary.summarize_entry({**cur_h, "lines": [_line(1, 1, "合成定期1")]}, carryover={"history": {"source": "present"},
            "rows": [{"position": 1, "source": {"prescription_id": 500, "version": 2, "position": 1, "stored_position": 1}, "period": {"eligible": True, "next_start": "2027-01-01", "reasons": []}, "packing": []}]})
        self.assertEqual((carry_only["administration"]["continuable_count"], carry_only["administration"]["crosses_year"]), (1, True))

    def test_states_new_patient_temporary_disabled_validation_and_scale(self):
        cur = {"issued_on": "2026-05-10", "prescription_kind": "regular", "lines": [_line(1, 1, "合成薬1")]}
        for st, exp in (("pending_read", "not_fetched"), ("loading", "loading"), ("failed", "failed")):
            r = summary.summarize_entry(cur, comparison={"comparison_state": st})
            self.assertEqual((r["status"], r["dispensing"]["changed_count"], r["dispensing"]["same_count"], r["administration"]["undecided_count"]), (exp, None, None, 1))
        r_hf = summary.summarize_entry(cur, comparison={"previous": {"prescription_id": 500, "version": 2}, "comparison_state": "ok"}, carryover={"history": {"changes": "failed"}, "rows": []})
        self.assertEqual((r_hf["status"], r_hf["dispensing"]["changed_count"], r_hf["administration"]["status"]), ("failed", None, "failed"))
        for cur_c, cmp_c, exp in (({**cur, "is_new_patient": True}, {"comparison_state": "ok"}, "new_patient"),
                                  ({"issued_on": "2026-05-10", "prescription_kind": "temporary", "lines": [_line(1, 1, "合成臨時")]}, None, "temporary_only")):
            r = summary.summarize_entry(cur_c, comparison=cmp_c)
            self.assertEqual((r["status"], r["dispensing"]["show_comparison"], r["dispensing"]["same_count"]), (exp, False, None))
        same_y = cont.plan_continuation(cur, [_cont_entry(1, 1, prev_start="2026-05-01", prev_end="2026-05-14")])
        r_same = summary.summarize_entry(cur, comparison={"previous": {"prescription_id": 500, "version": 2}, "comparison_state": "ok", "marks": {"lines": [], "groups": [], "mixes": [], "missing": []}}, continuation=same_y)
        self.assertEqual((r_same["administration"]["crosses_year"], r_same["references"]["admin_continuable"][0]["source"]["prescription_id"]), (False, 500))
        snap = copy.deepcopy(cur)
        dis = summary.summarize_entry(cur, disabled=True)
        self.assertEqual((dis["disabled"], dis["status"], dis["dispensing"], cur), (True, "disabled", None, snap))
        for kw in ({"disabled": "yes"}, {"comparison": "bad"}, {"missing_inputs": "bad"}):
            with self.assertRaises(InvalidFields):
                summary.summarize_entry(cur, **kw)
        big_cur = {"issued_on": "2026-06-01", "prescription_kind": "regular", "lines": [_line(i, (i + 1) // 2, f"合成薬{i}") for i in range(1, 61)],
                   "instructions": [{"kind": "packing", "positions": [(i % 60) + 1], "timings": ["morning"], "_needsReconfirm": i % 30 == 0} for i in range(240)]}
        big_cmp = {"previous": {"prescription_id": 900, "version": 1}, "comparison_state": "ok", "line_pairs": [[i, i] for i in range(1, 61)],
                   "marks": {"lines": [{"position": i, "state": "same", "fields": []} for i in range(1, 61)], "groups": [], "mixes": [], "missing": []},
                   "instruction_comparison": {"items": [{"kind": "processing", "status": "different" if i < 20 else "same", "current_positions": [(i % 60) + 1], "timings": ["morning"]} for i in range(240)]}}
        t0 = time.perf_counter()
        big = summary.summarize_entry(big_cur, comparison=big_cmp)
        self.assertLess(time.perf_counter() - t0, 0.5)
        self.assertEqual((big["dispensing"]["total_drugs"], big["dispensing"]["changed_count"], big["dispensing"]["same_count"], big["administration"]["total_rps"], big["attention"]["reconfirm_count"]), (60, 20, 40, 30, 8))


if __name__ == "__main__":
    unittest.main()
