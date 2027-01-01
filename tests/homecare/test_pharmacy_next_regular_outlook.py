"""#1870 合成データのみで次回定期の見通し4区分と持ち越し禁止境界を検証する。"""
from copy import deepcopy
import json
import re
import unittest
import pharmacy_medication_changes as medication
import pharmacy_next_regular_outlook as outlook
import pharmacy_onetime_packaging as pack
from rx_testkit import line

STAFF = dict(actor=1, staff_id=1, active=True, pharmacist=True, read_only=False, resident=True,
             write_level="clinical_confirm", operation="create", generation=1, auto_used=False, state="ready")
ACCESS, _DATE_RE = dict(patient_id=7, authorized=True), re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")

def grp(no, kind, timings, *positions):
    return dict(group_no=no, kind=kind, timings=list(timings), positions=list(positions), label="", note="")
def rx_course(pid, day, lines, groups=(), *, version=1, defaults_revision=2, **extra):
    return {**dict(patient_id=7, source_key=8, institution="合成医院", department="合成科", prescription_id=pid, version=version, issued_on=day, prescription_kind="regular", voided_at=None, original_read=True,
                   authorized=True, content_changed=False, defaults_revision=defaults_revision, period_applicable=False, original_specified=False, pharmacist_confirmation=False, crush_restricted=False, stopped=False,
                   lines=deepcopy(list(lines)), prep_groups=deepcopy(list(groups)), mixes=[], instructions=[]), **extra}
def regular_line(name, code, *, rp_no=1, day="2026-02-01", days=28, one_pack=False, **extra):
    return line(name, rp_no, drug_code=code, usage="１日２回朝夕食後　服用", code="1012040400000000", timings=["morning", "evening"], started_on=day, days=days, pack_exclusion="", one_pack=one_pack, **extra)
def shaped(item):
    return medication._shape(item, "medication_changes.1")

