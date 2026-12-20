"""前回Doは選択時も登録時も同じ処方元の最新の処方を使う。"""
import sqlite3
import unittest

import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_api
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources

REGISTRY = homecare_catalog.registry(["pharmacy"])


class PreviousPrescription(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        homecare_store._migrate(self.db, REGISTRY.modules)
        self.actor = records.create(self.db, "staff", {"name": "合成担当A"}, actor=None, registry=REGISTRY)["staff_id"]
        self.other = records.create(self.db, "staff", {"name": "合成担当B"}, actor=self.actor, registry=REGISTRY)["staff_id"]
        patient = records.create(self.db, "patient", {"name": "合成患者", "phone": "0"}, actor=self.actor, registry=REGISTRY)
        self.patient_id = patient["patient_id"]
        self.values = {"patient_id": self.patient_id, "institution": "合成医院", "department": "内科",
                       "issued_on": "2026-12-10", "lines": [{"drug_name": "合成薬A"}]}
        self.old = prescriptions.create(self.db, self.values, actor=self.actor)
        self.body = {"values": dict(self.values, copied_from=self.old["prescription_id"], issued_on="2026-12-20"),
                     "expected_source_version": self.old["version"], "expected_patient_version": patient["version"]}
        self.key = f"source:{self.old['source_id']}"

    def register(self, **options):
        return pharmacy_api.write(self.db, "prescription.create", {**self.body, **options},
                                  actor=self.actor, registry=REGISTRY)["record"]

    def test_new_same_day_record_blocks_do_but_not_copy_from_history(self):
        new = prescriptions.create(self.db, dict(self.values, lines=[{"drug_name": "合成薬B"}]), actor=self.other)
        query = {"patient": self.patient_id, "id": self.old["prescription_id"]}
        self.assertNotIn("previous", pharmacy_api.read(self.db, "prescriptions", query))
        result = pharmacy_api.read(self.db, "prescriptions", {**query, "previous": "1"})
        self.assertEqual(result["items"], [self.old])
        self.assertEqual(result["previous"][0]["prescription_id"], new["prescription_id"])
        with self.assertRaises(homecare_store.Conflict):
            self.register(expected_previous_key=self.key)
        self.assertEqual(len(prescriptions.for_patient(self.db, self.patient_id)), 2)
        self.assertEqual(self.register()["copied_from"], self.old["prescription_id"])

    def test_merged_source_requires_a_new_selection_even_if_prescription_unchanged(self):
        target = prescriptions.create(self.db, dict(self.values, institution="合成別名", issued_on="2026-12-01"),
                                      actor=self.other)
        sources.merge(self.db, self.old["source_id"], target["source_id"], "合成統合", actor=self.other, expected_version=1)
        with self.assertRaises(homecare_store.Conflict):
            self.register(expected_previous_key=self.key)
        saved = self.register(expected_previous_key=f"source:{target['source_id']}")
        self.assertEqual(saved["copied_from"], self.old["prescription_id"])

    def test_unlinked_source_and_version(self):
        self.db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL")
        key = 'text:["合成医院","内科"]'
        with self.assertRaises(homecare_store.Conflict):
            self.register(expected_previous_key=key, expected_source_version=None)
        with self.assertRaises(homecare_store.Conflict):
            self.register(expected_previous_key='text:["合成医院","外科"]')
        self.assertEqual(self.register(expected_previous_key=key)["copied_from"], self.old["prescription_id"])
