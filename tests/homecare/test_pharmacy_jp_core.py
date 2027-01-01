"""合成台帳で処方の版、薬別の交付実績、JP Core の不足項目を確認する。"""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from homecare_testkit import connect, staff_and_patient
from pharmacy_jp_core import project
import pharmacy_jp_core_validation as validation
import pharmacy_prescriptions as prescriptions
import pharmacy_usage_master as master
from rx_testkit import line

_AUTHORED = "2026-12-19T08:00:00+09:00"


def _drug(n=1, rp=1, form="1", **fields):
    code = {"1": "1011000400000000", "2": "1050110000000000", "3": "2K50110000000000"}[form]
    return line(f"合成薬{n}", rp, form=form, code_system="yj", drug_code=f"9999999F{n:04}",
                code=code, usage=master.get(code)["name"], **fields)


class Projection(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = connect(Path(folder.name) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = staff_and_patient(self.db)
        self.key = self.create(_drug(days=3, amount="0.1"))
        self.delivery = dict(patient_id=self.patient, prescription_id=self.key, version=1, position=1,
                             handed_over="2026-12-20", quantity=0.2, unit="錠")

    def create(self, *lines, mixes=()):
        values = dict(patient_id=self.patient, issued_on="2026-12-19", lines=list(lines), prep_groups=[], mixes=list(mixes))
        with patch("pharmacy_rx_products._lookup", return_value={}):
            return prescriptions.create(self.db, values, actor=self.actor)["prescription_id"]

    def read(self, **kwargs):
        args = dict(patient_id=self.patient, prescription_id=self.key, expected_version=1, allowed=None,
                    authored_on=_AUTHORED, deliveries=[self.delivery])
        return project(self.db, **(args | kwargs))

    def test_independent_resources_do_not_change_inputs_or_ledger(self):
        before = deepcopy(self.delivery)
        count = self.db.total_changes
        result = self.read()
        self.assertEqual(result["rejected"], [])
        request, = result["requests"]
        dispense, = result["dispenses"]
        self.assertEqual((request["status"], request["intent"], request["authoredOn"]), ("active", "order", _AUTHORED))
        self.assertEqual(request["subject"]["reference"], f"Patient/{self.patient}")
        self.assertEqual(request["dispenseRequest"]["quantity"]["value"], 0.3)
        self.assertEqual(request["medicationCodeableConcept"]["coding"][0]["code"], "9999999F0001")
        self.assertEqual(dispense["status"], "completed")
        self.assertEqual(dispense["whenHandedOver"], "2026-12-20")
        self.assertEqual(dispense["quantity"]["value"], 0.2)
        self.assertEqual(dispense["quantity"]["code"], "TAB")
        self.assertEqual(dispense["dosageInstruction"][0]["timing"]["code"]["coding"][0]["code"], "1011000400000000")
        request["identifier"].clear()
        self.assertEqual(len(dispense["identifier"]), 2)
        self.assertEqual(self.db.total_changes, count)
        self.assertEqual(self.delivery, before)
        self.assertFalse(self.db.in_transaction)

    def test_rp_order_and_amount_basis(self):
        key = self.create(_drug(days=3), _drug(2, days=3), _drug(3, 2, "2", times=4, amount="2"),
                          _drug(4, 3, "3", amount="2", unit="本"))
        result = self.read(prescription_id=key, deliveries=())
        rows = result["requests"]
        self.assertEqual([[i["value"] for i in row["identifier"]] for row in rows],
                         [["1", "1"], ["1", "2"], ["2", "1"], ["3", "1"]])
        self.assertEqual([r["dispenseRequest"]["quantity"]["value"] for r in rows], [3, 3, 8, 2])
        self.assertTrue(rows[2]["dosageInstruction"][0]["asNeededBoolean"])
        self.assertEqual(result["dispenses"], [])
        self.assertEqual(len(result["rejected"]), 4)

    def test_saved_directions_preserve_amounts_without_inferring_delivery(self):
        key = self.create(_drug(days=5, amount="1.5", single="3/2", unit="ｇ"),
                          _drug(2, 2, "2", times=4, amount="2", unit="カプセル"),
                          _drug(3, 3, "3", amount="30", unit="ｍＬ"))
        actual = [dict(self.delivery, prescription_id=key, position=n, quantity=n, unit=unit)
                  for n, unit in enumerate(("包", "カプセル", "瓶"), 1)]
        with patch.object(validation, "validate", wraps=validation.validate) as check:
            result = self.read(prescription_id=key, deliveries=actual)
            self.assertEqual(check.call_count, 6)
        self.assertEqual(result["rejected"], [])
        oral, prn, topical = result["requests"]
        self.assertEqual([r["quantity"]["code"] for r in result["dispenses"]], ["PCK", "CAP", "BTL"])
        self.assertEqual([r["quantity"]["value"] for r in result["dispenses"]], [1, 2, 3])
        for row in result["dispenses"]:
            self.assertNotIn("daysSupply", row)
            self.assertNotIn("doseAndRate", row["dosageInstruction"][0])
        daily = oral["dosageInstruction"][0]
        rate, = daily["doseAndRate"]
        self.assertEqual(rate["doseQuantity"]["value"], 1.5)
        self.assertEqual(rate["rateRatio"]["numerator"]["code"], "G")
        day = {"value": 1, "unit": "日", "code": "d", "system": "http://unitsofmeasure.org"}
        self.assertEqual(rate["rateRatio"]["denominator"], day)
        self.assertEqual(daily["extension"][0]["valueDuration"], dict(day, value=5))
        self.assertEqual(oral["dispenseRequest"]["expectedSupplyDuration"], dict(day, value=5))
        self.assertEqual(oral["dispenseRequest"]["quantity"]["value"], 7.5)
        self.assertEqual(prn["dosageInstruction"][0]["doseAndRate"][0]["doseQuantity"]["value"], 2)
        self.assertEqual(prn["dispenseRequest"]["extension"][0]["valueInteger"], 4)
        self.assertEqual(prn["dispenseRequest"]["quantity"]["value"], 8)
        self.assertNotIn("doseAndRate", topical["dosageInstruction"][0])
        self.assertEqual(topical["dispenseRequest"]["quantity"]["code"], "ML")
        self.assertEqual(topical["dispenseRequest"]["quantity"]["value"], 30)

    def test_validator_paths_block_only_the_invalid_resource(self):
        for index in (0, 1):
            errors = [[], []]
            errors[index] = ["identifier.value", "quantity.code"]
            with patch.object(validation, "validate", side_effect=errors):
                result = self.read()
            self.assertEqual(len(result["requests"]), index)
            self.assertEqual(len(result["dispenses"]), 1 - index)
            self.assertEqual(result["rejected"], [{"position": 1, "kind": ("MedicationRequest", "MedicationDispense")[index],
                                                   "missing": errors[index]}])

    def test_merit9_preserves_recorded_unit_and_strength(self):
        for unit, code in (("mg", "MG"), ("ｍｇ", "MG"), ("μｇ", "MCG"), ("mL", "ML"), ("包", "PCK"),
                           ("枚", "SHT"), ("瓶", "BTL"), ("袋", "BAG"), ("回", "TIME"), ("回分", "DOSE")):
            with self.subTest(unit=unit):
                key = self.create(_drug(days=2, amount="2", unit=unit, potency="1") |
                                  {"code_system": "general_name", "drug_code": "9999999F1ZZZ"})
                result = self.read(prescription_id=key, deliveries=[dict(self.delivery, prescription_id=key,
                                                                         unit=unit, quantity=Decimal("0.2"))])
                self.assertEqual(result["rejected"], [])
                request, = result["requests"]
                self.assertEqual(request["dispenseRequest"]["quantity"]["code"], code)
                self.assertEqual(request["dispenseRequest"]["quantity"]["value"], 4)
                self.assertEqual(request["dosageInstruction"][0]["doseAndRate"][0]["type"]["coding"], [{
                    "system": "http://jpfhir.jp/fhir/core/mhlw/CodeSystem/MedicationIngredientStrengthStrengthType",
                    "code": "1",
                }])
                self.assertEqual(result["dispenses"][0]["quantity"]["code"], code)
                self.assertEqual(result["dispenses"][0]["quantity"]["value"], 0.2)

    def test_ingredient_strength_never_becomes_dispense_quantity(self):
        for form, fields in (("1", {"days": 5}), ("2", {"times": 4}), ("3", {})):
            with self.subTest(form=form):
                key = self.create(_drug(form=form, unit="g", amount="0.2", potency="2", **fields))
                item = dict(self.delivery, prescription_id=key, unit="g", quantity=3)
                result = self.read(prescription_id=key, deliveries=[item])
                self.assertEqual(result["requests"], [])
                self.assertEqual(result["rejected"], [{"position": 1, "kind": "MedicationRequest",
                                                       "missing": ["dispenseRequest.quantity"]}])
                self.assertEqual(result["dispenses"][0]["quantity"]["value"], 3)
                without = self.read(prescription_id=key, deliveries=[])
                self.assertFalse(without["requests"] or without["dispenses"])

    def test_no_simplification_of_mixtures_or_special_directions(self):
        keys = [self.create(_drug(days=3, mix_no=1), _drug(2, days=3, mix_no=1),
                            mixes=[{"mix_no": 1, "rp_no": 1, "ratio_text": "1:2"}]),
                self.create(_drug(days=3, interval_days=2)),
                self.create(_drug(days=3, supplements=[{"kind": "1", "text": "漸減"}])),
                self.create(_drug(days=3, mixing=True))]
        for key in keys:
            result = self.read(prescription_id=key, deliveries=[dict(self.delivery, prescription_id=key)])
            self.assertFalse(result["requests"] or result["dispenses"])
            self.assertTrue(result["rejected"])

    def test_confirmed_course_boundaries_are_not_lost_but_transfer_alone_is_supported(self):
        temporary = dict(relation="none", role="temporary", position=1, starts_on="2026-12-20", ends_on="2026-12-21",
                         confirmation="confirmed", evidence="prescription")
        transfer = dict(relation="care_transfer", position=1, starts_on="2026-12-20",
                        confirmation="confirmed", evidence="pharmacist")
        for change, expected in ((temporary, 0), (transfer, 1)):
            with self.subTest(relation=change["relation"]):
                values = dict(patient_id=self.patient, issued_on="2026-12-19", lines=[_drug(days=3, amount="0.1")],
                              prep_groups=[], mixes=[], medication_changes=[change])
                with patch("pharmacy_rx_products._lookup", return_value={}):
                    digest = prescriptions.draft(self.db, values)["digest"]
                    key = prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)["prescription_id"]
                delivery = dict(self.delivery, prescription_id=key)
                result = self.read(prescription_id=key, deliveries=[delivery])
                self.assertEqual(len(result["requests"]), expected)
                self.assertEqual(len(result["dispenses"]), expected)
                self.assertEqual({r["kind"] for r in result["rejected"]},
                                 set() if expected else {"MedicationRequest", "MedicationDispense"})

    def test_broken_snapshot_never_exposes_contents(self):
        rx = prescriptions.prescription(self.db, self.key, positions=True, include_instruction_state=True)
        for field in ("copy_origin", "supplements", "dosage"):
            broken = deepcopy(rx)
            if field == "copy_origin":
                broken[field] = None
            elif field == "supplements":
                broken["lines"][0]["direction"][field] = "合成破損"
            else:
                broken["lines"][0][field] = ["合成破損"]
            with patch.object(prescriptions, "prescription", return_value=broken):
                result = self.read()
            self.assertFalse(result["requests"] or result["dispenses"])
            self.assertNotIn("合成", str(result["rejected"]))

    def test_submicrosecond_order_across_offsets(self):
        authored = "2026-12-19T08:00:00.12345678+09:00"
        for fraction, valid in (("12345677", False), ("1234567800", True), ("123456781", True)):
            handed = "2026-12-18T23:00:00." + fraction + "Z"
            result = self.read(authored_on=authored, deliveries=[dict(self.delivery, handed_over=handed)])
            self.assertEqual(result["requests"][0]["authoredOn"], authored)
            self.assertEqual(bool(result["dispenses"]), valid)

    def test_request_requires_explicit_time_and_proven_date(self):
        for value in (None, True, "2026-12-19", "2026-12-19T08:00Z", "2026-12-19T08:00:00",
                      "2026-12-19T08:00:00+14:01", "2026-12-18T08:00:00Z"):
            result = self.read(authored_on=value)
            self.assertEqual(result["requests"], [])
            self.assertEqual(len(result["dispenses"]), 1)
            self.assertEqual(result["rejected"][0]["missing"], ["authoredOn"])
        self.db.execute("UPDATE pharmacy_prescriptions SET issued_on_basis=NULL")
        self.assertFalse(self.read()["requests"])
        self.assertTrue(self.read()["dispenses"])

    def test_unproven_date_and_unmapped_prescribed_unit_do_not_supply_delivery_fields(self):
        key = self.create(_drug(days=3, unit="粒"))
        item = dict(self.delivery, prescription_id=key)
        result = self.read(prescription_id=key, deliveries=[item])
        self.assertEqual(result["rejected"][0]["missing"], ["dispenseRequest.quantity.code"])
        self.assertTrue(result["dispenses"])
        rx = prescriptions.prescription(self.db, self.key, positions=True, include_instruction_state=True)
        rx.update(issued_on_basis="same_as_dispensed", dispensed_on=rx["issued_on"])
        with patch.object(prescriptions, "prescription", return_value=rx):
            self.assertFalse(self.read()["requests"])
            self.assertFalse(self.read(deliveries=())["dispenses"])
            rx["instructions"] = [{"status": "unknown"}]
            self.assertFalse(self.read()["dispenses"])

    def test_sparse_stored_position_and_stale_link(self):
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=7 WHERE prescription_id=?", (self.key,))
        self.assertFalse(self.read()["dispenses"])
        actual = [dict(self.delivery, position=7)]
        self.assertTrue(self.read(deliveries=actual)["dispenses"])
        with patch("pharmacy_dispensing_sources.outdated_sources", return_value={1}):
            result = self.read(deliveries=actual)
            self.assertFalse(result["requests"] or result["dispenses"])

    def test_delivery_binding_and_invalid_values(self):
        invalid = [[], [self.delivery] * 2, [None], [dict(self.delivery, cancelled_at=1)]]
        for field in self.delivery:
            invalid.append([{k: v for k, v in self.delivery.items() if k != field}])
            invalid.append([dict(self.delivery, **{field: True})])
        invalid.extend([[dict(self.delivery, **{key: value})] for key, value in (
            ("patient_id", 2), ("prescription_id", 2), ("version", 2), ("position", 2),
            ("quantity", 0), ("quantity", -1), ("quantity", float("nan")), ("quantity", float("inf")),
            ("quantity", 1e308), ("quantity", Decimal("1.00000000000000001")), ("unit", "Mg"),
            ("unit", "mL/瓶"), ("unit", "未確定"), ("handed_over", "2026-02-29"), ("handed_over", "2026-12-19T07:59:59+09:00"))])
        for items in invalid:
            with self.subTest(items=items):
                result = self.read(deliveries=items)
                self.assertFalse(result["dispenses"])
                self.assertTrue(result["requests"])
                for error in result["rejected"]:
                    self.assertEqual(set(error), {"position", "kind", "missing"})
                    self.assertNotIn("合成薬", str(error))

    def test_scope_target_version_and_void_before_details(self):
        with patch.object(prescriptions, "prescription", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                self.read(allowed=set())
            for args in (dict(patient_id=self.patient + 1), dict(expected_version=2), dict(expected_version=True),
                         dict(patient_id=True), dict(prescription_id=True), dict(prescription_id=self.key + 1)):
                result = self.read(**args)
                self.assertFalse(result["requests"] or result["dispenses"])
        prescriptions.void(self.db, self.key, "entry_error", "", actor=self.actor, expected_version=1)
        result = self.read(expected_version=2, deliveries=[dict(self.delivery, version=2)])
        self.assertFalse(result["requests"] or result["dispenses"])

    def test_unusable_evidence(self):
        for row in (line(days=2, code_system="yj", drug_code="9999999F0001"), line(form="5"),
                    _drug(days=3) | {"code_system": "mhlw_medicine", "drug_code": "690000001"}):
            key = self.create(row)
            result = self.read(prescription_id=key, deliveries=[dict(self.delivery, prescription_id=key)])
            self.assertFalse(result["requests"] or result["dispenses"])
            self.assertEqual(len(result["rejected"]), 2)
        self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?", (self.key,))
        result = self.read()
        self.assertFalse(result["requests"] or result["dispenses"])
