"""#1870 合成データのみで次回定期の見通し4区分と持ち越し禁止境界を検証する。"""
from copy import deepcopy
import unittest

import pharmacy_next_regular_outlook as outlook
import pharmacy_onetime_packaging as pack
from rx_testkit import line

STAFF = dict(actor=1, staff_id=1, active=True, pharmacist=True, read_only=False, resident=True,
             write_level="clinical_confirm", operation="create", generation=1, auto_used=False, state="ready")
ACCESS = dict(patient_id=7, authorized=True)

def grp(no, kind, timings, *positions):
    return dict(group_no=no, kind=kind, timings=list(timings), positions=list(positions), label="", note="")

def rx_course(pid, day, lines, groups=(), *, version=1, defaults_revision=2, **extra):
    return {**dict(patient_id=7, source_key=8, institution="合成医院", department="合成科", prescription_id=pid,
                   version=version, issued_on=day, prescription_kind="regular", voided_at=None, original_read=True,
                   authorized=True, content_changed=False, defaults_revision=defaults_revision, period_applicable=False,
                   original_specified=False, pharmacist_confirmation=False, crush_restricted=False, stopped=False,
                   lines=deepcopy(list(lines)), prep_groups=deepcopy(list(groups)), mixes=[], instructions=[]), **extra}

