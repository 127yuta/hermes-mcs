"""合成処方で、持続注射・混注の変更をまたいで古いPCA確認が残らないことを確認する。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from homecare_records import InvalidFields
from homecare_testkit import connect, first_staff, patient
import pharmacy_dispensing as dispensing
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
from rx_testkit import line


def _instruction(kind, number, **value):
    return {"kind": kind, "targets": [{"scope": "line", "number": number}], "origin": {"kind": "manual"},
            "status": "confirmed", "value": value}


def _concentration(amount):
    return {"numerator_amount": amount, "numerator_unit": "mg", "denominator_amount": "1", "denominator_unit": "mL"}


class TestPcaConfirmation(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = connect(Path(temp.name) / "pca.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        pid = patient(self.db, self.actor)["patient_id"]
        self.pca = _instruction("narcotic_pca", 1, narcotic_status="narcotic", route="continuous_sc",
                                applied_at="2026-12-20T09:00", device_kind="合成ポンプ",
                                basal_rate={"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
                                concentration=_concentration("10"), pca_status="enabled",
                                bolus={"amount": "0.5", "unit": "mL", "basis": "product"}, lockout_minutes=15,
                                delivery_form={"container": "tamper_evident_pump", "recipient": "patient_or_family",
                                               "tamper_evident_checked": True, "flow_lock_checked": True},
                                confirmation={"status": "confirmed", "evidence_version": "合成原本1",
                                              "evidence_date": "2026-12-19", "confirmed_by": self.actor})
        self.pca["ends_on"] = "2026-12-24"
        self.infusion = _instruction("continuous_infusion", 1, route="continuous_sc", concentration=_concentration("10"),
                                     rate={"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"})
        lines = [line(name, n, form="5", amount="1", unit="袋", route="continuous_sc",
                      total_quantity=1, total_unit="袋") for n, name in enumerate(["合成甲注", "合成乙注"], 1)]
        values = {"patient_id": pid, "issued_on": "2026-12-20", "institution": "合成病院", "lines": lines,
                  "instructions": [self.pca, self.infusion], "prep_groups": [], "mixes": []}
        digest = prescriptions.draft(self.db, values)["digest"]
        self.record = prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)
        self.rid = self.record["prescription_id"]

    def preview(self, *items):
        return prescriptions.draft(self.db, {"instructions": list(items)}, prescription_id=self.rid)

    def update(self, *items):
        digest = self.preview(*items)["digest"]
        self.record = prescriptions.update(self.db, self.rid, {"instructions": list(items)}, actor=self.actor,
                                           expected_version=self.record["version"], expected_digest=digest)

    def refused(self, *items):
        with self.assertRaises(InvalidFields) as error:
            self.preview(*items)
        self.assertEqual(error.exception.fields, ["instructions.1.reconfirm"])
        with self.assertRaises(InvalidFields) as write:
            prescriptions.update(self.db, self.rid, {"instructions": list(items)}, actor=self.actor,
                                 expected_version=self.record["version"], expected_digest="0" * 64)
        self.assertEqual(write.exception.fields, error.exception.fields)
        self.assertEqual(prescriptions.prescription(self.db, self.rid)["version"], self.record["version"])

    def test_incomplete_continuous_settings_cannot_authorize_dispensing(self):
        for status in ("enabled", "disabled"):
            for field in ("device_kind", "applied_at", "basal_rate", "concentration"):
                with self.subTest(status=status, missing=field):
                    old = deepcopy(self.pca)
                    value = old["value"]
                    if status == "disabled":
                        value.update(pca_status=status)
                        del value["bolus"], value["lockout_minutes"]
                    del value[field]
                    with self.assertRaises(InvalidFields) as error:
                        self.preview(old, self.infusion)
                    self.assertEqual(error.exception.fields, [f"instructions.1.{field}"])
                    # A sealed legacy record is still readable. A separate infusion is not a default.
                    self.assertFalse(instructions.is_narcotic_pca_confirmed(old))
                    self.assertEqual(dispensing._instruction_blockers({**self.record, "instructions": [old, self.infusion]}),
                                     [{"kind": "narcotic_pca", "reason": "narcotic_pca_unconfirmed",
                                       "targets": old["targets"]}])
                    self.assertEqual(value["confirmation"]["status"], "confirmed")
                    value["confirmation"] = {"status": "unconfirmed"}
                    self.assertEqual(self.preview(old)["instructions"], [old])

    def test_same_drug_new_concentration_or_removed_infusion_needs_new_evidence(self):
        self.refused(self.pca)
        self.infusion["value"]["concentration"] = _concentration("5")
        self.refused(self.pca, self.infusion)
        self.pca["value"]["confirmation"]["evidence_version"] = "合成原本2"
        self.update(self.pca, self.infusion)

    def test_new_injection_mix_requires_review(self):
        mixture = _instruction("injection_mix", 1, prep_mode="single_fill", bags=1,
                               components=[{"line_no": 1, "role": "active",
                                            "withdraw_volume": {"amount": "10", "unit": "mL",
                                                                "basis": "product", "meaning": "preparation"}}])
        self.refused(self.pca, self.infusion, mixture)

    def test_same_source_can_be_checked_after_saving_unconfirmed_instruction(self):
        self.pca["value"]["lockout_minutes"] = 20
        self.refused(self.pca, self.infusion)
        pending = deepcopy(self.pca)
        pending["value"]["confirmation"] = {"status": "unconfirmed"}
        self.update(pending, self.infusion)
        self.update(self.pca, self.infusion)
        self.assertEqual(self.record["instructions"][0]["value"]["confirmation"]["confirmed_by"], self.actor)

    def test_other_drug_and_later_course_do_not_invalidate_earlier_confirmation(self):
        other = deepcopy(self.infusion)
        other["targets"][0]["number"] = 2
        later = deepcopy(self.infusion)
        later["starts_on"] = "2026-12-25"
        later["value"]["concentration"] = _concentration("5")
        self.update(other, self.infusion, later, self.pca)
        self.assertEqual(self.record["instructions"][-1]["value"]["confirmation"]["status"], "confirmed")
