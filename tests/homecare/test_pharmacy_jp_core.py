"""合成台帳で処方の版、薬別の交付実績、JP Core の不足項目を確認する。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from homecare_testkit import connect, staff_and_patient
from pharmacy_jp_core import project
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

    def create(self, *lines):
        values = dict(patient_id=self.patient, issued_on="2026-12-19", lines=list(lines), prep_groups=[], mixes=[])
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
            ("unit", "未確定"), ("handed_over", "2026-02-29"), ("handed_over", "2026-12-19T07:59:59+09:00"))])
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
