"""薬剤師の指図に、後から届いた合成手帳の記録と欠落を別々に示す。"""
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_records import InvalidFields
from homecare_store import transaction
import homecare_testkit as kit
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_lifecycle as lifecycle
import pharmacy_prescriptions as prescriptions
from techo_testkit import oral_rp
from test_pharmacy_dispensing_ordered_pairs import _pairs
import test_pharmacy_dispensing_order_review as orders
import test_pharmacy_residual_dispensing as books
from test_pharmacy_medication_changes import _drug


class Delivery(TestCase):
    def setUp(self):
        self.c = books.ResidualDispensing()
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.pid = self.c.issue(books._drug(), books._drug(2))
        with transaction(self.c.db):
            order = dispensing.from_registration_tx(self.c.db, prescriptions.prescription(self.c.db, self.pid), self.c.actor)
        self.params = dict(id=order["order_id"], patient=self.c.patient, prescription=self.pid,
                           prescription_version=1, part="handoff", version=order["version"])

    def read(self):
        before = self.c.db.total_changes
        data = homecare_api.read(self.c.db, "pharmacy/dispensing.order", self.params, registry=kit.REGISTRY,
                                 allowed={11}, actor_context=dict(staff_id=self.c.actor, resident=True, auth_method="session"))
        self.assertEqual(before, self.c.db.total_changes)
        self.assertFalse(any(row["kind"] == "not_dispensed" for row in data["handoff"]["links"]))
        return data["handoff"]["diff"]["targets"]

    def test_add_and_unlink_never_infer_zero_for_the_other_drug(self):
        first = self.read()
        self.assertEqual([t["delivery"]["state"] for t in first], ["unlinked"] * 2)
        key = self.c.link(self.pid, lines=oral_rp(days=19),
                          pairs=[*_pairs(1), {"prescription_position": 2, "unmatched_reason": "missing"}])
        a, b = self.read()
        self.assertEqual([a, b], self.read())
        self.assertFalse(a["non_dispensed"] or b["non_dispensed"])
        self.assertNotEqual(a["delivery"]["revision"], first[0]["delivery"]["revision"])
        self.assertEqual([a["delivery"]["state"], b["delivery"]["state"]], ["recorded", "missing"])
        row, = a["delivery"]["records"]
        self.assertEqual((row["read_source_id"], row["version"], row["days"]), (key, 2, 19))
        self.assertEqual((a["effective_instruction"]["days"], a["delivery"]["planned_days"]), (28, 28))
        self.assertIn("delivery_missing", b["recheck_points"])
        self.assertNotIn("source", row)
        with transaction(self.c.db):
            lifecycle.change_tx(self.c.db, kit.REGISTRY, self.c.patient, key, **self.c.access,
                                expected_patient_version=1, action="unlink", expected_version=2, reason="wrong_link")
        self.assertEqual(self.read(), first)

    def test_missing_and_failed_are_distinct(self):
        with patch("pharmacy_order_delivery.reconciliation.read", side_effect=InvalidFields(["unreadable"])):
            self.assertEqual([t["delivery"]["state"] for t in self.read()], ["unavailable"] * 2)


class BatchReading(TestCase):
    def test_one_and_sixty_use_the_same_number_of_queries(self):
        counts = []
        for size in (1, 60):
            case = orders.RealEvidence()
            self.addCleanup(case.doCleanups)
            case.setUp()
            rows = [dict(_drug("A", started_on="2026-12-29", ended_on="2027-01-25"),
                         drug_code=f"69000{i:04}", drug_name=f"合成薬{i}") for i in range(1, size + 1)]
            rx = case.w.create("2026-12-29", rows)
            before, trace = case.db.total_changes, []
            case.db.set_trace_callback(trace.append)
            try:
                diff = case.diff(rx)
            finally:
                case.db.set_trace_callback(None)
            self.assertEqual(before, case.db.total_changes)
            self.assertEqual([t["delivery"]["state"] for t in diff["targets"]], ["unlinked"] * size)
            counts.append(len(trace))
        self.assertEqual(counts[0], counts[1])
