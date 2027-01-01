"""処方せんQR・電子お薬手帳QR・手入力の前回調剤構成照合と未解決81/181/281保護の純粋試験（#1873）— 完全合成データ。"""
from __future__ import annotations

from copy import deepcopy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from homecare_records import InvalidFields
import pharmacy_read_carryover_plan as plan
import pharmacy_read_session as session

def _line(pos, rp_no, code, name, *, timings=("morning",), amount="1", unit="錠", usage="1日1回朝食後", days=28, line_kind="regular", form="1", direction_code=None, **extra):
    return {"position": pos, "rp_no": rp_no, "line_kind": line_kind, "code_system": "mhlw_medicine", "drug_code": code, "drug_name": name, "usage": usage,
            "timings": list(timings), "days": days, "direction": {"form": form, "code": direction_code or f"U{rp_no}", "supplements": []}, "dosage": {"amount": amount, "unit": unit, "potency": "1"}, "pack_exclusion": "", **extra}

def _six_drug_base():
    return {"patient_id": 10, "source_key": 20, "department": "内科", "prescription_id": 100, "version": 2, "voided_at": None, "issued_on": "2026-12-01", "prescription_kind": "regular", "mixes": [], "instructions": [],
            "lines": [_line(1, 1, "111111111", "合成薬A錠5mg「甲」", timings=("morning", "evening"), usage="1日2回朝夕食後"),
                      _line(2, 1, "222222222", "合成薬B錠10mg", timings=("morning", "evening"), usage="1日2回朝夕食後"),
                      _line(3, 2, "333333333", "合成薬C錠5mg", timings=("morning",), usage="1日1回朝食後"),
                      _line(4, 3, "444444444", "合成薬D錠2mg", timings=("evening",), usage="1日1回夕食後"),
                      _line(5, 3, "555555555", "合成薬E錠10mg", timings=("evening",), usage="1日1回夕食後", pack_exclusion="moisture"),
                      _line(6, 4, "666666666", "合成薬F錠25mg", timings=("morning",), usage="1日1回朝食後")],
            "prep_groups": [{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning", "evening"]}, {"group_no": 2, "kind": "separate", "positions": [3], "timings": ["morning"]},
                            {"group_no": 3, "kind": "one_pack", "positions": [4], "timings": ["evening"]}, {"group_no": 4, "kind": "crush", "positions": [6], "timings": ["morning"]}]}

def _cur(lines, *, issued_on="2026-12-29", prescription_kind="regular", **extra):
    return {"patient_id": 10, "source_key": 20, "department": "内科", "issued_on": issued_on, "prescription_kind": prescription_kind, "lines": lines, "mixes": [], **extra}

def _prev(lines, prep_groups=(), **extra):
    return {**_six_drug_base(), "lines": lines, "prep_groups": list(prep_groups), **extra}

def _dose_row(patch):
    row = _line(1, 1, "111111111", "合成薬A錠5mg「甲」", timings=("morning", "evening"), usage="1日2回朝夕食後", amount="3")
    return {**row, "dosage": {**row["dosage"], **patch}}

class TestPharmacyReadCarryoverPlan(unittest.TestCase):
    def test_six_drugs_four_routes_zero_mutation_and_header_guards(self):
        prev = _six_drug_base()
        for route in ("previous_do", "manual", "paper_qr", "techo_qr"):
            rows = [deepcopy(r) for r in prev["lines"]]
            rows[4]["pack_exclusion"] = ""
            cur = _cur(rows, issued_on="" if route == "techo_qr" else "2026-12-29", dispensed_on="2026-12-29" if route == "techo_qr" else None, prescription_kind="" if route == "techo_qr" else "regular")
            before = (deepcopy(cur), deepcopy(prev))
            res = plan.plan_read_carryover(cur, prev, entry_route=route)
            self.assertEqual(((cur, prev), len(res["proposals"]["prep_groups"]), [(p["position"], p["pack_exclusion"]) for p in res["proposals"]["pack_exclusions"]], [(p["position"], p["kind"], p["approved"], p["requires_existing_approval"]) for p in res["proposals"]["processing_candidates"]]), (before, 4, [(5, "moisture")], [(6, "crush", False, True)]))
            if route == "techo_qr":
                self.assertTrue(res["header"]["issued_on"] is None and res["header"]["dispensed_on_not_used_as_issued_on"] and res["header"]["prescription_kind"] == "" and all(not c["eligible"] and c["reason"] == "prescription_kind_unspecified" for c in res["continuation"]))
        cur_qr = _cur([_line(1, 1, "111111111", "合成薬A錠5mg「甲」", timings=("morning",), days=None), _line(2, 1, "222222222", "合成薬B錠10mg", timings=("morning",)),
                       _line(3, 2, "333333333", "合成薬C錠5mg", timings=("morning",)), _line(4, 3, "555555555", "合成薬E錠10mg", timings=("evening",), usage="1日1回夕食後")])
        res_qr = plan.plan_read_carryover(cur_qr, prev, entry_route="paper_qr", protected={3: {"packing": {"morning": "cleared"}}, 4: {"packing": {"evening": "original"}}})
        self.assertTrue(cur_qr["lines"][0]["days"] is None and any(h["position"] == 1 and h["reason"] == "unread_or_unknown" for h in res_qr["holds"]) and {(c["position"], c["category"], c["resolution"]) for c in res_qr["conflicts"]} >= {(3, "packing", "keep_current"), (4, "pack_exclusion", "keep_current")})

    def test_group_non_shrink_non_expand_independence_and_exclusions(self):
        prev = _six_drug_base()
        shrink = [deepcopy(prev["lines"][0]), {**deepcopy(prev["lines"][2]), "position": 2}, {**deepcopy(prev["lines"][3]), "position": 3}]
        r_shrink = plan.plan_read_carryover(_cur(shrink), prev, entry_route="paper_qr")
        self.assertTrue(any(c["reason"] == "group_member_missing" and c["missing_previous_positions"] == [2] for c in r_shrink["comparisons"]) and [(g["kind"], g["positions"], g["timings"]) for g in r_shrink["proposals"]["prep_groups"]] == [("separate", [2], ["morning"]), ("one_pack", [3], ["evening"])])
        r_expand = plan.plan_read_carryover(_cur([deepcopy(prev["lines"][0]), deepcopy(prev["lines"][1]), _line(3, 1, "777777777", "合成薬G錠5mg", timings=("morning",), usage="1日1回朝食後")]), prev, entry_route="manual")
        self.assertTrue(any(c["reason"] == "group_member_added" and c["timing"] == "morning" and c["added_positions"] == [3] for c in r_expand["comparisons"]) and [(g["kind"], g["positions"], g["timings"]) for g in r_expand["proposals"]["prep_groups"]] == [("one_pack", [1, 2], ["evening"])])
        prev_ext = {**deepcopy(prev), "lines": deepcopy(prev["lines"]) + [_line(7, 5, "333333333", "合成薬C錠5mg", timings=(), usage="発熱時", line_kind="prn", form="2", days=None, times=5)], "instructions": deepcopy(prev["instructions"]) + [{"kind": "packing", "starts_on": "2026-12-01", "ends_on": "2026-12-14", "targets": [{"scope": "line", "number": 4}]}]}
        r_ext = plan.plan_read_carryover(_cur([_line(1, 1, "111111112", "合成薬A錠2.5mg「乙」", timings=("morning", "evening"), usage="1日2回朝夕食後"),
            _line(2, 1, "222222222", "合成薬B錠10mg", timings=("morning", "evening"), usage="1日2回朝夕食後", amount="2"),
            _line(3, 2, "333333333", "合成薬C錠5mg", timings=("morning",)),
            _line(4, 3, "333333333", "合成薬C錠5mg", timings=(), usage="発熱時", line_kind="prn", form="2", days=None, times=5),
            _line(5, 4, "888888888", "合成注射液10mg", timings=(), usage="持続皮下", line_kind="injection", form="5", route="continuous_sc", narcotic_pca=True, days=None),
            _line(6, 5, "999999999", "合成散薬M", timings=("morning",), mix_no=1, mixing=True),
            _line(7, 6, "444444444", "合成薬D錠2mg", timings=("evening",), usage="1日1回夕食後", role="temporary")], mixes=[{"mix_no": 1, "rp_no": 5}]), prev_ext, entry_route="paper_qr")
        cont = {c["position"]: (c["eligible"], c["reason"]) for c in r_ext["continuation"]}
        self.assertEqual(({(c["position"], c["reason"]) for c in r_ext["comparisons"] if c["scope"] == "line"}, {"onetime_or_period_limited_excluded", "injection_or_pca_excluded", "mixing_ratio_excluded"} <= {h["reason"] for h in r_ext["holds"]}, [(g["kind"], g["positions"]) for g in r_ext["proposals"]["prep_groups"]], (cont[3][0], cont[4][1], cont[7][1])), ({(1, "same_name_different_strength"), (2, "dosage_changed")}, True, [("separate", [3])], (True, "same_ingredient_prn_excluded", "temporary_in_regular_excluded")))
        for ot_extra in ({"onetime": {"targets": [{"group_no": "bad"}]}}, {"content_changed": True}, {"unreadable_targets": ["instructions.0"]}):
            self.assertEqual(plan.plan_read_carryover(_cur([deepcopy(r) for r in prev["lines"]]), {**prev, **ot_extra}, entry_route="previous_do")["proposals"], {"prep_groups": [], "pack_exclusions": [], "processing_candidates": []})

    def test_exact_usage_dosage_source_and_line_onetime_guards(self):
        prev = _six_drug_base()
        dummy = _line(1, 1, "111111111", "合成薬A錠5mg「甲」", pack_exclusion="moisture", direction_code=plan.DUMMY_CODE)
        evening = {**deepcopy(dummy), "usage": "1日1回夕食後", "timings": ["evening"]}
        r_dummy = plan.plan_read_carryover(_cur([evening]), _prev([dummy], [{"group_no": 1, "kind": "crush", "positions": [1], "timings": ["morning"]}]), entry_route="paper_qr")
        self.assertEqual(([c["reason"] for c in r_dummy["comparisons"]], r_dummy["proposals"], r_dummy["continuation"][0]["eligible"]), (["usage_changed"], {"prep_groups": [], "pack_exclusions": [], "processing_candidates": []}, False))
        dose_cases = (({"portions": ["2", "1"]}, {"portions": ["1", "2"]}), ({"single": "1"}, {"single": "1.5"}), ({"standard_unit": "g", "conversion": "1000"}, {"standard_unit": "g", "conversion": "999"}))
        for before, after in dose_cases:
            pl, cl = _dose_row(before), _dose_row(after)
            r_dose = plan.plan_read_carryover(_cur([cl]), _prev([pl]), entry_route="manual")
            self.assertEqual([c["reason"] for c in r_dose["comparisons"]], ["dosage_changed"])
        prev_ot = {**deepcopy(prev), "instructions": [{"kind": "packing", "starts_on": "2026-12-01", "ends_on": "2026-12-14", "targets": [{"scope": "line", "number": 5}]}]}
        rows = [deepcopy(r) if r["position"] != 5 else {**deepcopy(r), "pack_exclusion": ""} for r in prev_ot["lines"]]
        r_ot = plan.plan_read_carryover(_cur(rows), prev_ot, entry_route="paper_qr")
        self.assertEqual((r_ot["proposals"]["pack_exclusions"], any(h.get("previous_position") == 5 and h["reason"] == "onetime_or_period_limited_excluded" for h in r_ot["holds"])), ([], True))
        unknown = {"source_key": None, "institution": "", "department": ""}
        r_src = plan.plan_read_carryover(_cur([deepcopy(prev["lines"][0])], **unknown), _prev([deepcopy(prev["lines"][0])], **unknown), entry_route="manual")
        self.assertEqual((r_src["holds"][0]["reason"], r_src["proposals"]["prep_groups"]), ("source_unknown", []))

    def test_unresolved_81_181_281_techo_split_and_1765_never_cleared(self):
        prev = _six_drug_base()
        cases = [("paper_qr", [{"source": "paper", "record": "81", "scope": "prescription", "kind": "one_pack", "resolved": False}], {}, {"paper_81_target_unknown"}, {1, 2, 3, 4}),
            ("paper_qr", [{"source": "paper", "record": "181", "rp_no": 3, "kind": "one_pack", "resolved": False}], {}, {"paper_181_pack_exclusion_conflict"}, {4}),
            ("paper_qr", [{"source": "paper", "record": "281", "position": 1, "kind": "one_pack", "resolved": False}], {}, {"paper_281_drug_unresolved"}, {1}),
            ("techo_qr", [{"source": "techo", "record": "281", "position": 3, "resolved": False}, {"source": "techo", "record": "311", "rp_no": 1, "resolved": False}], {}, {"techo_281_unresolved", "techo_311_unresolved"}, {1, 2, 3}),
            ("paper_qr", [], {"split_dispensing_unknown": True}, {"split_dispensing_quantity_unknown"}, {1, 2, 3, 4}),
            ("paper_qr", [], {"split_trace": [{"line_no": 1, "original_line": ""}]}, {"split_origin_ambiguous"}, {1})]
        for route, recs, extra, expected, blocked in cases:
            res = plan.plan_read_carryover(_cur([deepcopy(r) for r in prev["lines"]], unresolved_records=recs, **extra), prev, entry_route=route)
            self.assertTrue(expected <= {u["reason"] for u in res["unresolved_checks"] if u["cleared_by_carryover"] is False} and {p for g in res["proposals"]["prep_groups"] for p in g["positions"]}.isdisjoint(blocked), expected)
        ok_row = {**deepcopy(prev["lines"][3]), "position": 1}
        r_ok = plan.plan_read_carryover(_cur([ok_row], unresolved_records=[{"source": "paper", "record": "281", "position": 1, "resolved": True, "resolution_kind": "inquiry_confirmed", "resolved_by": "ph1"}]), prev, entry_route="paper_qr")
        r_fake = plan.plan_read_carryover(_cur([ok_row], unresolved_records=[{"source": "paper", "record": "281", "position": 1, "resolved": True}]), prev, entry_route="paper_qr")
        self.assertEqual((r_ok["unresolved_checks"], len(r_ok["resolved_records"]), len(r_ok["proposals"]["prep_groups"]), len(r_fake["unresolved_checks"]), r_fake["proposals"]["prep_groups"]), ([], 1, 1, 1, []))

    def test_inquiry_vs_dispense_only_days_disabled_and_fail_closed_inputs(self):
        prev = _six_drug_base()
        cur_inq = _cur([{**deepcopy(prev["lines"][0]), "days": 21, "paper_days": 28, "inquiry_change": {"status": "confirmed", "prescriber_confirmed": True, "effective_days": 21, "inquiry_id": 501}, "techo_arrival": {"dispensed_days": 21}},
                        {**deepcopy(prev["lines"][1]), "paper_days": 28}])
        cur_disp = _cur([_line(1, 1, "111111111", "合成薬A錠5mg「甲」", timings=("morning", "evening"), usage="1日2回朝夕食後", days=28, paper_days=28, dispense_event={"dispensed_days": 21, "on_hand_days": 7}, techo_arrival={"dispensed_days": 21})])
        r_inq, r_disp = plan.plan_read_carryover(cur_inq, prev, entry_route="paper_qr"), plan.plan_read_carryover(cur_disp, prev, entry_route="paper_qr")
        self.assertEqual((r_inq["day_reconciliations"][0]["case_kind"], r_inq["day_reconciliations"][0]["prescribed_days"], any(c["reason"] == "group_days_mismatch" for c in r_inq["comparisons"]) and r_inq["proposals"]["prep_groups"] == [], r_disp["day_reconciliations"][0]["case_kind"], r_disp["day_reconciliations"][0]["prescribed_days"], r_disp["day_reconciliations"][0]["days_rewrite_blocked"], cur_disp["lines"][0]["days"]), ("inquiry_adjusted_days", 21, True, "dispense_only_shortened", 28, True, 28))
        before = deepcopy(cur_inq)
        r_dis = plan.plan_read_carryover(cur_inq, {"lines": 123}, entry_route="manual", disabled=True)
        self.assertTrue(r_dis["disabled"] and cur_inq == before and r_dis["proposals"] == {"prep_groups": [], "pack_exclusions": [], "processing_candidates": []})
        for edit, reason in (({"patient_id": 99}, "patient_mismatch"), ({"patient_id": None}, "patient_mismatch"), ({"department": "外科"}, "source_mismatch")):
            iso_cur = _cur([_line(1, 3, "555555555", "合成薬E錠10mg", timings=("evening",), usage="1日1回夕食後")], unresolved_records=[{"source": "paper", "record": "181", "rp_no": 3, "kind": "one_pack", "resolved": False}])
            r_iso = plan.plan_read_carryover(iso_cur, {**prev, **edit}, entry_route="paper_qr")
            self.assertEqual((r_iso["unresolved_checks"][0]["reason"], r_iso["holds"][0]["reason"], r_iso["proposals"]["prep_groups"]), ("paper_181_unresolved", reason, []))
        for bad_amount in ("1/0", "0", "-1"):
            self.assertTrue(any(h["reason"] == "unread_or_unknown" for h in plan.plan_read_carryover(_cur([_line(1, 1, "111111111", "合成薬A錠5mg「甲」", amount=bad_amount)]), prev, entry_route="manual")["holds"]))
        for kw in ({"entry_route": "invalid"}, {"entry_route": "manual", "protected": {"1": {"packing": "manual"}}}, {"entry_route": "manual", "protected": {5: {"pack_exclusion": {"morning": "cleared"}}}}, {"entry_route": "manual", "protected": {6: {"processing": {"morning": "manual"}}}}, {"entry_route": "manual", "protected": {1: {"packing": {"lunch": "manual"}}}}, {"entry_route": "manual", "line_matches": {"1": 1}}, {"entry_route": "manual", "line_matches": [{"position": 1, "previous_position": True}]}):
            with self.assertRaises(InvalidFields):
                plan.plan_read_carryover(cur_inq, prev, **kw)
        bad_kind = deepcopy(cur_inq)
        bad_kind["lines"][0]["line_kind"] = []
        with self.assertRaises(InvalidFields):
            plan.plan_read_carryover(bad_kind, prev, entry_route="manual")
        overlap_cases = (([{"group_no": 1, "kind": "one_pack", "positions": [1], "timings": ["morning"]}, {"group_no": 2, "kind": "separate", "positions": [1], "timings": ["morning"]}], False), ([{"group_no": 1, "kind": "crush", "positions": [1], "timings": ["morning"]}, {"group_no": 2, "kind": "split", "positions": [1], "timings": ["morning"]}], False), ([{"group_no": 1, "kind": "one_pack", "positions": [1], "timings": ["morning"]}], True))
        for groups, excluded in overlap_cases:
            bad_prev = _prev([{**deepcopy(prev["lines"][0]), "pack_exclusion": "moisture" if excluded else ""}], groups)
            with self.assertRaises(InvalidFields):
                plan.plan_read_carryover(cur_inq, bad_prev, entry_route="manual")
        with self.assertRaises(InvalidFields):
            plan.plan_read_carryover(cur_inq, {**prev, "institution": 1}, entry_route="manual")
        with self.assertRaises(InvalidFields):
            plan.plan_read_carryover(cur_inq, "bad", entry_route="manual")


class TestReadSessionCarryover(unittest.TestCase):
    def _read(self, kind, blocks, *, sources=None, pending=(), omitted=None, notes=(), prep=None):
        generation = session.context.Generation(1, 1, 1, None, "test")
        scan = SimpleNamespace(staff_id=1, patient_id=10, allowed=None, generation=generation)
        rx = {"rps": blocks, "prep": pending if prep is None else prep, "instructions": notes,
              "institution": {}, "department": "", "omitted": omitted or {}}
        parsed = {"format": kind, "version": "11" if kind == "rx" else "08", "prescriptions": [rx]}
        if sources:
            parsed["source"] = {"rps": sources, "institution_code": None}
        lines = [{"rp_no": i} for i, block in enumerate(blocks, 1) for _ in block["drugs"]]
        checks = [{"kind": "prep", "scope": "rx", "prep_kind": k} for k in pending]
        draft = {"record": {"lines": lines}, "checks": checks, "dispensed_on": None}
        return session._read_of("scan", scan, parsed, 0, draft, "match", {}, "key", 100)

    def _block(self, count=1, **extra):
        return {"usage": {"form": "1", "name": "朝", "unit": "日分", "quantity": 28},
                "drugs": [{"name": "合成薬", "code_type": "receipt", "code": "", "amount": "1",
                           "unit": "錠", "supplements": []} for _ in range(count)], **extra}

    def _verify(self, held, ids, groups=(), excluded=(), generation=None):
        store = Mock()
        store.read.return_value = held
        values = {"patient_id": 10, "lines": [{"direction": {"form": "1"}} for _ in ids],
                  "prep_groups": list(groups)}
        with patch.object(session, "gate", return_value=(None, generation or held.generation)):
            return session.verify(None, None, {"id": "a" * 24, "row_ids": ids, "excluded": list(excluded)},
                                  values, staff_id=1, allowed=None, store=store)

    def test_81_only_explicit_current_group_can_resolve_and_generation_is_checked(self):
        held = self._read("rx", [self._block(), self._block()], sources=[{"drugs": [{}]}] * 2,
                          pending=("one_pack",))
        group = {"group_no": 1, "kind": "one_pack", "positions": [1, 2]}
        with self.assertRaises(InvalidFields):
            self._verify(held, [2, 1])
        with self.assertRaises(InvalidFields):
            self._verify(held, [None, 1], [{**group, "positions": [1]}], excluded=[2])
        with self.assertRaises(session.Conflict):
            self._verify(held, [2, 1], [group], generation=session.context.Generation(2, 1, 1, None, "test"))
        read = self._verify(held, [2, 1], [group])
        session.verify_carryover(read, [])
        with self.assertRaises(InvalidFields):
            session.verify_carryover(read, [group])
        prev = _six_drug_base()
        cur = _cur(prev["lines"][:2], unresolved_records=[{"resolved": True, "resolution_kind": "staff_resolved",
                                                         "resolved_by": "test"}])
        proposal = plan.plan_read_carryover(cur, prev, entry_route="paper_qr", read=read)
        self.assertEqual(proposal["proposals"]["prep_groups"], [])
        self.assertEqual(proposal["unresolved_checks"][0]["record"], "81")
        self.assertNotIn("carryover_guards", held.origin())

    def test_unknown_paper_note_or_form_blocks_carryover_only(self):
        prev = _six_drug_base()
        for notes, prep, form in ((["備考"], [], "1"), (["一包化"], ["one_pack"], "")):
            with self.subTest(notes=notes):
                blocks = [self._block(), self._block()]
                blocks[1]["usage"]["form"] = form
                held = self._read("rx", blocks, sources=[{"drugs": [{}]}] * 2, notes=notes, prep=prep)
                read = self._verify(held, [1, 2])
                proposal = plan.plan_read_carryover(_cur(prev["lines"][:2]), prev, entry_route="paper_qr", read=read)
                self.assertEqual(proposal["proposals"]["prep_groups"], [])
                self.assertIn("81", [item["record"] for item in proposal["unresolved_checks"]])
                session.verify_carryover(read, [])
                with self.assertRaises(InvalidFields):
                    session.verify_carryover(read, [{"positions": [2]}])

    def test_original_rp_and_drug_follow_reorder_exclusion_and_regrouping(self):
        held = self._read("rx", [self._block(2, prep=["one_pack"]), self._block(), self._block()],
                          sources=[{"drugs": [{}, {}]}, {"drugs": [{"supplements": [{"kind": "9"}]}]},
                                   {"drugs": [{}]}])
        read = self._verify(held, [3, 4, 1], excluded=[2])
        self.assertEqual([(r["record"], r["position"]) for r in read["terms"]["unresolved_records"]],
                         [("181", 3), ("281", 1)])
        prev = _six_drug_base()
        cur = _cur([{**prev["lines"][i], "position": n, "rp_no": 1} for n, i in enumerate((0, 2, 1), 1)])
        result = plan.plan_read_carryover(cur, prev, entry_route="paper_qr", read=read)
        self.assertEqual([g["positions"] for g in result["proposals"]["prep_groups"]], [[2]])
        session.verify_carryover(read, result["proposals"]["prep_groups"])
        with self.assertRaises(InvalidFields):
            session.verify_carryover(read, [{"positions": [2, 3]}])
        with self.assertRaises(InvalidFields):
            session.verify_carryover(read, [], [{"position": 1}])
        with self.assertRaises(InvalidFields):
            plan.plan_read_carryover(cur, prev, entry_route="techo_qr", read=read)

    def test_techo_notes_and_unknown_target_do_not_leak_text_or_accept_carryover(self):
        block = self._block(2)
        block["drugs"][0]["supplements"] = ["合成補足"]
        blocks = [block, self._block(2, has_usage_supplement=True)]
        read = self._verify(self._read("techo", blocks), [4, 3, 2, 1])
        records = read["terms"]["unresolved_records"]
        self.assertEqual([(r["record"], r["position"]) for r in records], [("281", 4), ("311", 2), ("311", 1)])
        self.assertNotIn("合成補足", repr(records))
        session.verify_carryover(read, [{"positions": [3]}])
        for position in (1, 2, 4, True, 0, 5):
            with self.assertRaises(InvalidFields):
                session.verify_carryover(read, [{"positions": [position]}])
        other = self._verify(self._read("techo", blocks, omitted={"281": 1}), [4, 3, 2, 1])
        with self.assertRaises(InvalidFields):
            session.verify_carryover(other, [{"positions": [3]}])

    def test_current_split_quantity_and_expired_onetime_remain_protected(self):
        held = self._read("rx", [self._block(divided_total="28"), self._block()], sources=[{"drugs": [{}]}] * 2)
        read = self._verify(held, [1, 2])
        prev = _six_drug_base()
        cur = _cur(prev["lines"][:2])
        result = plan.plan_read_carryover(cur, prev, entry_route="paper_qr", read=read)
        self.assertEqual(result["unresolved_checks"][0]["reason"], "split_dispensing_quantity_unknown")
        self.assertEqual(result["proposals"]["prep_groups"], [])
        clean = self._verify(self._read("techo", [self._block(2)]), [1, 2])
        expired = {**prev, "onetime": {"targets": [{"group_no": "bad"}]}}
        result = plan.plan_read_carryover(cur, expired, entry_route="techo_qr", read=clean)
        self.assertFalse(any(result["proposals"].values()))