def regular_line(name, code, *, rp_no=1, day="2026-02-01", days=28, one_pack=False, **extra):
    return line(name, rp_no, drug_code=code, usage="１日２回朝夕食後　服用", code="1012040400000000",
                timings=["morning", "evening"], started_on=day, days=days, pack_exclusion="", one_pack=one_pack, **extra)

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
        for it in res["items"]:
            self.assertIsNone(it["axes"]["period_basis"]["generated_start_on"])
            self.assertIsNone(it["axes"]["period_basis"]["generated_end_on"])
            self.assertFalse(it["axes"]["approval_and_actuals"]["carry_over_allowed"])
            self.assertFalse(it["axes"]["approval_and_actuals"]["duplicated"])
        return res

    def test_onetime_evening_separate_paired_with_ordinary_change(self):
        res_ot = self.run_eval(self.marked, normal=self.normal, history=[self.normal])
        self.assertEqual((res_ot["status"], res_ot["summary"]["packaging_plan"]["action"]), ("ok", "restore"))
        self.assertEqual([it["classification"] for it in res_ot["items"]], [outlook.CANDIDATE, outlook.CANDIDATE])
        for it in res_ot["items"]:
            self.assertEqual((it["axes"]["packaging"]["action"], it["axes"]["packaging"]["reverts_to_previous"]), ("restore", True))
            self.assertEqual(it["axes"]["onetime_adjustment"]["kind"], "onetime_packaging")
        res_ord = self.run_eval(self.second, normal=self.normal, history=[self.normal])
        self.assertEqual(res_ord["summary"]["packaging_plan"]["action"], "carry")
        for it in res_ord["items"]:
            self.assertEqual((it["classification"], it["axes"]["packaging"]["action"], it["axes"]["packaging"]["reverts_to_previous"]),
                             (outlook.CANDIDATE, "carry", False))

    def test_eight_false_restoration_traps_all_return_unset(self):
        third = rx_course(3, "2026-03-01", [dict(r, started_on="2026-03-01") for r in self.second["lines"]],
                          self.second_groups, copied_from=2, copy_origin={"kind": "previous_do", "source_version": 1}, copy_row_ids=[1, 2])
        third["onetime"] = pack.mark(third, [2, 3], normal=self.marked)
        b_alt = dict(self.second["lines"][1], drug_name="合成薬B錠2mg", drug_code="690000099")
        b_meal = dict(self.second["lines"][1], rp_no=2, usage="１日２回朝夕食前　服用",
                      direction={**self.second["lines"][1]["direction"], "code": "1012010100000000"})
        cases = [
            ("consecutive", third, dict(normal=self.marked, history=[self.normal, self.marked])),
            ("late_defaults", self.marked, dict(normal=self.normal, history=[self.normal], latest_defaults_revision=3)),
            ("old_voided", self.marked, dict(normal=self.normal, history=[dict(self.normal, version=2, voided_at=10)])),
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

    def test_mixed_a_b_c_d_f_scenario(self):
        la = regular_line("合成薬A錠", "690000001", rp_no=1, day="2026-04-01", days=21, one_pack=True)
        lb = regular_line("合成薬B錠", "690000002", rp_no=2, day="2026-04-01", days=28)
        lc = regular_line("合成薬C錠", "690000003", rp_no=3, day="2026-04-01", days=5, role="temporary")
        ld = regular_line("合成薬D錠", "690000004", rp_no=4, day=None, days=28)
        lf = regular_line("合成薬F錠", "690000006", rp_no=5, day="2026-02-01", days=28, ended_on="2026-02-28", one_pack=True)
        src_f, prev_f = rx_course(10, "2026-02-01", [lf, lb]), rx_course(11, "2026-03-01", [lb])
        draft = rx_course(None, "2026-04-01", [la, lb, lc, ld], [grp(1, "one_pack", ["morning", "evening"], 1), grp(2, "separate", ["evening"], 2)])
        adj_a = {1: dict(kind="leftover", leftover_days=7, prescribed_days=28, dispensed_days=21, inquiry_result="反映済", confirmed_by=9, delivered_at="2026-04-01T10:00")}
        zd = dict(prescriptions=[src_f, prev_f], adjustments=[dict(
            ACCESS, source_prescription_id=10, source_prescription_version=1, source_position=1, prescription_id=11,
            prescription_version=1, adjustment_id=4, version=1, category="residual", outcome="not_dispensed", role="continue", scope="linked", cancelled_at=None)],
            decisions=[], confirmations=[], inquiries=[])
        origins = [dict(origin="manual"), dict(origin="manual"), dict(origin="manual"), dict(origin="cleared")]
        res = self.run_eval(draft, previous=prev_f, period_origins=origins, period_context=STAFF, period_checked=False, line_adjustments=adj_a, zero_dispense_inputs=zd)
        by_name = {it["drug_name"]: it for it in res["items"]}
        self.assertEqual((by_name["合成薬A錠"]["classification"], by_name["合成薬A錠"]["axes"]["packaging"]["action"], by_name["合成薬A錠"]["axes"]["packaging"]["scope"]),
                         (outlook.CANDIDATE, "carry", "packaging_only"))
        self.assertEqual(by_name["合成薬A錠"]["axes"]["onetime_adjustment"]["prohibited_carryovers"], ["days", "leftover_adjustment", "quantity", "reduction"])
        self.assertEqual(by_name["合成薬A錠"]["axes"]["approval_and_actuals"]["blocked_items"], ["actuals", "approval", "inquiry_result", "reduction"])
        self.assertEqual((by_name["合成薬B錠"]["classification"], by_name["合成薬B錠"]["axes"]["packaging"]["action"], by_name["合成薬B錠"]["axes"]["packaging"]["reverts_to_previous"]),
                         (outlook.CANDIDATE, "carry", False))
        self.assertEqual((by_name["合成薬C錠"]["classification"], by_name["合成薬C錠"]["next_addition_allowed"]), (outlook.ENDS_THIS_TIME, False))
        self.assertEqual((by_name["合成薬D錠"]["classification"], by_name["合成薬D錠"]["axes"]["period_basis"]["status"], res["summary"]["period_guard"]["can_confirm"]),
                         (outlook.NEEDS_RECHECK, "unconfirmed", False))
        self.assertEqual((by_name["合成薬F錠"]["classification"], by_name["合成薬F錠"]["confirmation_only"], by_name["合成薬F錠"]["next_addition_allowed"]),
                         (outlook.NEEDS_RECHECK, True, False))
        self.assertEqual(res["summary"]["next_additions_from_temporary_or_zero_dispense"], 0)

    def test_period_candidate_and_confirm_checkbox_guard(self):
        draft = rx_course(None, "2026-04-01", [regular_line("合成薬D錠", "690000004", rp_no=1, day="2026-04-01", days=28)])
        unchecked = self.run_eval(draft, period_origins=[dict(origin="auto")], period_context=STAFF, period_checked=False)
        self.assertEqual((unchecked["items"][0]["classification"], unchecked["summary"]["period_guard"]["initial_checked"],
                          unchecked["items"][0]["axes"]["period_basis"]["has_start_candidate"]), (outlook.NEEDS_RECHECK, False, True))
        clerk = self.run_eval(draft, period_origins=[dict(origin="auto")], period_context={**STAFF, "pharmacist": False}, period_checked=True)
        self.assertEqual((clerk["items"][0]["classification"], clerk["summary"]["period_guard"]["can_confirm"]), (outlook.NEEDS_RECHECK, False))
        checked = self.run_eval(draft, period_origins=[dict(origin="auto")], period_context=STAFF, period_checked=True)
        self.assertEqual((checked["items"][0]["classification"], checked["summary"]["period_guard"]["verb"]), (outlook.CANDIDATE, "register_and_confirm"))

    def test_crush_narcotic_prohibited_and_no_duplication(self):
        lc = regular_line("合成粉砕薬", "690000010", rp_no=1, day="2026-04-01", days=14, crush_feasible=True)
        ln = regular_line("合成麻薬注", "690000011", rp_no=2, day="2026-04-01", days=7, route="continuous_sc",
                          concentration="10mg/mL", rate="0.5mL/h", device="pca_pump", rescue="0.5mL")
        orders = [
            dict(kind="processing", status="confirmed", targets=[dict(scope="line", number=1)], origin=dict(kind="manual"),
                 value=dict(method="crush", confirmation=dict(status="confirmed", confirmed_by=1))),
            dict(kind="narcotic_pca", status="confirmed", targets=[dict(scope="line", number=2)], origin=dict(kind="manual"),
                 value=dict(route="continuous_sc", confirmation=dict(status="confirmed", confirmed_by=1))),
        ]
        res = self.run_eval(rx_course(None, "2026-04-01", [lc, ln], instructions=orders))
        p_crush, p_narc = res["items"]
        self.assertEqual((p_crush["classification"], p_narc["classification"]), (outlook.NEEDS_RECHECK, outlook.NEEDS_RECHECK))
        self.assertIn("crush_feasibility", p_crush["axes"]["approval_and_actuals"]["prohibited_carryovers"])
        self.assertEqual(p_narc["axes"]["approval_and_actuals"]["prohibited_carryovers"],
                         ["narcotic_concentration", "narcotic_device", "narcotic_rate", "narcotic_rescue"])
        for secret in ("10mg/mL", "0.5mL/h", "pca_pump", "confirmed_by"):
            self.assertNotIn(secret, repr(res))

    def test_latest_reconciliation_insufficient_basis_and_disabled_flag(self):
        res_stop = self.run_eval(self.second, latest_events=[dict(ACCESS, event_id=1, version=1, kind="stop", position=1)])
        self.assertEqual((res_stop["items"][0]["classification"], res_stop["items"][1]["axes"]["packaging"]["action"]), (outlook.ENDS_THIS_TIME, "unset"))
        res_tr = self.run_eval(self.second, latest_events=[dict(ACCESS, kind="transfer", scope="patient")])
        self.assertEqual([it["classification"] for it in res_tr["items"]], [outlook.ENDS_THIS_TIME, outlook.ENDS_THIS_TIME])
        res_sc = self.run_eval(self.second, latest_events=[dict(ACCESS, kind="strength_change", drug_code="690000002", code_system="mhlw_medicine")])
        self.assertEqual((res_sc["items"][1]["classification"], res_sc["items"][1]["axes"]["packaging"]["action"]), (outlook.NEEDS_RECHECK, "unset"))
        res_bad = self.run_eval(rx_course(None, "2026-04-01", [regular_line("合成薬X", "690000020", unreadable_direction=True)]),
                                zero_dispense_inputs=dict(prescriptions=None))
        self.assertEqual([it["classification"] for it in res_bad["items"]], [outlook.INSUFFICIENT_BASIS, outlook.INSUFFICIENT_BASIS])
        for flag in (dict(disabled=True), dict(recovery=True)):
            off = self.run_eval(self.marked, normal=self.normal, **flag)
            self.assertEqual((off["status"], off["disabled"], off["items"]), ("disabled", True, []))

if __name__ == "__main__":
    unittest.main()
