"""A receipt offered for manual entry must still be pending for this patient and staff scope."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode

import homecare_api
import homecare_links
import homecare_team
import homecare_testkit as kit
import homecare_visits
import local_chat_homecare
import pharmacy_api
import pharmacy_prescriptions
from rx_testkit import line


class ReceiptCandidateTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "care.db"
        self.db = self.enterContext(closing(kit.connect(self.path)))
        self.actor, self.patient = kit.staff_and_patient(self.db)
        self.other = kit.patient(self.db, self.actor, name="合成 患者")["patient_id"]
        for patient, project in ((self.patient, 11), (self.other, 12)):
            homecare_links.link(self.db, patient, project, actor=self.actor)
        self.row = self.record(institution="合成医院", prescriber="合成 医師", issued_on="2026-12-05")
        self.params = {"patient": str(self.patient), "id": str(self.row["receipt_id"]), "version": str(self.row["version"])}

    def record(self, **fields):
        values = {"patient_id": self.patient, "channel": "fax", "received_at": "2026-12-06T12:45",
                  "note": "合成のメモ", **fields}
        return pharmacy_api.write(self.db, "receipt.record", {"values": values}, actor=self.actor)["record"]

    def read(self, allowed=None, **params):
        return homecare_api.read(self.db, "pharmacy/receipts", {**self.params, **params},
                                 allowed=allowed, registry=kit.REGISTRY)

    def test_exact_row_beyond_first_page_without_history_or_other_fields(self):
        visit = homecare_visits.create(self.db, kit.REGISTRY, {"kind": "pharmacy.home_visit",
                                       "patient_id": self.patient, "visit_date": "2026-12-06"}, actor=self.actor)
        paper = self.record(channel="visit_family", visit_id=visit["visit_id"])
        for _ in range(50):
            self.record(channel="original")
        before = self.db.total_changes
        normal = pharmacy_api.read(self.db, "receipts", {"patient": self.patient})
        self.assertTrue(normal["more"])
        self.assertNotIn(self.row["receipt_id"], [r["receipt_id"] for r in normal["items"]])
        self.assertIn("profile_status", normal)
        by_visit = pharmacy_api.read(self.db, "receipts", {"patient": self.patient, "visit": visit["visit_id"]})
        self.assertEqual([r["receipt_id"] for r in by_visit["items"]], [paper["receipt_id"]])
        self.assertEqual(pharmacy_api.read(self.db, "receipts.pending", {})["items"][0]["receipt_id"], self.row["receipt_id"])
        fields = ("patient_id", "receipt_id", "version", "institution", "prescriber", "received_at", "issued_on", "channel")
        for row in (self.row, paper):
            self.assertEqual(self.read({11}, id=row["receipt_id"]), {"items": [{k: row[k] for k in fields}]})
        self.assertEqual(self.db.total_changes, before)

    def test_link_cancel_and_correction_invalidate_old_choice(self):
        def change(op, row, **fields):
            body = {"id": row["receipt_id"], "expected_version": row["version"], **fields}
            return pharmacy_api.write(self.db, "receipt." + op, body, actor=self.actor)["record"]

        changed = change("instruction", self.row, residual_instruction="none", reason="合成訂正")
        self.assertEqual(self.read(), {"items": []})
        self.assertEqual(len(self.read(version=changed["version"])["items"]), 1)
        prescription = pharmacy_prescriptions.create(self.db, {"patient_id": self.patient, "issued_on": "2026-12-05",
                                                     "lines": [line("合成薬", days=7)]}, actor=self.actor)
        linked = change("link", changed, prescription=prescription["prescription_id"])
        self.assertEqual(self.read(version=linked["version"]), {"items": []})
        unlinked = change("unlink", linked, reason="合成解除")
        self.assertEqual(self.read(version=changed["version"]), {"items": []})
        self.assertEqual(len(self.read(version=unlinked["version"])["items"]), 1)
        cancelled = change("cancel", unlinked, reason="合成取消")
        self.assertEqual(self.read(version=cancelled["version"]), {"items": []})

    def test_patient_and_assigned_staff_in_selected_and_launch_scopes(self):
        self.assertEqual(self.read(patient=self.other), {"items": []})
        self.assertEqual(self.read(scope=f"person:{self.other}"), {"items": []})
        foreign = self.record(patient_id=self.other)
        self.assertEqual(self.read({11}, id=foreign["receipt_id"]), {"items": []})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read({12})
        with self.assertRaisesRegex(ValueError, "actor_required"):
            self.read(scope="mine")
        colleague = kit.staff(self.db, self.actor)["staff_id"]
        homecare_team.assign(self.db, kit.REGISTRY, self.patient, self.actor, "pharmacy.primary_pharmacist",
                             expected_assignments=[], actor=self.actor)
        server = SimpleNamespace(homecare=self.path, homecare_registry=kit.REGISTRY, allowed={11},
                                 tailnet_host="synthetic", snapshot=None)
        query = urlencode({**self.params, "scope": "mine", "actor": self.actor})

        def answer(actor):
            return local_chat_homecare.answer(server, "GET", "pharmacy/receipts", query, session_member=actor)

        self.assertEqual(answer(colleague), {"items": []})
        self.assertEqual(answer(self.actor), self.read({11}))

    def test_incomplete_or_mixed_selector_never_falls_back_to_listing(self):
        for key in self.params:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "bad_request"):
                pharmacy_api.read(self.db, "receipts", {k: v for k, v in self.params.items() if k != key})
        for fields in ({"id": "0"}, {"version": ""}, {"version": 2**63}, {"id": True}, {"offset": "0"},
                       {"visit": "1"}, {"prescription": "1"}, {"patient_id": self.patient}):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, "bad_request"):
                self.read(**fields)
