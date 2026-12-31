"""同時刻の合成の受取と残薬変更を、対象を限定した履歴版で読み直す。"""
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

import homecare_links
import homecare_testkit as kit
import pharmacy_api
import pharmacy_prescriptions as rx
from rx_testkit import line


class HistoryPageTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.enterContext(closing(kit.connect(root / "ledger.db")))
        self.actor = kit.first_staff(self.db)["staff_id"]
        self.patient, self.other = [kit.patient(self.db, self.actor, name=name)["patient_id"]
                                    for name in ("合成 甲", "合成 乙")]
        for room, patient in enumerate((self.patient, self.other), 11):
            homecare_links.link(self.db, patient, room, actor=self.actor)

    def write(self, op, **body):
        return pharmacy_api.write(self.db, op, body, registry=kit.REGISTRY, actor=self.actor)["record"]

    def receive(self, patient, at="2026-12-10T09:00"):
        return self.write("receipt.record", values={"patient_id": patient, "channel": "fax", "received_at": at})

    def read(self, route="receipts.pending", *, allowed=frozenset({11}), **params):
        changes = self.db.total_changes
        result = pharmacy_api.read(self.db, route, params, allowed=allowed)
        self.assertEqual(self.db.total_changes, changes)
        return result

    def test_equal_times_and_changed_membership(self):
        ids = []
        for size in (0, 49, 50, 51, 101):
            ids.extend(self.receive(self.patient)["receipt_id"] for _ in range(size - len(ids)))
            pages = [self.read(offset=offset) for offset in range(0, max(1, size), 50)]
            self.assertEqual([r["receipt_id"] for p in pages for r in p["items"]], ids)
            self.assertEqual([p["more"] for p in pages], [True] * (len(pages) - 1) + [False])
            self.assertEqual(len({p["history_revision"] for p in pages}), 1)
            if size != 51:
                continue
            revision = pages[0]["history_revision"]
            self.receive(self.other)
            self.assertEqual(self.read(offset=50)["history_revision"], revision)
            self.assertNotEqual(self.read(allowed={11, 12})["history_revision"], revision)
            key = rx.create(self.db, {"patient_id": self.patient, "issued_on": "2026-12-10",
                                     "lines": [line("合成薬", days=7)]}, actor=self.actor)["prescription_id"]
            self.write("receipt.link", id=ids[0], expected_version=1, prescription=key)
            continued = self.read(offset=50)
            self.assertFalse(continued["items"] or continued["more"])
            self.assertNotEqual(continued["history_revision"], revision)
            self.assertEqual([r["receipt_id"] for r in self.read()["items"]], ids[1:])
            by_rx = dict(patient=self.patient, prescription=key)
            linked = self.read("receipts.of-prescription", **by_rx)
            rx.void(self.db, key, "duplicate", "", expected_version=2, actor=self.actor)
            restored = self.read()
            self.assertTrue(restored["items"][0]["voided_at"])
            self.assertNotEqual(restored["history_revision"], continued["history_revision"])
            self.assertNotEqual(self.read("receipts.of-prescription", **by_rx)["history_revision"],
                                linked["history_revision"])
        first = self.receive(self.patient, "2026-12-10T08:00")
        self.assertNotEqual(self.read(offset=50)["history_revision"], pages[0]["history_revision"])
        self.assertEqual(self.read()["items"][0]["receipt_id"], first["receipt_id"])
        self.assertEqual([r["receipt_id"] for r in self.read("receipts", patient=self.patient, offset=100)["items"]],
                         [ids[0], first["receipt_id"]])

    def test_inquiry_pages_track_the_visible_list_and_prescription_versions(self):
        key = rx.create(self.db, {"patient_id": self.patient, "issued_on": "2026-12-10",
                                  "lines": [line("合成薬", days=7)]}, actor=self.actor)["prescription_id"]

        def create(patient, **fields):
            return self.write("inquiry.save", values={"patient_id": patient, "kind": "proposal",
                              "category": "residual", "target_drug": "合成薬", "content": "合成の提案",
                              "rationale": "合成の検討", "to_whom": "合成医", "channel": "phone", **fields})["inquiry_id"]

        def proposals(offset=0, **filters):
            return self.read("inquiries", patient=self.patient, offset=offset, **filters)

        def linked(offset=0):
            return self.read("inquiries.of-prescription", patient=self.patient, prescription=key, offset=offset)

        ids = [create(self.patient, prescription_id=key) for _ in range(51)][::-1]
        first, tail = proposals(), proposals(50)
        self.assertTrue(first["more"])
        self.assertFalse(tail["more"])
        self.assertEqual([row["inquiry_id"] for row in first["items"] + tail["items"]], ids)
        revision = first["history_revision"]
        self.assertTrue(revision)
        self.assertEqual(revision, tail["history_revision"])
        single = proposals(id=ids[-1])["history_revision"]
        target = linked()["history_revision"]
        create(self.other)
        self.assertEqual(proposals(50)["history_revision"], revision)
        newest = create(self.patient)
        shifted = proposals(50)
        self.assertNotEqual(shifted["history_revision"], revision)
        self.assertEqual(shifted["items"][0]["inquiry_id"], first["items"][-1]["inquiry_id"])
        self.assertEqual(linked(50)["history_revision"], target)
        self.write("inquiry.withdraw", id=ids[0], expected_version=1, reason="合成の取り下げ")
        revised = proposals(50)
        self.assertNotEqual(revised["history_revision"], shifted["history_revision"])
        self.assertNotEqual(linked(50)["history_revision"], target)
        self.assertEqual(proposals(id=ids[-1])["history_revision"], single)
        self.assertEqual([row["inquiry_id"] for row in proposals()["items"] + revised["items"]], [newest, *ids])
        rx.void(self.db, key, "duplicate", "", expected_version=1, actor=self.actor)
        self.assertNotEqual(proposals(id=ids[-1])["history_revision"], single)
        self.assertNotEqual(proposals(50)["history_revision"], revised["history_revision"])

    def test_residual_append_removal_and_separate_items(self):
        values = {"patient_id": self.patient, "drug_name": "合成薬", "quantity": 1, "unit": "錠"}
        row = self.write("residual.save", values=values)
        key = row["item_key"]

        def page(offset=0):
            return self.read("residual.history", item_key=key, offset=offset)

        for quantity in range(2, 52):
            row = self.write("residual.save", item_key=key, expected_version=row["version"], values={"quantity": quantity})
        first = page()
        self.write("residual.save", values={**values, "drug_name": "合成薬乙"})
        self.assertEqual(first["history_revision"], page(50)["history_revision"])
        self.write("residual.remove", item_key=key, expected_version=row["version"], reason="合成の確認")
        older = page(50)
        self.assertNotEqual(older["history_revision"], first["history_revision"])
        updated = page()
        self.assertEqual([r["version"] for r in updated["items"] + older["items"]], list(range(52, 0, -1)))
        self.assertEqual(updated["items"][0]["removal_reason"], "合成の確認")
        self.assertNotIn("removal_reason", updated["items"][1])
