"""同じ薬の別の指示へ薬剤師確認が移らないことを、合成処方の登録・訂正と調剤で確かめる。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

import homecare_records as records
from homecare_records import InvalidFields
from homecare_testkit import REGISTRY, connect, first_staff, patient, staff
import pharmacy_dispensing as dispensing
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
from test_pharmacy_pca_confirmation import _concentration, _instruction


def _drug(rp, name="合成甲注"):
    return line(name, rp, form="5", unit="袋", route="continuous_sc", total_quantity=1, total_unit="袋")


def _pca(number, proof=None, *, scope="line", concentration="10"):
    item = _instruction("narcotic_pca", number, narcotic_status="narcotic", route="continuous_sc",
                        pca_status="enabled", concentration=_concentration(concentration), lockout_minutes=15,
                        bolus={"amount": "0.5", "unit": "mL", "basis": "product"},
                        delivery_form={"container": "tamper_evident_pump", "recipient": "patient_or_family",
                                       "tamper_evident_checked": True, "flow_lock_checked": True},
                        confirmation=proof or {"status": "unconfirmed"})
    item["targets"][0]["scope"] = scope
    return item


class TestPcaTransfer(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = connect(Path(folder.name) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        self.other = staff(self.db, self.actor)["staff_id"]
        self.proof = {"status": "confirmed", "evidence_date": "2026-12-19",
                      "evidence_version": "合成原本1", "confirmed_by": self.actor}

    def create(self, lines, *items):
        pid = patient(self.db, self.actor)["patient_id"]
        values = {"patient_id": pid, "issued_on": "2026-12-20", "institution": "合成病院",
                  "lines": lines, "prep_groups": [], "mixes": [], "instructions": list(items)}
        digest = prescriptions.draft(self.db, values)["digest"]
        return prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)

    def update(self, before, values, actor):
        rid = before["prescription_id"]
        digest = prescriptions.draft(self.db, values, prescription_id=rid)["digest"]
        return prescriptions.update(self.db, rid, values, actor=actor, expected_version=before["version"],
                                    expected_digest=digest)

    def require_review(self, before, values, index):
        rid = before["prescription_id"]
        with self.assertRaises(InvalidFields) as preview:
            prescriptions.draft(self.db, values, prescription_id=rid)
        with self.assertRaises(InvalidFields) as write:
            prescriptions.update(self.db, rid, values, actor=self.actor, expected_version=before["version"],
                                 expected_digest="0" * 64)
        self.assertEqual(preview.exception.fields, [f"instructions.{index}.reconfirm"])
        self.assertEqual(write.exception.fields, preview.exception.fields)
        self.assertEqual(prescriptions.prescription(self.db, rid), before)

    def test_only_the_pharmacist_can_check_the_pending_sibling_with_the_same_evidence(self):
        for scope, rps in (("line", (1, 2)), ("line", (1, 1)), ("rp", (1, 2))):
            with self.subTest(scope=scope, rps=rps):
                first, pending = _pca(1, self.proof, scope=scope), _pca(2, scope=scope)
                before = self.create([_drug(rp) for rp in rps], first, pending)
                rid = before["prescription_id"]
                order = dispensing.write(self.db, {"prescription": rid, "expected_version": before["version"]},
                                         "dispensing.create", SimpleNamespace(actor=self.actor))["record"]
                self.assertEqual(order["blocked_reasons"], [
                    {"kind": "narcotic_pca", "reason": "narcotic_pca_unconfirmed", "targets": pending["targets"]}])
                second = _pca(2, self.proof, scope=scope)
                # The result cannot depend on which submitted instruction is encountered first.
                for items, index in (([first, second], 2), ([second, first], 1), ([second], 1),
                                     ([_pca(1, scope=scope), second], 2)):
                    with self.assertRaises(InvalidFields) as error:
                        self.update(before, {"instructions": items}, self.other)
                    self.assertEqual(error.exception.fields, [f"instructions.{index}.confirmed_by"])
                saved = prescriptions.prescription(self.db, rid)
                self.assertEqual(saved, before)
                self.assertEqual(dispensing.for_prescription(self.db, saved)[0]["blocked_reasons"], order["blocked_reasons"])
                checked = self.update(saved, {"instructions": [first, second]}, self.actor)
                self.assertEqual(dispensing.for_prescription(self.db, checked)[0]["blocked_reasons"], [])
                retained = self.update(checked, {"instructions": [second, first]}, self.other)
                self.assertEqual(retained["instructions"], [second, first])

    def test_legacy_lines_without_rp_numbers_are_not_matched_by_inferred_rp(self):
        lines = [_drug(None), _drug(None)]
        first, second = _pca(1, self.proof), _pca(2, self.proof)
        before = {"lines": lines, "prep_groups": [], "mixes": [], "instructions": [first, _pca(2)]}
        pid = patient(self.db, self.actor)["patient_id"]
        items = instructions.clean(self.db, [first, second], pid, lines, [], [], before=before)
        prep = {"prep_groups": [], "mixes": [], "instructions": items}
        with self.assertRaises(InvalidFields) as error:
            instructions.check_confirmations(lines, prep, before=before, actor=self.other)
        self.assertEqual(error.exception.fields, ["instructions.2.confirmed_by"])
        instructions.check_confirmations(lines, prep, before=before, actor=self.actor)

    def test_reused_row_number_after_removal_insertion_or_regrouping_is_ambiguous(self):
        first = _pca(1, self.proof)
        before = self.create([_drug(1), _drug(2)], first, _pca(2))
        for lines in ([_drug(1)], [_drug(1), _drug(1)], [_drug(1), _drug(2), _drug(3)]):
            with self.subTest(rps=[row["rp_no"] for row in lines]):
                self.require_review(before, {"lines": lines, "prep_groups": [], "mixes": [], "instructions": [first]}, 1)
        held = self.update(before, {"lines": [_drug(1)], "prep_groups": [], "mixes": [],
                                    "instructions": [_pca(1)]}, self.other)
        checked = self.update(held, {"instructions": [first]}, self.actor)
        self.assertEqual(checked["instructions"], [first])

    def test_concentration_and_overlapping_infusion_cannot_be_exchanged_between_rows(self):
        def infusion(number, amount):
            return _instruction("continuous_infusion", number, route="continuous_sc", concentration=_concentration(amount),
                                rate={"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"})

        first, second = _pca(1, self.proof), _pca(2, self.proof)
        lines = [_drug(1), _drug(2)]
        before = self.create(lines, first, _pca(2, concentration="5"))
        self.require_review(before, {"instructions": [first, second]}, 2)
        before = self.create(lines, first, second, infusion(1, "10"), infusion(2, "5"))
        self.require_review(before, {"instructions": [first, second, infusion(1, "5"), infusion(2, "10")]}, 1)

    def test_swapping_identical_product_rows_in_a_mixture_requires_review(self):
        volume = {"amount": "1", "unit": "mL", "basis": "product", "meaning": "preparation"}
        mixture = _instruction("injection_mix", 1, prep_mode="admixture", bags=1, components=[
            {"line_no": 1, "role": "active", "withdraw_volume": volume},
            {"line_no": 2, "role": "additive", "withdraw_volume": volume}])
        mixture["targets"] = [{"scope": "rp", "number": 1}]
        pca = _pca(1, self.proof, scope="rp")
        before = self.create([_drug(1), _drug(1)], pca, mixture)
        for part in mixture["value"]["components"]:
            part["line_no"] = 3 - part["line_no"]
        self.require_review(before, {"instructions": [pca, mixture]}, 1)

    def test_a_new_target_needs_new_evidence_or_an_explicitly_saved_pending_order(self):
        first = _pca(1, self.proof)
        before = self.create([_drug(1), _drug(2)], first)
        self.require_review(before, {"instructions": [first, _pca(2, self.proof)]}, 2)
        other = staff(self.db, self.actor, "合成 薬剤師乙", codes=("pharmacy.pharmacist",))["staff_id"]
        second = _pca(2, dict(self.proof, confirmed_by=other))
        checked = self.update(before, {"instructions": [first, second]}, other)
        self.assertEqual(checked["instructions"], [first, second])

    def test_new_confirmation_rechecks_qualification_but_history_is_preserved(self):
        first = _pca(1, self.proof)
        before = self.create([_drug(1), _drug(2)], first, _pca(2))
        records.update(self.db, "staff", self.actor, {"qualifications": ["core.clerk"]},
                       expected_version=1, actor=self.actor, registry=REGISTRY)
        kept = self.update(before, {"instructions": before["instructions"], "note": "合成訂正"}, self.other)
        with self.assertRaises(InvalidFields) as error:
            prescriptions.draft(self.db, {"instructions": [first, _pca(2, self.proof)]},
                                prescription_id=kept["prescription_id"])
        self.assertEqual(error.exception.fields, ["instructions.2.confirmed_by"])

    def test_distinct_courses_can_move_but_copying_never_inherits_another_pharmacists_check(self):
        before = self.create([_drug(1), _drug(2, "合成乙注")], _pca(1, self.proof))
        values = {"lines": [_drug(1, "合成乙注"), _drug(2)], "prep_groups": [], "mixes": [],
                  "instructions": [_pca(2, self.proof)]}
        moved = self.update(before, values, self.other)
        self.assertEqual(moved["instructions"], values["instructions"])
        copied = dict(values, patient_id=moved["patient_id"], issued_on="2026-12-27",
                      copied_from=moved["prescription_id"])
        digest = prescriptions.draft(self.db, copied)["digest"]
        with self.assertRaises(InvalidFields) as error:
            prescriptions.create(self.db, copied, actor=self.other, expected_digest=digest)
        self.assertEqual(error.exception.fields, ["instructions.1.confirmed_by"])

    def test_processing_checks_also_belong_to_one_target(self):
        first = _instruction("processing", 1, method="crush", confirmation=self.proof)
        second = _instruction("processing", 2, method="crush", confirmation={"status": "unconfirmed"})
        before = self.create([line("合成甲錠", n, days=7) for n in (1, 2)], first, second)
        proposal = deepcopy(before["instructions"])
        proposal[1]["value"]["confirmation"] = self.proof
        with self.assertRaises(InvalidFields) as error:
            self.update(before, {"instructions": proposal}, self.other)
        self.assertEqual(error.exception.fields, ["instructions.2.confirmed_by"])
        saved = self.update(before, {"instructions": proposal}, self.actor)
        self.assertEqual(saved["instructions"], proposal)