class NextRegularOutlookTest(unittest.TestCase):
    def setUp(self):
        la, lb = regular_line("合成薬A錠1mg", "690000001", one_pack=True), regular_line("合成薬B錠1mg", "690000002", one_pack=True)
        self.normal = rx_course(1, "2026-01-01", [la, lb], [grp(1, "one_pack", ["morning", "evening"], 1, 2)])
        self.second_groups = [grp(1, "one_pack", ["morning"], 1, 2), grp(2, "separate", ["evening"], 1), grp(3, "separate", ["evening"], 2)]
        self.second = rx_course(2, "2026-02-01", [dict(la, started_on="2026-02-01"), dict(lb, started_on="2026-02-01")],
                                self.second_groups, copied_from=1, copy_origin={"kind": "previous_do", "source_version": 1}, copy_row_ids=[1, 2])
        self.marked = {**self.second, "onetime": pack.mark(self.second, [2, 3], normal=self.normal)}

    def run_eval(self, draft, **kw):
        before = deepcopy((draft, kw))
        res = outlook.evaluate(draft, **kw)
        self.assertEqual((draft, kw), before)
        self.assertEqual(res["summary"]["generated_future_dates"], 0)
        # 結果に出してよい日付は、薬剤師が示した転院の発効日だけ。
        undated = {**res, "items": [{k: v for k, v in it.items() if k != "transfer_on"} for it in res["items"]]}
        self.assertIsNone(_DATE_RE.search(json.dumps(undated, ensure_ascii=False)))
        for it in res["items"]:
            pb = it["axes"]["period_basis"]
            self.assertEqual((pb["generated_start_on"], pb["generated_end_on"], pb["status"] == "confirmed"), (None, None, pb["confirmed"]))
            self.assertEqual((it["axes"]["approval_and_actuals"]["carry_over_allowed"], it["axes"]["approval_and_actuals"]["duplicated"]), (False, False))
        return res

    def test_onetime_evening_separate_paired_with_ordinary_change(self):
        res_ot = self.run_eval(self.marked, normal=self.normal, history=[self.normal])
        self.assertEqual((res_ot["status"], res_ot["summary"]["packaging_plan"]["action"], [it["classification"] for it in res_ot["items"]]), ("ok", "restore", [outlook.CANDIDATE, outlook.CANDIDATE]))
        for it in res_ot["items"]:
            self.assertEqual((it["axes"]["packaging"]["action"], it["axes"]["packaging"]["reverts_to_previous"], it["axes"]["period_basis"]["origin"], it["axes"]["period_basis"]["status"], it["axes"]["period_basis"]["confirmed"]), ("restore", True, "unknown_draft", "unknown", False))
        res_ord = self.run_eval(self.second, normal=self.normal, history=[self.normal])
        self.assertEqual(res_ord["summary"]["packaging_plan"]["action"], "carry")
        for it in res_ord["items"]:
            self.assertEqual((it["classification"], it["axes"]["packaging"]["action"], it["axes"]["packaging"]["reverts_to_previous"]), (outlook.CANDIDATE, "carry", False))

    def preference(self):
        a, b = self.second["lines"]
        return dict(self.second, lines=[dict(a, pack_exclusion="preference", one_pack=None), b],
                    prep_groups=[grp(1, "one_pack", ["morning", "evening"], 2)])

    def test_preference_plan_and_lines_agree_without_changing_the_draft(self):
        rx = self.preference()
        saved = pack.mark(rx, exclusion_positions=[1], normal=self.normal)
        for draft in (dict(rx, onetime=saved), dict(rx, onetime=saved, copy_row_ids=None),
                      dict(rx, prescription_id=None, copy_row_ids=None, onetime_exclusion_positions=[1])):
            res = self.run_eval(draft, normal=self.normal, history=[self.normal])
            plan = res["summary"]["packaging_plan"]
            self.assertEqual((plan["action"], plan["clear_exclusion_positions"], plan["one_pack"]), ("restore", [1], [True, True]))
            self.assertEqual(plan["prep_groups"][0]["positions"], [1, 2])
            a, b = [it["axes"] for it in res["items"]]
            for axes in (a, b):
                self.assertEqual(axes["packaging"]["action"], "restore")
                self.assertEqual(axes["packaging"]["prep_groups"], plan["prep_groups"])
            self.assertTrue(a["packaging"]["reverts_to_previous"])
            self.assertFalse(b["packaging"]["reverts_to_previous"])
            self.assertEqual([x["onetime_adjustment"]["kind"] for x in (a, b)], ["onetime_packaging", "none"])
        ordinary = self.run_eval(rx, normal=self.normal)
        self.assertNotIn("clear_exclusion_positions", ordinary["summary"]["packaging_plan"])
        self.assertEqual(ordinary["items"][0]["axes"]["packaging"]["action"], "unset")

    def test_only_members_of_the_restored_pack_can_block_it_as_temporary(self):
        third = regular_line("合成薬C錠1mg", "690000003", rp_no=2)
        normal = dict(self.normal, lines=[*self.normal["lines"], third])
        rx = self.preference()
        rx.update(lines=[*rx["lines"], third], copy_row_ids=[1, 2, 3], onetime_exclusion_positions=[1])
        for role in ("temporary", "bridge"):
            for pos in (1, 2, 3):
                with self.subTest(role=role, pos=pos):
                    change = shaped(dict(role=role, position=pos, relation="none", confirmation="confirmed",
                                         evidence="prescription", starts_on="2026-02-01", ends_on="2026-02-10"))
                    result = self.run_eval(dict(rx, medication_changes=[change]), normal=normal)
                    plan = result["summary"]["packaging_plan"]
                    self.assertEqual(plan["action"], "restore" if pos == 3 else "unset")
                    if pos == 3:
                        self.assertEqual(plan["clear_exclusion_positions"], [1])
                        self.assertEqual(plan["prep_groups"][0]["positions"], [1, 2])
                        self.assertEqual(result["items"][2]["axes"]["packaging"]["action"], "none")

    def test_protect_the_referenced_drug_but_keep_a_confirmed_switch_destination(self):
        old = {"prescription_id": 5, "version": 1, "position": 1}
        switch = shaped(dict(role="new", position=2, relation="switch", previous=old, confirmation="confirmed",
                             evidence="prescription", starts_on="2026-01-01"))
        normal = dict(self.normal, medication_changes=[switch])
        pending = shaped(dict(role="unknown", position=1, relation="unknown", confirmation="pending",
                              evidence="prescription", pending_reason="relation", starts_on="2026-02-10",
                              previous={"prescription_id": 2, "version": 1, "position": 2}))
        other = rx_course(3, "2026-02-10", [regular_line("合成薬C", "690000003")], medication_changes=[pending])
        for history, expected in (([normal], "restore"), ([normal, other], "unset")):
            result = self.run_eval(self.marked, normal=normal, history=history)
            self.assertEqual(result["summary"]["packaging_plan"]["action"], expected)

    def test_departure_in_an_independent_pack_never_restores_its_partner(self):
        other = [regular_line("合成薬" + s, "69000000" + str(n), rp_no=2, one_pack=True)
                 for n, s in enumerate("CD", 3)]
        group = grp(2, "one_pack", ["morning", "evening"], 3, 4)
        normal = dict(self.normal, lines=[*self.normal["lines"], *other],
                      prep_groups=[*self.normal["prep_groups"], group])
        rx = self.preference()
        rx.update(lines=[*rx["lines"], *other], copy_row_ids=[1, 2, 3, 4],
                  prep_groups=[*rx["prep_groups"], group], onetime_exclusion_positions=[1])
        temp = shaped(dict(role="temporary", position=3, relation="none", confirmation="confirmed",
                           evidence="prescription", starts_on="2026-02-01"))
        for changes, events in (([temp], []), ([], [dict(ACCESS, kind="stop", position=3)])):
            with self.subTest(changes=changes):
                result = self.run_eval(dict(rx, medication_changes=changes), normal=normal, latest_events=events)
                plan = result["summary"]["packaging_plan"]
                self.assertEqual(plan["action"], "restore")
                self.assertEqual([g["positions"] for g in plan["prep_groups"]], [[1, 2]])
                self.assertEqual(plan["one_pack"], [True, True, None, None])
                self.assertEqual([i["axes"]["packaging"]["action"] for i in result["items"]],
                                 ["restore", "restore", "none", "unset"])
                partner = result["items"][3]
                self.assertEqual(partner["classification"], outlook.NEEDS_RECHECK)
                self.assertIn("copack_member_departed", partner["axes"]["packaging"]["reasons"])

    def test_exclusion_and_separate_group_can_be_marked_together(self):
        rx = self.preference()
        rx["lines"][1] = dict(rx["lines"][1], one_pack=None)
        rx.update(prep_groups=[grp(1, "separate", ["morning", "evening"], 2)],
                  onetime_group_nos=[1], onetime_exclusion_positions=[1])
        res = self.run_eval(rx, normal=self.normal)
        self.assertEqual(res["summary"]["packaging_plan"]["clear_exclusion_positions"], [1])
        self.assertTrue(all(it["axes"]["packaging"]["reverts_to_previous"] for it in res["items"]))

    def test_temporary_instruction_is_not_removed_by_the_outlook(self):
        for kind in ("manual", "corrected"):
            order = dict(kind="packing", status="confirmed", origin={"kind": kind}, timings=["evening"],
                         targets=[dict(scope="line", number=1)], value=dict(method="excluded", exclusion_reason="preference"))
            rx = dict(self.second, prep_groups=[self.second_groups[0], grp(2, "one_pack", ["evening"], 2)],
                      instructions=[order], instruction_state="present", onetime_exclusion_positions=[1])
            with self.subTest(origin=kind):
                res = self.run_eval(rx, normal=self.normal)
                plan = res["summary"]["packaging_plan"]
                self.assertEqual((plan["action"], plan["reasons"]), ("unset", ["onetime_restore_blocked"]))
                self.assertNotIn("clear_exclusion_positions", plan)
            for edit in (dict(status="pending"), dict(starts_on="2026-02-01"), dict(origin={"kind": "dispensing"}),
                         dict(value={"method": "excluded", "exclusion_reason": "physician"})):
                self.assert_no_exclusion_restore(dict(rx, instructions=[order | edit]))

    def test_line_and_instruction_duplicate_stays_unset(self):
        order = dict(kind="packing", status="confirmed", origin={"kind": "manual"}, timings=["evening"],
                     targets=[dict(scope="line", number=1)], value=dict(method="excluded", exclusion_reason="preference"))
        rx = dict(self.preference(), instructions=[order], instruction_state="present", onetime_exclusion_positions=[1])
        self.assert_no_exclusion_restore(rx)

    def test_line_preference_restore_keeps_unrelated_instruction_and_independent_line(self):
        third = regular_line("合成薬C錠1mg", "690000003", rp_no=2)
        normal = dict(self.normal, lines=[*self.normal["lines"], deepcopy(third)])
        rx = self.preference()
        unrelated = dict(kind="packing", status="confirmed", origin={"kind": "manual"}, timings=["morning"],
                         targets=[dict(scope="line", number=3)], value=dict(method="separate"))
        rx.update(lines=[*rx["lines"], deepcopy(third)], copy_row_ids=[1, 2, 3], instructions=[unrelated],
                  instruction_state="present", onetime_exclusion_positions=[1])
        res = self.run_eval(rx, normal=normal)
        plan = res["summary"]["packaging_plan"]
        self.assertEqual((plan["action"], plan["clear_exclusion_positions"], plan["one_pack"]), ("restore", [1], [True, True, None]))
        self.assertEqual([it["axes"]["packaging"]["action"] for it in res["items"]], ["restore", "restore", "carry"])
        self.assertEqual((res["items"][2]["classification"], res["items"][2]["next_addition_allowed"]), (outlook.CANDIDATE, True))

    def assert_no_exclusion_restore(self, draft, **kw):
        res = self.run_eval(draft, **{"normal": self.normal, **kw})
        plan = res["summary"]["packaging_plan"]
        self.assertEqual(plan["action"], "unset")
        self.assertNotIn("clear_exclusion_positions", plan)
        self.assertTrue(all(it["axes"]["packaging"]["action"] != "restore" for it in res["items"]))

    def test_exclusion_cannot_override_protection_or_mismatched_members(self):
        rx = dict(self.preference(), onetime_exclusion_positions=[1])
        a, b = rx["lines"]
        for edit in (dict(original_specified=True), dict(pharmacist_confirmation=True), dict(read_source_kind="rx"),
                     dict(lines=[a, dict(b, original_specified=True)]), dict(lines=[a, dict(b, drug_code="690000099")]),
                     dict(lines=[a, dict(b, days=27)]), dict(lines=[a, dict(b, timings=["morning"])]),
                     dict(prep_groups=[], lines=[a, dict(b, one_pack=None)]), dict(onetime_exclusion_positions=[1, 1]),
                     *(dict(lines=[dict(a, pack_exclusion=reason), b]) for reason in ("physician", "light", "moisture"))):
            with self.subTest(edit=edit):
                self.assert_no_exclusion_restore(rx | edit)
        marked = dict(rx, onetime=pack.mark(rx, exclusion_positions=[1], normal=self.normal))
        self.assert_no_exclusion_restore(dict(rx, prescription_id=3, copied_from=2), normal=marked)
        self.assert_no_exclusion_restore(dict(marked, lines=[dict(a, pack_exclusion="light"), b]))
        self.assert_no_exclusion_restore(rx, history=[dict(self.normal, onetime=marked["onetime"])])
        self.assert_no_exclusion_restore(rx, normal=dict(self.normal, authorized=False))

    def test_exclusion_checks_stops_on_both_members_in_draft_and_history(self):
        rx = dict(self.preference(), onetime_exclusion_positions=[1])
        for rel in ("stop", "hold", "switch", "replace"):
            for p in (1, 2):
                change = dict(relation=rel, previous=dict(position=p), confirmation="pending")
                self.assert_no_exclusion_restore(dict(rx, medication_changes=[change]))
                self.assert_no_exclusion_restore(rx, normal=dict(self.normal, medication_changes=[change]))
                for source in (1, 2):
                    ref = dict(change, previous=dict(position=p, prescription_id=source, version=1))
                    later = rx_course(3, "2026-03-01", [], medication_changes=[ref])
                    self.assert_no_exclusion_restore(rx, history=[later])
                    self.assert_no_exclusion_restore(dict(rx, medication_changes=[ref]))
                    res = self.run_eval(rx, normal=self.normal, history=[dict(later, voided_at=10)])
                    self.assertEqual(res["summary"]["packaging_plan"]["action"], "restore")

    def test_false_restoration_traps_all_return_unset(self):
        third = rx_course(3, "2026-03-01", [dict(r, started_on="2026-03-01") for r in self.second["lines"]],
                          self.second_groups, copied_from=2, copy_origin={"kind": "previous_do", "source_version": 1}, copy_row_ids=[1, 2])
        third["onetime"] = pack.mark(third, [2, 3], normal=self.marked)
        b_alt = dict(self.second["lines"][1], drug_name="合成薬B錠2mg", drug_code="690000099")
        b_meal = dict(self.second["lines"][1], rp_no=2, usage="１日２回朝夕食前　服用", direction={**self.second["lines"][1]["direction"], "code": "1012010100000000"})
        cases = [
            ("consecutive", third, dict(normal=self.marked, history=[self.normal, self.marked])),
            ("late_defaults", self.marked, dict(normal=self.normal, history=[self.normal], latest_defaults_revision=3)),
            ("defaults_order", self.marked, dict(normal=self.normal, history=[self.normal], latest_events=[dict(ACCESS, kind="defaults_revision", revision=3), dict(ACCESS, kind="defaults_revision", revision=2)])),
            ("defaults_max", self.marked, dict(normal=self.normal, history=[self.normal], latest_defaults_revision=2, latest_events=[dict(ACCESS, kind="defaults_revision", revision=3)])),
            ("old_voided", self.marked, dict(normal=self.normal, history=[dict(self.normal, version=2, voided_at=10)])),
            ("cur_stopped", self.marked, dict(normal=self.normal, history=[self.normal, dict(self.marked, version=2, stopped=True)])),
            ("diff_strength", {**self.second, "lines": [self.second["lines"][0], b_alt], "onetime_group_nos": [2, 3]}, dict(normal=self.normal)),
            ("one_departed", self.marked, dict(normal=self.normal, latest_events=[dict(ACCESS, kind="stop", position=2)])),
            ("explicit_orig", {**self.second, "original_specified": True, "onetime_group_nos": [2, 3]}, dict(normal=self.normal)),
            ("safety_excl", {**self.second, "lines": [{**self.second["lines"][0], "pack_exclusion": "light"}, self.second["lines"][1]], "onetime_group_nos": [2, 3]}, dict(normal=self.normal)),
            ("modified_copack", {**self.second, "lines": [self.second["lines"][0], b_meal], "onetime_group_nos": [2, 3]}, dict(normal=self.normal)),
        ]
        for label, draft, kw in cases:
            with self.subTest(case=label):
                res = self.run_eval(draft, **kw)
                self.assertEqual(res["summary"]["packaging_plan"]["action"], "unset")
                self.assertTrue(all(it["axes"]["packaging"]["action"] != "restore" and not it["axes"]["packaging"]["reverts_to_previous"] for it in res["items"]))

    def test_zero_dispense_refs_follow_source_identity_across_reordered_sheets(self):
        a = regular_line("合成薬A錠1mg", "690000001", day="2026-01-01", one_pack=True)
        b = regular_line("合成薬B錠1mg", "690000002", day="2026-01-01")
        c = regular_line("合成薬C錠1mg", "690000003", day="2026-01-01", one_pack=True)
        source = rx_course(10, "2026-01-01", [a, b, c])
        previous = rx_course(11, "2026-02-01", [b])
        current = rx_course(13, "2026-03-01", [
            regular_line("合成薬B錠1mg", "690000002", day="2026-03-01"),
            regular_line("合成薬A錠1mg", "690000001", day="2026-03-01", one_pack=True)])
        def adjustment(position, ident):
            return dict(ACCESS, source_prescription_id=10, source_prescription_version=1, source_position=position,
                        prescription_id=11, prescription_version=1, adjustment_id=ident, version=1,
                        category="residual", outcome="not_dispensed", role="continue", scope="linked",
                        cancelled_at=None)

        def decision(position, source_position, prescription):
            return dict(ACCESS, source_prescription_id=10, source_prescription_version=1, source_position=source_position,
                        prescription_id=prescription, prescription_version=1, position=position,
                        confirmation="confirmed", scope="linked", relation="resume")
        separate = rx_course(12, "2026-03-01", [
            regular_line("合成薬C錠1mg", "690000003", day="2026-03-01"),
            regular_line("合成薬B錠1mg", "690000002", day="2026-03-01")])

        for same_day_separate in (None, separate):
            with self.subTest(same_day_separate=bool(same_day_separate)):
                prescriptions = [source, previous, current]
                decisions = [decision(2, 1, 13)]
                if same_day_separate:
                    prescriptions.append(same_day_separate)
                    decisions.append(decision(1, 3, 12))
                zero = dict(prescriptions=prescriptions, adjustments=[adjustment(1, 4), adjustment(3, 5)],
                            decisions=decisions, confirmations=[], inquiries=[])
                result = self.run_eval(current, previous=previous, zero_dispense_inputs=zero)
                b_item, a_item = [item for item in result["items"] if item["source"] == "draft_line"]
                self.assertEqual((b_item["drug_name"], a_item["drug_name"]), (b["drug_name"], a["drug_name"]))
                self.assertIsNone(b_item["basis"]["zero_dispense_ref"])
                ref = a_item["basis"]["zero_dispense_ref"]
                self.assertEqual((ref["source_prescription_id"], ref["source_position"], ref["position"]),
                                 (10, 1, 2))
                self.assertFalse(any(item["source"] == "draft_line" and item["drug_name"] == c["drug_name"]
                                     for item in result["items"]))

    def test_mixed_a_b_c_d_f_scenario(self):
        la, lb = regular_line("合成薬A錠", "690000001", rp_no=1, day="2026-04-01", days=21, one_pack=True), regular_line("合成薬B錠", "690000002", rp_no=2, day="2026-04-01", days=28)
        lc, ld = regular_line("合成薬C錠", "690000003", rp_no=3, day="2026-04-01", days=5, role="temporary"), regular_line("合成薬D錠", "690000004", rp_no=4, day=None, days=28)
        lf = regular_line("合成薬F錠", "690000006", rp_no=5, day="2026-02-01", days=28, ended_on="2026-02-28", one_pack=True)
        src_f, prev_f = rx_course(10, "2026-02-01", [lf, lb]), rx_course(11, "2026-03-01", [lb])
        draft = rx_course(None, "2026-04-01", [la, lb, lc, ld], [grp(1, "one_pack", ["morning", "evening"], 1), grp(2, "separate", ["evening"], 2)])
        adj_a = {1: dict(kind="leftover", leftover_days=7, prescribed_days=28, dispensed_days=21, inquiry_result="反映済", confirmed_by=9, delivered_at="2026-04-01T10:00")}
        zd = dict(prescriptions=[src_f, prev_f], adjustments=[dict(ACCESS, source_prescription_id=10, source_prescription_version=1, source_position=1, prescription_id=11, prescription_version=1,
                  adjustment_id=4, version=1, category="residual", outcome="not_dispensed", role="continue", scope="linked", cancelled_at=None)], decisions=[], confirmations=[], inquiries=[])
        res = self.run_eval(draft, previous=prev_f, period_origins=[dict(origin="manual"), dict(origin="manual"), dict(origin="manual"), dict(origin="cleared")],
                            period_context=STAFF, period_checked=False, line_adjustments=adj_a, zero_dispense_inputs=zd)
        dumped = json.dumps(res, ensure_ascii=False)
        for leak in ("反映済", "2026-04-01T10:00", "delivered_at", "dispensed_days", "confirmed_by", "leftover_days"):
            self.assertNotIn(leak, dumped)
        by_name = {it["drug_name"]: it for it in res["items"]}
        self.assertEqual((by_name["合成薬A錠"]["classification"], by_name["合成薬A錠"]["axes"]["packaging"]["scope"], by_name["合成薬A錠"]["axes"]["approval_and_actuals"]["blocked_items"]), (outlook.CANDIDATE, "packaging_only", ["actuals", "approval", "inquiry_result", "reduction"]))
        self.assertEqual((by_name["合成薬B錠"]["classification"], by_name["合成薬B錠"]["axes"]["packaging"]["action"], by_name["合成薬B錠"]["axes"]["period_basis"]["status"]), (outlook.CANDIDATE, "carry", "unconfirmed"))
        self.assertEqual((by_name["合成薬C錠"]["classification"], by_name["合成薬C錠"]["next_addition_allowed"], by_name["合成薬D錠"]["classification"], res["summary"]["period_guard"]["can_confirm"]), (outlook.ENDS_THIS_TIME, False, outlook.NEEDS_RECHECK, False))
        self.assertEqual((by_name["合成薬F錠"]["classification"], by_name["合成薬F錠"]["confirmation_only"], by_name["合成薬F錠"]["next_addition_allowed"], res["summary"]["next_additions_from_temporary_or_zero_dispense"]), (outlook.NEEDS_RECHECK, True, False, 0))

    def test_medication_changes_shape_inputs(self):
        lines = [regular_line("合成薬1錠", "690000001", rp_no=1, day="2026-04-01"), regular_line("合成薬2錠", "690000002", rp_no=2, day="2026-04-01")]
        chgs = [shaped(dict(position=1, role="temporary", relation="none", starts_on="2026-04-01", ends_on="2026-04-06", evidence="prescription", confirmation="confirmed")),
                shaped(dict(position=2, role="bridge", relation="none", starts_on="2026-04-01", ends_on="2026-04-07", evidence="prescription", confirmation="confirmed"))]
        self.assertEqual([(it["classification"], it["next_addition_allowed"]) for it in self.run_eval(rx_course(None, "2026-04-01", lines, medication_changes=chgs))["items"]], [(outlook.ENDS_THIS_TIME, False), (outlook.ENDS_THIS_TIME, False)])
        for rel, exp in (("stop", outlook.ENDS_THIS_TIME), ("hold", outlook.NEEDS_RECHECK)):
            res = self.run_eval(rx_course(None, "2026-04-01", lines, medication_changes=[shaped(dict(relation=rel, previous=dict(position=2), starts_on="2026-04-01", evidence="prescription", confirmation="confirmed"))]))
            self.assertEqual((res["items"][1]["classification"], res["items"][1]["next_addition_allowed"]), (exp, False))
        r_sw = self.run_eval(rx_course(None, "2026-04-01", lines, medication_changes=[shaped(dict(position=1, role="new", relation="switch", previous=dict(position=2), starts_on="2026-04-01", evidence="prescription", confirmation="confirmed"))]))
        self.assertIn(r_sw["items"][1]["classification"], (outlook.ENDS_THIS_TIME, outlook.NEEDS_RECHECK))
        self.assertFalse(r_sw["items"][1]["next_addition_allowed"])

    def test_period_candidate_and_confirm_checkbox_guard(self):
        draft = rx_course(None, "2026-04-01", [regular_line("合成薬D錠", "690000004", rp_no=1, day="2026-04-01", days=28)])
        unchecked = self.run_eval(draft, period_origins=[dict(origin="auto")], period_context=STAFF, period_checked=False)
        self.assertEqual((unchecked["items"][0]["classification"], unchecked["summary"]["period_guard"]["initial_checked"], unchecked["items"][0]["axes"]["period_basis"]["has_start_candidate"]), (outlook.NEEDS_RECHECK, False, True))
        clerk = self.run_eval(draft, period_origins=[dict(origin="auto")], period_context={**STAFF, "pharmacist": False}, period_checked=True)
        self.assertEqual((clerk["items"][0]["classification"], clerk["summary"]["period_guard"]["can_confirm"]), (outlook.NEEDS_RECHECK, False))
        checked = self.run_eval(draft, period_origins=[dict(origin="auto")], period_context=STAFF, period_checked=True)
        pb = checked["items"][0]["axes"]["period_basis"]
        self.assertEqual((checked["items"][0]["classification"], pb["status"], pb["confirmed"], pb["confirm_checked"], checked["summary"]["period_guard"]["verb"]), (outlook.NEEDS_RECHECK, "unconfirmed", False, True, "register_and_confirm"))
        saved = self.run_eval({**draft, "confirmed_period_saved": True}, period_origins=[dict(origin="auto")], period_context=STAFF, period_checked=True)
        self.assertEqual((saved["items"][0]["classification"], saved["items"][0]["axes"]["period_basis"]["status"], saved["items"][0]["axes"]["period_basis"]["confirmed"]), (outlook.CANDIDATE, "confirmed", True))
        man_clerk = self.run_eval(draft, period_origins=[dict(origin="manual")], period_context={**STAFF, "pharmacist": False}, period_checked=False)
        self.assertEqual((man_clerk["items"][0]["axes"]["period_basis"]["status"], man_clerk["items"][0]["axes"]["period_basis"]["confirmed"]), ("unconfirmed", False))

    def test_crush_narcotic_prohibited_and_no_duplication(self):
        lc = regular_line("合成粉砕薬", "690000010", rp_no=1, day="2026-04-01", days=14, crush_feasible=True)
        ln = regular_line("合成麻薬注", "690000011", rp_no=2, day="2026-04-01", days=7, route="continuous_sc", concentration="10mg/mL", rate="0.5mL/h", device="pca_pump", rescue="0.5mL")
        orders = [dict(kind="processing", status="confirmed", targets=[dict(scope="line", number=1)], origin=dict(kind="manual"), value=dict(method="crush", confirmation=dict(status="confirmed", confirmed_by=1))),
                  dict(kind="narcotic_pca", status="confirmed", targets=[dict(scope="line", number=2)], origin=dict(kind="manual"), value=dict(route="continuous_sc", confirmation=dict(status="confirmed", confirmed_by=1)))]
        res = self.run_eval(rx_course(None, "2026-04-01", [lc, ln], instructions=orders))
        self.assertEqual((res["items"][0]["classification"], res["items"][1]["classification"], res["items"][1]["axes"]["approval_and_actuals"]["prohibited_carryovers"]), (outlook.NEEDS_RECHECK, outlook.NEEDS_RECHECK, ["narcotic_concentration", "narcotic_device", "narcotic_rate", "narcotic_rescue"]))
        self.assertIn("crush_feasibility", res["items"][0]["axes"]["approval_and_actuals"]["prohibited_carryovers"])
        for secret in ("10mg/mL", "0.5mL/h", "pca_pump", "confirmed_by"):
            self.assertNotIn(secret, repr(res))

    def test_patient_scope_and_other_prescription_references_stay_safe(self):
        unsaved = rx_course(None, "2026-03-01", self.second["lines"])
        for draft in (self.marked, unsaved):
            res = self.run_eval(draft, normal=self.normal, latest_events=[dict(ACCESS, kind="stop", scope="patient", prescription_id=1)])
            self.assertEqual([(it["classification"], it["next_addition_allowed"]) for it in res["items"]], [(outlook.ENDS_THIS_TIME, False)] * 2)
            self.assertNotEqual(res["summary"]["packaging_plan"]["action"], "restore")
        code = dict(drug_code="690000002", code_system="mhlw_medicine")
        for label, extra, hit in (("code", code, [1]), ("name", dict(drug_name="合成薬B錠1mg"), [1]), ("position", dict(position=2), [1]), ("unresolved", dict(position=9), [0, 1])):
            with self.subTest(case=label):
                res = self.run_eval(self.marked, normal=self.normal, latest_events=[dict(ACCESS, kind="stop", prescription_id=1, **extra)])
                self.assertEqual([i for i, it in enumerate(res["items"]) if "latest_stop_other_prescription" in it["reasons"]], hit)
                self.assertEqual(res["items"][1]["classification"], outlook.NEEDS_RECHECK)
                self.assertEqual(res["summary"]["packaging_plan"]["action"], "unset")
                self.assertTrue(all(it["axes"]["packaging"]["action"] != "restore" for it in res["items"]))
        for relation in ("stop", "hold"):
            change = shaped(dict(relation=relation, previous=dict(prescription_id=1, version=1, position=2), starts_on="2026-02-01", evidence="prescription", confirmation="confirmed"))
            for history, expected in (([self.normal], [outlook.CANDIDATE, outlook.NEEDS_RECHECK]), ([], [outlook.NEEDS_RECHECK] * 2)):
                res = self.run_eval(rx_course(None, "2026-02-01", self.second["lines"], medication_changes=[change]), history=history)
                self.assertEqual([it["classification"] for it in res["items"]], expected)

    def test_voided_inputs_and_malformed_changes(self):
        for flag in (dict(voided_at=10), dict(voided=True), dict(void_kind="wrong_patient")):
            with self.subTest(flag=flag):
                res = self.run_eval(self.marked, normal={**self.normal, **flag})
                self.assertEqual(res["summary"]["packaging_plan"]["action"], "unset")
                void = self.run_eval(self.marked, normal=self.normal, history=[self.normal, dict(self.marked, version=2, **flag)])
                self.assertEqual((void["status"], void["reason"], void["items"]), ("failed", "draft_voided", []))
        for bad in ([None], [dict(relation="stop", previous="x")]):
            res = self.run_eval({**self.second, "medication_changes": bad})
            self.assertEqual((res["status"], res["reason"]), ("failed", "invalid_medication_changes"))

    def test_source_position_only_events_are_not_dropped(self):
        unsaved = rx_course(None, "2026-03-01", self.second["lines"])
        recheck, second_only = [outlook.NEEDS_RECHECK] * 2, [outlook.CANDIDATE, outlook.NEEDS_RECHECK]
        rows = (("stop_source", dict(kind="stop", source_prescription_id=1, source_position=2), recheck, second_only),
                ("stop_both_ids", dict(kind="stop", prescription_id=2, source_prescription_id=1, source_position=2), recheck, second_only),
                ("stop_no_id", dict(kind="stop", source_position=2), recheck, recheck))
        for label, extra, marked, plain in rows:
            for draft, expected in ((self.marked, marked), (unsaved, plain)):
                with self.subTest(case=label, draft=draft["prescription_id"]):
                    res = self.run_eval(draft, normal=self.normal, history=[self.normal], latest_events=[dict(ACCESS, **extra)])
                    self.assertEqual([it["classification"] for it in res["items"]], expected)
                    self.assertNotEqual(res["summary"]["packaging_plan"]["action"], "restore")

    def test_current_position_never_reads_source_prescription(self):
        a, b = self.second["lines"]
        ends_b = [(outlook.ENDS_THIS_TIME, False), (outlook.CANDIDATE, True)]
        for kind in ("stop",):  # 旧い転院は test_legacy_transfer_is_not_evidence で確かめる。
            for extra in (dict(), dict(source_position=2)):
                for pid in (None, 5):
                    for lines, position, expected in (([b, a], 1, ends_b), ([a, b], 2, ends_b[::-1])):
                        with self.subTest(kind=kind, extra=extra, draft=pid, position=position):
                            res = self.run_eval(rx_course(pid, "2026-03-01", lines), normal=self.normal, history=[self.normal],
                                                latest_events=[dict(ACCESS, kind=kind, position=position, source_prescription_id=1, **extra)])
                            self.assertEqual([(it["classification"], it["next_addition_allowed"]) for it in res["items"]], expected)
                            self.assertNotIn(f"latest_{kind}_other_prescription", json.dumps(res))

    def test_patient_wide_events_never_allow_zero_dispense_addition(self):
        lf = regular_line("合成薬F錠", "690000006", ended_on="2026-02-28")
        src_f, prev_f = rx_course(10, "2026-02-01", [lf]), rx_course(11, "2026-03-01", [])
        zd = dict(prescriptions=[src_f, prev_f], adjustments=[dict(ACCESS, source_prescription_id=10, source_prescription_version=1, source_position=1, prescription_id=11, prescription_version=1,
                  adjustment_id=4, version=1, category="residual", outcome="not_dispensed", role="continue", scope="linked", cancelled_at=None)], decisions=[], confirmations=[], inquiries=[])
        for extra, reason in ((dict(kind="strength_change", scope="patient"), "latest_strength_change"), (dict(kind="stop", source_position=1, source_prescription_id=10, source_prescription_version=1), "latest_stop")):
            with self.subTest(kind=extra["kind"]):
                res = self.run_eval(self.second, previous=prev_f, zero_dispense_inputs=zd, latest_events=[dict(ACCESS, **extra)])
                [item] = [it for it in res["items"] if it["source"] == "zero_dispense_followup"]
                self.assertIn(reason, item["reasons"])
                self.assertEqual((item["next_addition_allowed"], item["confirmation_only"], res["summary"]["next_additions_from_temporary_or_zero_dispense"]), (False, True, 0))

    def test_unverifiable_inputs_stay_safe_without_leaking(self):
        both = [outlook.NEEDS_RECHECK] * 2
        rows = (("hidden_stop", dict(kind="stop", scope="patient", authorized=False, drug_name="秘匿薬", note="秘匿理由")),
                ("hidden_transfer", dict(kind="transfer", scope="patient", authorized=False, note="秘匿理由")),
                ("hidden_unscoped_transfer", dict(kind="transfer", authorized=False, note="秘匿理由")),
                ("void_without_id", dict(kind="void")),
                ("blank_name_stop", dict(kind="stop", drug_name=" 　")))
        for label, extra in rows:
            with self.subTest(case=label):
                res = self.run_eval(self.marked, normal=self.normal, latest_events=[{**ACCESS, **extra}])
                self.assertEqual(([it["classification"] for it in res["items"]], res["summary"]["packaging_plan"]["action"]), (both, "unset"))
                self.assertNotIn("秘匿", json.dumps(res, ensure_ascii=False))
        hidden = self.run_eval(self.marked, normal={**self.normal, "authorized": False})
        self.assertEqual(hidden["summary"]["packaging_plan"]["action"], "unset")
        change = shaped(dict(relation="stop", previous=dict(prescription_id=1, version=1, position=2), starts_on="2026-02-01", evidence="prescription", confirmation="confirmed"))
        res = self.run_eval(rx_course(None, "2026-02-01", self.second["lines"], medication_changes=[change]), previous=self.normal)
        self.assertEqual([it["classification"] for it in res["items"]], [outlook.CANDIDATE, outlook.NEEDS_RECHECK])

    def test_latest_reconciliation_insufficient_basis_and_disabled_flag(self):
        ends, recheck = [outlook.ENDS_THIS_TIME] * 2, [outlook.NEEDS_RECHECK] * 2
        rows = (("line_stop", dict(event_id=1, version=1, kind="stop", position=1), [outlook.ENDS_THIS_TIME, outlook.NEEDS_RECHECK]),
                ("patient_stop", dict(kind="stop", scope="patient"), ends),
                ("unscoped_stop", dict(kind="stop"), recheck), ("code_without_system", dict(kind="stop", drug_code="690000002"), recheck),
                ("unknown_code", dict(kind="stop", drug_code="690000999"), recheck), ("position_out_of_range", dict(kind="stop", position=99), recheck),
                ("strength_change", dict(kind="strength_change", drug_code="690000002", code_system="mhlw_medicine"), recheck))
        for label, extra, expected in rows:
            with self.subTest(case=label):
                res = self.run_eval(self.marked, normal=self.normal, latest_events=[dict(ACCESS, **extra)])
                self.assertEqual([it["classification"] for it in res["items"]], expected)
                self.assertEqual(res["summary"]["packaging_plan"]["action"], "unset")
                self.assertTrue(all(it["next_addition_allowed"] is (it["classification"] == outlook.CANDIDATE) for it in res["items"]))
        departed = self.run_eval(self.second, latest_events=[dict(ACCESS, kind="stop", position=1)])
        self.assertEqual((departed["items"][1]["axes"]["packaging"]["action"], departed["items"][1]["reasons"]), ("unset", ["copack_member_departed"]))
        self.assertEqual(self.run_eval(self.second, history=None)["status"], "failed")
        res_bad = self.run_eval(rx_course(None, "2026-04-01", [regular_line("合成薬X", "690000020", unreadable_direction=True)]), zero_dispense_inputs=dict(prescriptions=None))
        self.assertEqual([it["classification"] for it in res_bad["items"]], [outlook.INSUFFICIENT_BASIS, outlook.INSUFFICIENT_BASIS])
        for flag in (dict(disabled=True), dict(recovery=True)):
            off = self.run_eval(self.marked, normal=self.normal, **flag)
            self.assertEqual((off["status"], off["disabled"], off["items"]), ("disabled", True, []))

    def care(self, position=1, starts_on="2026-04-01", **kw):
        return {"relation": "care_transfer", "position": position, "starts_on": starts_on, "timings": [],
                "confirmation": "confirmed", "evidence": "pharmacist", **kw}

    def moved(self, lines, changes, **kw):
        res = self.run_eval(rx_course(None, "2026-03-01", lines, medication_changes=changes), **kw)
        self.assertEqual(res["status"], "ok", res)
        return res

    def test_legacy_transfer_is_not_evidence(self):
        a, b = self.second["lines"]
        twins = [a, deepcopy(a)]
        events = (dict(position=1), dict(position=1, drug_name=b["drug_name"]), dict(drug_name=a["drug_name"]),
                  dict(drug_code=a["drug_code"], code_system="other"), dict(scope="patient"), dict(source_position=1),
                  dict(prescription_id=1, position=2))
        for draft in (self.marked, rx_course(None, "2026-03-01", twins)):
            kw = dict(normal=self.normal, history=[self.normal])
            plain = self.run_eval(draft, **kw)
            for extra in events:
                with self.subTest(event=extra, draft=draft["prescription_id"]):
                    self.assertEqual(self.run_eval(draft, latest_events=[dict(ACCESS, kind="transfer", **extra)], **kw), plain)
            for previous in ({"position": 2}, {"prescription_id": 1, "version": 1, "position": 2},
                             {"prescription_id": 9, "version": 1, "position": 2}):
                for confirmation in ("confirmed", "pending", "conflict"):
                    with self.subTest(previous=previous, confirmation=confirmation, draft=draft["prescription_id"]):
                        change = dict(relation="transfer", previous=previous, confirmation=confirmation)
                        self.assertEqual(self.run_eval({**draft, "medication_changes": [change]}, **kw), plain)

    def test_defective_care_transfer_never_reaches_other_lines(self):
        kw = dict(normal=self.normal)
        plain = self.run_eval(self.marked, **kw)
        for change in (self.care(confirmation="pending"), self.care(confirmation="conflict"), self.care(previous={"position": 2})):
            with self.subTest(change=change):
                res = self.run_eval({**self.marked, "medication_changes": [change]}, **kw)
                self.assertEqual(res["summary"]["packaging_plan"], plain["summary"]["packaging_plan"])
                self.assertEqual(res["items"][1], plain["items"][1])
                self.assertIn("medication_change_recheck", res["items"][0]["reasons"])
        for position in (99, None, 0):  # 今回の行を指していない指定は、どの薬にも反映しない。
            with self.subTest(position=position):
                self.assertEqual(self.run_eval({**self.marked, "medication_changes": [self.care(position)]}, **kw), plain)
        # 通常版に残った未確定の指定も、今回の包装の復元を止めない。
        normal = {**self.normal, "medication_changes": [self.care(confirmation="pending")]}
        self.assertEqual(self.run_eval(self.marked, normal=normal), plain)

    def test_multiple_care_transfers_on_one_line_are_held(self):
        a, b = self.second["lines"]
        for changes in ([self.care(), self.care()], [self.care(), self.care(starts_on="2026-05-01")]):
            for line_a in (a, {**a, "care_transfer_on": "2026-03-20"}):
                first, other = self.moved([line_a, b], changes)["items"]
                self.assertEqual((first.get("transfer_on"), first.get("transfer_evidence")), (None, None))
                self.assertIn("medication_change_recheck", first["reasons"])
                self.assertEqual((first["classification"], other["classification"]), (outlook.NEEDS_RECHECK, outlook.CANDIDATE))

    def test_care_transfer_marks_only_the_stated_line_and_keeps_packaging(self):
        lines = self.second["lines"]
        plain = self.moved(lines, [])
        res = self.moved(lines, [self.care()])
        first, other = res["items"]
        self.assertEqual((first["classification"], first["next_addition_allowed"], first["transfer_on"], first["drug_name"]),
                         (outlook.NEEDS_RECHECK, False, "2026-04-01", plain["items"][0]["drug_name"]))
        self.assertIn("care_transfer", first["reasons"])
        self.assertEqual((first["transfer_evidence"], "transfer_evidence" in other), ("pharmacist", False))
        self.assertEqual(first["axes"]["packaging"], plain["items"][0]["axes"]["packaging"])
        self.assertEqual(other, plain["items"][1])  # 同包の薬は変わらない。
        self.assertEqual(res["summary"]["packaging_plan"], plain["summary"]["packaging_plan"])
        twice = self.moved([lines[0], deepcopy(lines[0])], [self.care(2)])  # 同名の重複は指定した行だけ。
        self.assertEqual([it.get("transfer_on") for it in twice["items"]], [None, "2026-04-01"])

    def test_care_transfer_date_and_source_priority(self):
        a, b = self.second["lines"]
        carried = {**a, "care_transfer_on": "2026-03-20"}
        for changes, kw, expected in (
                ([], {}, "2026-03-20"), ([self.care()], {}, "2026-04-01"),
                ([], dict(next_issued_on="2026-03-19"), None), ([], dict(next_issued_on="2026-03-20"), "2026-03-20"),
                ([self.care()], dict(next_issued_on="2026-03-31"), None), ([self.care()], dict(next_issued_on="2026-04-02"), "2026-04-01")):
            with self.subTest(changes=changes, **kw):
                first, other = self.moved([carried, b], changes, **kw)["items"]
                self.assertEqual((first.get("transfer_on"), "care_transfer" in first["reasons"]), (expected, expected is not None))
                self.assertEqual(first["classification"], outlook.NEEDS_RECHECK if expected else outlook.CANDIDATE)
                self.assertEqual(other["classification"], outlook.CANDIDATE)
        bad = self.run_eval(self.second, next_issued_on="2026/04/01")
        self.assertEqual((bad["status"], bad["reason"]), ("failed", "invalid_next_issued_on"))

    def test_care_transfer_without_full_basis_is_not_presumed(self):
        lines = self.second["lines"]
        no_date = self.care()
        del no_date["starts_on"]
        for change in (no_date, self.care(starts_on="2026/04/01"), self.care(evidence="prescription"),
                       self.care(confirmation="pending"), self.care(role="continue"), self.care(ends_on="2026-04-30"),
                       self.care(timings=["morning"]), self.care(previous={"position": 1}),
                       *(self.care(timings=invalid) for invalid in (None, "", {}, False))):
            with self.subTest(change=change):
                first, other = self.moved(lines, [change])["items"]
                self.assertNotIn("transfer_on", first)
                self.assertNotIn("care_transfer", first["reasons"])
                self.assertIn("medication_change_recheck", first["reasons"])
                self.assertEqual((first["classification"], other["classification"]), (outlook.NEEDS_RECHECK, outlook.CANDIDATE))
                self.assertNotEqual(first["axes"]["packaging"]["action"], "unset")
        unread, _ = self.moved([{**lines[0], "care_transfer_on": "不明"}, lines[1]], [])["items"]
        self.assertEqual((unread.get("transfer_on"), "medication_change_recheck" in unread["reasons"]), (None, True))

    def test_care_transfer_keeps_period_packaging_and_recovery(self):
        draft = {**self.marked, "confirmed_period_saved": True}
        moved = {**draft, "medication_changes": [self.care()]}
        kw = dict(normal=self.normal, period_origins=[dict(origin="manual")] * 2, period_context=STAFF)
        plain, res = self.run_eval(draft, **kw), self.run_eval(moved, **kw)
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(res["summary"]["packaging_plan"], plain["summary"]["packaging_plan"])
        self.assertEqual(res["summary"]["period_guard"], plain["summary"]["period_guard"])
        for before, after in zip(plain["items"], res["items"], strict=True):
            self.assertEqual(after["axes"]["period_basis"], before["axes"]["period_basis"])
        off = self.run_eval(moved, recovery=True, **kw)
        self.assertEqual((off["status"], off["items"]), ("disabled", []))
        self.assertEqual(self.run_eval(moved, **kw), res)

    def test_carried_transfer_date_keeps_the_genuine_packaging_proof(self):
        def carried(rx, value):
            return {**rx, "lines": [{**rx["lines"][0], "care_transfer_on": value}, rx["lines"][1]]}
        plain = self.run_eval(self.marked, normal=self.normal)
        self.assertEqual(plain["summary"]["packaging_plan"]["action"], "restore")
        cases = (("2026-03-20", {}, "2026-03-20", []), ("2026-03-20", dict(next_issued_on="2026-03-19"), None, []),
                 ("不明", {}, None, ["medication_change_recheck"]), (None, {}, None, []))
        for value, kw, applied, extra in cases:
            for draft, normal in ((carried(self.marked, value), self.normal), (self.marked, carried(self.normal, value)),
                                  (carried(self.marked, value), carried(self.normal, value))):
                with self.subTest(value=value, on_draft=draft is not self.marked, on_normal=normal is not self.normal, **kw):
                    res = self.run_eval(draft, normal=normal, history=[normal], **kw)  # 入力が不変なことも確かめる。
                    self.assertEqual(res["summary"]["packaging_plan"], plain["summary"]["packaging_plan"])
                    first, other = res["items"]
                    self.assertEqual((other, first["axes"]["packaging"]), (plain["items"][1], plain["items"][0]["axes"]["packaging"]))
                    on_draft = draft is not self.marked
                    self.assertEqual(first.get("transfer_on"), applied if on_draft else None)
                    self.assertEqual("medication_change_recheck" in first["reasons"], on_draft and bool(extra))
        # 転院以外の明細の違いは、これまでどおり印の失効になる。
        for key, value in (("days", 14), ("unknown_key", "x")):
            changed = {**self.marked, "lines": [{**self.marked["lines"][0], key: value}, self.marked["lines"][1]]}
            for draft in (changed, carried(changed, "2026-03-20")):
                with self.subTest(changed=key):
                    plan = self.run_eval(draft, normal=self.normal)["summary"]["packaging_plan"]
                    self.assertEqual((plan["action"], plan["reasons"]), ("unset", ["onetime_expired"]))

    def test_explicit_stop_wins_over_care_transfer(self):
        a, b = self.second["lines"]
        for changes, kw in (([self.care()], dict(latest_events=[dict(ACCESS, kind="stop", position=1)])),
                            ([self.care(), dict(relation="stop", previous={"position": 1}, confirmation="confirmed")], {})):
            first = self.moved([a, b], changes, **kw)["items"][0]
            self.assertEqual((first["classification"], first.get("transfer_on")), (outlook.ENDS_THIS_TIME, None))
            self.assertNotIn("care_transfer", first["reasons"])

if __name__ == "__main__":
    unittest.main()
