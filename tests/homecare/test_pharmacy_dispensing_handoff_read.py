"""#1882 調剤引継ぎ解決・詳細の実 DB 読取りアダプタの合成単体試験。"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_dispensing_handoff_read as handoff_read
import pharmacy_dispensing_order_review as order_review
from test_pharmacy_medication_changes import _drug, _packing, _world


def _ctx(staff_id, *, allowed=None, resident=True, method="session"):
    return SimpleNamespace(allowed=allowed, actor_context={
        "auth_method": method, "staff_id": staff_id, "resident": resident})


class Fixture(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        self.receipt = self.w.write("receipt.record", {"values": {
            "patient_id": self.w.pid, "channel": "fax", "received_at": "2026-12-01T08:00",
            "institution": "合成診療所", "prescriber": "合成医師", "issued_on": "2026-12-01"}}, actor=self.clerk)["record"]
        values = self.w.values("2026-12-01", [_drug("A"), _drug("B")], instructions=[_packing(1)])
        body = self.w.request(values)
        self.rx = self.w.write("prescription.create", body, actor=self.clerk)["record"]
        self.order_id = self.db.execute(
            "SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=? AND kind='regular'",
            (self.rx["prescription_id"],)).fetchone()[0]
        self.partial = self.w.write("dispensing.create", {
            "prescription": self.rx["prescription_id"], "expected_version": self.rx["version"], "kind": "partial"},
            actor=self.clerk)["record"]

    def order_versions(self):
        return dict(self.db.execute("SELECT order_id,version FROM pharmacy_dispensing_orders"))

    def instruction_version(self):
        return self.db.execute("SELECT instruction_version FROM pharmacy_prescriptions WHERE prescription_id=?",
                               (self.rx["prescription_id"],)).fetchone()[0]

    def resolve_params(self, actor=None, **extra):
        return {"part": "dispensing-handoff", "patient": self.w.pid, "id": self.rx["prescription_id"],
                "version": self.rx["version"], "actor": actor or self.clerk, **extra}

    def detail_params(self, actor=None, **extra):
        return {"part": "handoff", "id": self.order_id, "patient": self.w.pid,
                "prescription": self.rx["prescription_id"], "prescription_version": self.rx["version"],
                "version": self.order_versions()[self.order_id], "actor": actor or self.w.actor, **extra}


def _target(patient, prescription, version, number, **extra):
    return {"target_key": f"line:{number}", "patient_id": patient, "prescription_id": prescription,
            "prescription_version": version, "line_no": number,
            "effective_instruction": {"drug_name": f"合成薬{number}"}, "packaging_origin": "manual",
            "date_origin": {"origin": "manual"}, "basis_recorded": True, **extra}


def _use(patient, prescription, version, number, **extra):
    return {"use_id": 11, "patient_id": patient, "prescription_id": prescription,
            "prescription_version": version, "line_no": number, "item_key": "合成薬A",
            "inquiry_id": None, "cancelled_at": None, "removed": 0, **extra}


class ReferenceTest(Fixture):
    def refs(self, evidence, *, version=2, instruction=1):
        order = {"patient_id": self.w.pid, "prescription_id": self.rx["prescription_id"]}
        return handoff_read._references(order, evidence, current_version=version,
                                        current_instruction_version=instruction)

    def test_current_edition_uses_the_checked_instruction_version_and_old_editions_are_not_guessed(self):
        patient, prescription = self.w.pid, self.rx["prescription_id"]
        evidence = {"residual_uses": [
            _use(patient, prescription, 2, 1, use_id=11),
            _use(patient, prescription, 1, 1, use_id=12)],
            "targets": [_target(patient, prescription, 2, 1,
                                date_origin={"origin": "unknown_draft", "basis_recorded": True}),
                        _target(patient, prescription, 1, 2,
                                date_origin={"origin": "unknown_draft", "basis_recorded": True})],
            "inquiries": []}
        refs = self.refs(evidence)
        current, old = refs[:2]
        self.assertEqual((current["kind"], current["target_key"], current["instruction_version"]),
                         ("on_hand", "line:1", 1))
        self.assertEqual((old["kind"], old["target_key"], old["prescription_version"]), ("on_hand", None, 1))
        self.assertNotIn("instruction_version", old)
        self.assertNotIn("instruction_version", refs[3])

    def test_reference_kinds_dates_and_structured_old_pack_scope(self):
        patient, prescription = self.w.pid, self.rx["prescription_id"]
        old_pack = {"origin": "packet_impact", "prescription_id": prescription, "prescription_version": 1,
                    "complete": False, "incomplete_history": True,
                    "slots": [{"day": "2026-12-02", "timing": "morning"}], "indefinite_unconfirmed": False}
        targets = [
            _target(patient, prescription, 2, 1, change_first={"starts_on": "2026-12-03"}),
            _target(patient, prescription, 2, 2,
                    date_origin={"origin": "unknown_draft", "basis_recorded": True}, basis_recorded=True),
            _target(patient, prescription, 2, 3, old_pack_scope=old_pack),
            _target(patient, prescription, 2, 4, old_pack_scope={**old_pack, "free_text": "自由記述"}),
            _target(patient, prescription, 2, 5, old_pack_scope={**old_pack, "slots": []}),
        ]
        inquiries = [
            {"inquiry_id": 31, "patient_id": patient, "prescription_id": prescription, "status": "sent",
             "sent_prescription_version": 2, "sent_at": "2026-12-04T09:00", "answered_at": "2026-12-05T10:00",
             "target_key": None},
            {"inquiry_id": 32, "patient_id": patient, "prescription_id": prescription, "status": "sent",
             "sent_prescription_version": 2, "sent_at": "2026-12-06T09:00", "target_key": None},
            {"inquiry_id": 33, "patient_id": patient, "prescription_id": prescription, "status": "withdrawn",
             "sent_prescription_version": 1, "target_key": None},
            {"inquiry_id": 34, "patient_id": patient, "prescription_id": prescription, "status": "draft",
             "sent_prescription_version": 2, "target_key": None},
        ]
        refs = self.refs({"residual_uses": [], "targets": targets, "inquiries": inquiries})
        kinds = [ref["kind"] for ref in refs]
        self.assertEqual(kinds, ["change_first", "period_unknown", "same_pack", "inquiry", "inquiry", "inquiry"])
        self.assertEqual(refs[0]["dated_on"], "2026-12-03")
        self.assertEqual((refs[3]["dated_on"], refs[4]["dated_on"], refs[5]["dated_on"]),
                         ("2026-12-05", "2026-12-06", None))
        self.assertEqual(refs[2]["instruction_version"], 1)
        self.assertNotIn("instruction_version", refs[5])
        self.assertFalse(any({"content", "target_drug", "free_text", "answer", "rationale"} & ref.keys() for ref in refs))

    def test_detail_links_only_a_current_edition_line_and_keeps_other_versions_versioned(self):
        patient, prescription = self.w.pid, self.rx["prescription_id"]
        evidence = {"residual_uses": [_use(patient, prescription, self.rx["version"], 1)],
                    "targets": [_target(patient, prescription, self.rx["version"], 1),
                                _target(patient, prescription, self.rx["version"], 2)],
                    "inquiries": []}
        with patch.object(order_review, "assemble_evidence", return_value=(evidence, None)):
            handoff = handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor))["handoff"]
        link, = handoff["links"]
        self.assertEqual((link["kind"], link["destination"], link["line"], link["target"]),
                         ("on_hand", "line", 1, {"patient": patient, "prescription": prescription,
                                                  "prescriptionVersion": self.rx["version"]}))

        old_use = dict(evidence, residual_uses=[
            _use(patient, prescription, self.rx["version"] + 1, 1, use_id=12)])
        with patch.object(order_review, "assemble_evidence", return_value=(old_use, None)):
            handoff = handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor))["handoff"]
        link, = handoff["links"]
        self.assertEqual((link["kind"], link["destination"], link["line"],
                          link["target"]["prescriptionVersion"]),
                         ("on_hand", "residual", None, self.rx["version"] + 1))



class ResolveTest(Fixture):
    def test_resolve_reads_scoped_orders_and_carries_order_versions_without_sensitive_fields(self):
        before = self.db.total_changes
        response = handoff_read.resolve(self.db, self.resolve_params(), _ctx(self.clerk))
        self.assertEqual(set(response), {"handoff"})
        handoff = response["handoff"]
        self.assertEqual((handoff["state"], handoff["create_new"]), ("choose", False))
        versions = self.order_versions()
        self.assertEqual({row["order_id"] for row in handoff["candidates"]}, {self.order_id, self.partial["order_id"]})
        for row in handoff["candidates"]:
            self.assertEqual(row["version"], versions[row["order_id"]])
            self.assertFalse({"patient_name", "instruction_summary", "blocked_reasons", "current_digest"} & row.keys())
        self.assertEqual(handoff["receipt_guidance"]["receipt_ids"], [self.receipt["receipt_id"]])

        selected = handoff_read.resolve(
            self.db, self.resolve_params(order=self.order_id), _ctx(self.clerk))["handoff"]
        self.assertEqual((selected["state"], selected["target"]["order_id"]), ("resolved", self.order_id))
        self.assertEqual(selected["target"]["version"], versions[self.order_id])
        self.assertFalse({"patient_name", "instruction_summary", "blocked_reasons", "current_digest"}
                         & selected["target"].keys())
        self.assertEqual(self.db.total_changes, before)

    def test_resolve_binds_prescription_version_actor_and_scope(self):
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            handoff_read.resolve(self.db, self.resolve_params(version=self.rx["version"] + 1), _ctx(self.clerk))
        with self.assertRaisesRegex(ValueError, "bad_request"):
            handoff_read.resolve(self.db, self.resolve_params(actor=self.w.actor), _ctx(self.clerk))
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            handoff_read.resolve(self.db, self.resolve_params(), _ctx(self.clerk, allowed=set()))
        self.assertIsNone(handoff_read.resolve(
            self.db, self.resolve_params(), _ctx(self.clerk, resident=False))["handoff"])


class DetailTest(Fixture):
    def test_pharmacist_detail_keeps_existing_response_and_puts_diff_only_in_handoff(self):
        before = self.db.total_changes
        response = handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor))
        self.assertEqual(set(response), {"record", "prescription", "allow_exception", "handoff"})
        self.assertNotIn("pharmacist_diff", response["record"])
        handoff = response["handoff"]
        self.assertEqual(handoff["role"], "pharmacist")
        self.assertIn("diff", handoff)
        diff = handoff["diff"]
        self.assertEqual((diff["order_id"], diff["order_version"]), (self.order_id, self.order_versions()[self.order_id]))
        self.assertEqual(diff["versions"]["current"]["prescription_version"], self.rx["version"])
        self.assertEqual(diff["versions"]["current"]["digest"], response["record"]["current_digest"])
        self.assertEqual((handoff["reference_state"], handoff["links"]), ("verified", []))
        self.assertEqual(response["prescription"]["prescription_id"], self.rx["prescription_id"])
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor)), response)

    def test_clerk_gets_only_general_presence_and_state(self):
        response = handoff_read.detail(
            self.db, self.detail_params(actor=self.clerk), _ctx(self.clerk))
        self.assertNotIn("pharmacist_diff", response["record"])
        handoff = response["handoff"]
        self.assertEqual((handoff["role"], handoff["has_order"]), ("general", True))
        self.assertEqual(set(handoff), {"role", "has_order", "order"})
        self.assertEqual(set(handoff["order"]),
                         {"order_id", "patient_id", "prescription_id", "status", "step", "voided"})
        self.assertNotIn("diff", handoff)

    def test_detail_binds_keys_versions_actor_and_current_qualification(self):
        for changes, code in (({"patient": self.w.pid + 1}, "not_found"),
                              ({"prescription": self.rx["prescription_id"] + 1}, "not_found"),
                              ({"prescription_version": self.rx["version"] + 1}, "version_conflict"),
                              ({"version": self.order_versions()[self.order_id] + 1}, "version_conflict"),
                              ({"actor": self.clerk}, "bad_request")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, code):
                handoff_read.detail(self.db, self.detail_params(**changes), _ctx(self.w.actor))

        self.db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (self.w.actor,))
        handoff = handoff_read.detail(self.db, self.detail_params(), _ctx(self.w.actor))["handoff"]
        self.assertEqual(handoff["role"], "general")
        self.assertNotIn("diff", handoff)
        self.assertIsNone(handoff_read.detail(
            self.db, self.detail_params(), _ctx(self.w.actor, resident=False))["handoff"])


if __name__ == "__main__":
    import unittest

    unittest.main()
