"""非交付の元版と今回の案の照合。完全合成の明細・判断と一時DBだけを使う。"""
from copy import deepcopy
from unittest import TestCase

import pharmacy_entry_preview as evidence
import pharmacy_next_regular_outlook as outlook
from test_pharmacy_medication_changes import _item, _ref
from test_pharmacy_zero_dispense_followups import A, ACCESS, B, REF, decision, paper


class DraftEvidence(TestCase):
    def setUp(self):
        self.source = paper(31, 1, A, B, version=3,
                            prep_groups=[dict(kind="one_pack", group_no=1, positions=[1, 2], timings=[])])
        self.previous = paper(32, 11, B)
        self.current = paper(35, 25, B)
        self.adjustment = dict(ACCESS, **REF, prescription_id=32, prescription_version=1, adjustment_id=4,
                               version=2, category="residual", outcome="not_dispensed", role="continue",
                               scope="linked", cancelled_at=None)
        self.inputs = dict(prescriptions=[self.source, self.previous, self.current], adjustments=[self.adjustment],
                           decisions=[], confirmations=[], inquiries=[])

    def project(self, draft=None, **changes):
        draft = draft or self.current
        inputs = {**self.inputs, **changes}
        before = deepcopy((draft, inputs))
        result = outlook.evaluate(draft, zero_dispense_inputs=inputs)
        self.assertEqual((draft, inputs), before)
        self.assertEqual(result["summary"]["generated_future_dates"], 0)
        self.assertEqual(result["summary"]["next_additions_from_temporary_or_zero_dispense"], 0)
        return result

    def test_reference_never_moves_from_another_paper_at_the_same_position(self):
        peer = paper(36, 25, A)
        papers = [*self.inputs["prescriptions"], peer]
        resume = decision("resume", prescription_id=36, position=1)
        for history in (papers, list(reversed(papers))):
            result = self.project(prescriptions=history, decisions=[resume])
            self.assertEqual(result["summary"]["zero_dispense_status"], "ok")
            only_b, = result["items"]
            self.assertEqual(only_b["drug_name"], B["drug_name"])
            self.assertIsNone(only_b["basis"]["zero_dispense_ref"])
        restored = self.project(prescriptions=[*papers, dict(peer, version=2, voided_at=10)])
        self.assertTrue(restored["items"][1]["confirmation_only"])

    def test_draft_supersedes_saved_lines_and_changes_without_storing_the_temporary_id(self):
        original = self.project()["items"]
        self.assertEqual([x["drug_name"] for x in original], [B["drug_name"], A["drug_name"]])
        for key in (35, None):
            for pos in (1, 2):
                rows = [A, B] if pos == 1 else [B, A]
                change = _item("resume", start="2026-12-25", position=pos, role="continue", previous=_ref(self.source))
                draft = paper(key, 25, *rows, medication_changes=[change])
                data = self.inputs if key else dict(self.inputs, prescriptions=self.inputs["prescriptions"][:2])
                result = self.project(draft, **data)
                self.assertEqual(len(result["items"]), 2)
                ref = result["items"][pos - 1]["basis"]["zero_dispense_ref"]
                self.assertEqual((ref["source_prescription_version"], ref["source_position"], ref["group_numbers"]),
                                 (3, 1, [1]))
                self.assertIsNone(result["items"][2 - pos]["basis"]["zero_dispense_ref"])
                if key is None:
                    review = evidence.evaluate_zero_dispense(draft, data)
                    self.assertNotIn("current_id", review)
                    self.assertNotIn("prescription_id", ref)
                    self.assertEqual(review["issue_versions"], [])
                for field in ("days", "started_on", "dosage", "quantity"):
                    self.assertNotIn(field, ref)
        self.assertEqual(self.project()["items"], original)

    def test_unread_missing_or_conflicting_evidence_never_means_zero_results(self):
        changes = [dict(self.inputs, adjustments=[dict(self.adjustment, inquiry_id=9, inquiry_version=1)]),
                   dict(self.inputs, prescriptions=[*self.inputs["prescriptions"], dict(self.current, lines=[A])]),
                   dict(self.inputs, prescriptions=[*self.inputs["prescriptions"], dict(self.current, version=2)])]
        for field in self.inputs:
            omitted = {k: v for k, v in self.inputs.items() if k != field}
            if field == "inquiries":
                self.assertEqual(self.project(), outlook.evaluate(self.current, zero_dispense_inputs=omitted))
                omitted["adjustments"] = [dict(self.adjustment, inquiry_id=9, inquiry_version=1)]
            changes.extend((omitted, dict(self.inputs, **{field: None})))
        for inputs in changes:
            with self.subTest(keys=list(inputs)):
                result = outlook.evaluate(self.current, zero_dispense_inputs=inputs)
                self.assertEqual(result["summary"]["zero_dispense_status"], "failed")
                self.assertEqual(result["items"][0], outlook.evaluate(self.current)["items"][0])
                self.assertIn("zero_dispense_failed", result["items"][1]["reasons"])

    def test_ambiguous_products_and_superseded_decisions_never_restore_packaging(self):
        for other in (dict(A, drug_code=None), dict(A, drug_code="690000099"), dict(A, drug_name="合成薬A 別規格")):
            draft = paper(35, 25, other)
            result = self.project(draft, decisions=[decision("resume", position=1)])
            self.assertIsNone(result["items"][0]["basis"]["zero_dispense_ref"])
            self.assertEqual(result["items"][1]["classification"], outlook.INSUFFICIENT_BASIS)
        stale = decision("resume", prescription_version=2, position=1)
        self.assertIsNone(self.project(paper(35, 25, A), decisions=[stale])["items"][0]["basis"]["zero_dispense_ref"])
        draft = paper(35, 25, B, current_version=1, medication_changes=[])
        self.assertTrue(self.project(draft, decisions=[decision("stop")])["items"][1]["confirmation_only"])

    def test_revisions_bind_the_draft_day_read_state_and_original_editions(self):
        def revision(draft, **changes):
            return evidence.evaluate_zero_dispense(draft, {**self.inputs, **changes})["revision"]

        initial = revision(self.current)
        self.assertEqual(initial, revision(self.current, prescriptions=list(reversed(self.inputs["prescriptions"]))))
        for changed in (paper(35, 26, B), paper(35, 25, B, original_read=False), paper(35, 25, B, department="他科"),
                        paper(35, 25, B, A), paper(35, 25, B, B)):
            self.assertNotEqual(revision(changed), initial)
        self.assertNotEqual(initial, revision(self.current, adjustments=[dict(self.adjustment, version=3)]))
        self.assertNotEqual(initial, revision(self.current, prescriptions=[*self.inputs["prescriptions"], paper(36, 25, B)]))

    def test_only_a_fully_bound_stop_closes_the_missing_source(self):
        for ref in ({"source_position": 1}, dict(REF, source_prescription_version=2),
                    dict(REF, source_prescription_id=36), REF):
            result = outlook.evaluate(self.current, zero_dispense_inputs=self.inputs,
                                      latest_events=[dict(ACCESS, kind="stop", **ref)])
            self.assertEqual("latest_stop" in result["items"][1]["reasons"], ref == REF)

    def test_unrelated_patient_and_hidden_prescriptions_cannot_supply_a_reference(self):
        for extra in ({"patient_id": 77}, {"authorized": False}):
            hidden = paper(36, 25, A, **extra)
            data = dict(self.inputs, prescriptions=[*self.inputs["prescriptions"], hidden])
            self.assertEqual(self.project(**data), self.project())
        unread = evidence.evaluate_zero_dispense(dict(self.current, original_read=False), self.inputs)
        self.assertFalse(unread["candidates"])
        self.assertEqual(unread["unresolved"][0]["reason"], "unreadable")

    def test_period_only_conflict_preserves_packing_and_the_other_drug(self):
        lines = [dict(row, days=28, started_on="2026-12-25", ended_on="2027-01-21",
                      confirmed_period_saved=True, timings=["morning"]) for row in (A, B)]
        group = dict(group_no=1, positions=[1, 2], timings=["morning"], kind="one_pack")
        for groups in ([], [group]):
            draft = paper(35, 25, *lines, prep_groups=groups)
            original = outlook.evaluate(draft)["items"]
            changes = {1: dict(kind="leftover", period_reasons=["period_conflict"], revision="v2")}
            affected, other = outlook.evaluate(draft, line_adjustments=changes)["items"]
            self.assertEqual(other, original[1])
            self.assertEqual(affected["axes"]["packaging"]["action"], "carry")
            self.assertEqual(affected["axes"]["period_basis"]["status"], "insufficient")
            self.assertFalse(affected["axes"]["period_basis"]["confirmed"])
            self.assertIn("quantity", affected["axes"]["onetime_adjustment"]["prohibited_carryovers"])
            self.assertEqual(affected["basis"]["adjustment_revision"], "v2")
            self.assertEqual(draft["lines"][0]["days"], 28)

    def test_a_delivery_conflict_only_withholds_the_affected_pack(self):
        group = dict(group_no=1, positions=[1, 2], timings=["morning"], kind="one_pack")
        for groups in ([], [group]):
            draft = paper(35, 25, dict(A, timings=["morning"]), dict(B, timings=["morning"]), prep_groups=groups)
            before = outlook.evaluate(draft)["items"]
            changes = {1: dict(period_reasons=["delivery_conflict"], revision="conflict")}
            a, b = outlook.evaluate(draft, line_adjustments=changes)["items"]
            self.assertEqual(a["axes"]["packaging"]["action"], "unset")
            self.assertIn("delivery_conflict", a["reasons"])
            if groups:
                self.assertEqual(b["axes"]["packaging"]["action"], "unset")
                self.assertIn("copack_delivery_conflict", b["reasons"])
                self.assertEqual(b["axes"]["period_basis"], before[1]["axes"]["period_basis"])
            else:
                self.assertEqual(b, before[1])
            changes[1]["period_reasons"] = ["delivery_missing"]
            a, b = outlook.evaluate(draft, line_adjustments=changes)["items"]
            self.assertEqual(a["axes"]["packaging"]["action"], "carry")
            self.assertEqual(b, before[1])

    def test_a_single_slot_never_ends_the_drug(self):
        lines = [dict(A, timings=["morning", "evening"]), B]
        change = _item("stop", previous={"position": 1}, timings=["morning"], start="2026-12-25")
        draft = paper(35, 25, *lines, medication_changes=[change])
        changed, other = outlook.evaluate(draft)["items"]
        self.assertEqual(changed["classification"], outlook.NEEDS_RECHECK)
        self.assertIn("medication_change_recheck", changed["reasons"])
        self.assertEqual(other, outlook.evaluate(paper(35, 25, *lines))["items"][1])

    def test_reuse_is_limited_to_the_same_draft_and_intact_result(self):
        # 発行日に効いていない指示は元の行と結び付けない（保存済みの照合と同じ条件）。
        change = _item("resume", start="2026-12-25", position=2, role="continue", previous=_ref(self.source))
        draft = paper(None, 25, B, A, medication_changes=[change])
        review = evidence.evaluate_zero_dispense(draft, dict(self.inputs, prescriptions=[self.source, self.previous]))
        result = outlook.evaluate(draft, zero_dispense_review=review)
        self.assertIsNotNone(result["items"][1]["basis"]["zero_dispense_ref"])
        for changed in (dict(draft, lines=[A, B]), dict(draft, issued_on="2026-12-26"),
                        dict(draft, patient_id=8), dict(draft, original_read=False), dict(draft, source_key=9)):
            failed = outlook.evaluate(changed, zero_dispense_review=review)
            self.assertEqual(failed["summary"]["zero_dispense_status"], "failed")
            self.assertFalse(any(row["basis"].get("zero_dispense_ref") for row in failed["items"]))
        review["references"][0]["position"] = 1
        self.assertEqual(evidence.checked_zero_dispense(draft, review)["status"], "failed")
        pending = evidence.evaluate_zero_dispense(self.current, self.inputs)
        other = outlook.evaluate(dict(self.current, patient_id=8), zero_dispense_review=pending)
        self.assertNotIn(A["drug_name"], str(other))

    def test_late_void_of_the_only_peer_reopens_the_missing_drug(self):
        peer = paper(36, 25, A)
        data = dict(self.inputs, prescriptions=[*self.inputs["prescriptions"], peer],
                    decisions=[decision("resume", prescription_id=36, position=1)])
        cancel = dict(ACCESS, kind="void", prescription_id=36, event_id=5, version=1)
        unvoid = dict(cancel, version=2, cancelled_at=123)
        before = deepcopy(data)
        for events, expected in (([cancel], 2), ([unvoid, cancel], 1), ([cancel, unvoid], 1)):
            result = outlook.evaluate(self.current, zero_dispense_inputs=data, latest_events=events)
            self.assertEqual(len(result["items"]), expected)
            if expected == 2:
                self.assertEqual(result["items"][1]["drug_name"], A["drug_name"])
                self.assertTrue(result["items"][1]["confirmation_only"])
        saved = evidence.evaluate_zero_dispense(self.current, data)
        after = outlook.evaluate(self.current, zero_dispense_review=saved, latest_events=[cancel])
        self.assertEqual(after["summary"]["zero_dispense_status"], "failed")
        self.assertEqual(before, data)
