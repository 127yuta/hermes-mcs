"""前回Doは選択時も登録時も同じ処方元の最新の処方を使う。"""
import sqlite3
import unittest

import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_api
from rx_separate_testkit import create_separate
from rx_testkit import line as rx_line
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources

REGISTRY = homecare_catalog.registry(["pharmacy"])


class PreviousPrescription(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        homecare_store._migrate(self.db, homecare_store._migration_plan(REGISTRY.modules))
        self.actor = records.create(self.db, "staff", {"name": "合成担当A"}, actor=None, registry=REGISTRY)["staff_id"]
        self.other = records.create(self.db, "staff", {"name": "合成担当B"}, actor=self.actor, registry=REGISTRY)["staff_id"]
        patient = records.create(self.db, "patient", {"name": "合成患者", "phone": "0"}, actor=self.actor, registry=REGISTRY)
        self.patient_id = patient["patient_id"]
        self.values = {"patient_id": self.patient_id, "institution": "合成医院", "department": "内科",
                       "issued_on": "2026-12-10", "lines": [rx_line("合成薬A", days=7)]}
        self.old = prescriptions.create(self.db, self.values, actor=self.actor)
        self.body = {"values": dict(self.values, copied_from=self.old["prescription_id"], issued_on="2026-12-20",
                                    prep_groups=[], mixes=[]),
                     "expected_source_version": self.old["version"], "expected_patient_version": patient["version"]}
        self.key = f"source:{self.old['source_id']}"

    def register(self, **options):
        return pharmacy_api.write(self.db, "prescription.create", {**self.body, **options},
                                  actor=self.actor, registry=REGISTRY)["record"]

    def test_new_same_day_record_blocks_do_but_not_copy_from_history(self):
        new = create_separate(self.db, dict(self.values, lines=[rx_line("合成薬B", days=7)]), actor=self.other)
        query = {"patient": self.patient_id, "id": self.old["prescription_id"]}
        self.assertNotIn("previous", pharmacy_api.read(self.db, "prescriptions", query))
        result = pharmacy_api.read(self.db, "prescriptions", {**query, "previous": "1"})
        self.assertEqual(result["items"], [{**self.old, "inquiry_count": 0}])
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

    def test_used_source_merged_into_a_newer_prescription(self):
        target = prescriptions.create(self.db, dict(self.values, institution="合成乙", issued_on="2026-12-14"),
                                      actor=self.other)
        saved = self.register(values=dict(self.body["values"], issued_on="2026-12-13"), expected_previous_key=self.key)
        sources.merge(self.db, self.old["source_id"], target["source_id"], "合成統合", actor=self.other, expected_version=1)
        query = {"patient": self.patient_id, "previous": "1"}
        latest = pharmacy_api.read(self.db, "prescriptions", query)["previous"]
        self.assertEqual([item["prescription_id"] for item in latest], [target["prescription_id"]])
        query["used"] = f"{self.old['prescription_id']},{saved['prescription_id']}"
        for extra in ({}, {"id": target["prescription_id"]}):
            self.assertEqual(pharmacy_api.read(self.db, "prescriptions", {**query, **extra})["previous"], [])
        other = records.create(self.db, "patient", {"name": "合成別患者", "phone": "0"},
                               actor=self.actor, registry=REGISTRY)
        with self.assertRaisesRegex(ValueError, "not_found"):
            pharmacy_api.read(self.db, "prescriptions", dict(query, patient=other["patient_id"]))

    def test_unlinked_source_and_version(self):
        self.db.execute("UPDATE pharmacy_prescriptions SET source_id=NULL")
        key = 'text:["合成医院","内科"]'
        with self.assertRaises(homecare_store.Conflict):
            self.register(expected_previous_key=key, expected_source_version=None)
        with self.assertRaises(homecare_store.Conflict):
            self.register(expected_previous_key='text:["合成医院","外科"]')
        self.assertEqual(self.register(expected_previous_key=key)["copied_from"], self.old["prescription_id"])

    def test_single_read_checks_for_newer_prescriptions_only_when_copying_from_outside_the_page(self):
        params = {"patient": self.patient_id, "id": self.old["prescription_id"]}
        page = pharmacy_api.read(self.db, "prescriptions", {"patient": self.patient_id})
        self.assertNotIn("history_revision", pharmacy_api.read(self.db, "prescriptions", params))
        first = pharmacy_api.read(self.db, "prescriptions", {**params, "revision": "1"})
        self.assertEqual(first["history_revision"], page["history_revision"])
        prescriptions.create(self.db, dict(self.values, issued_on="2026-12-15"), actor=self.other)
        latest = pharmacy_api.read(self.db, "prescriptions", {**params, "revision": "1"})
        self.assertEqual(first["items"], latest["items"])
        self.assertNotEqual(first["history_revision"], latest["history_revision"])
        self.assertEqual(latest["history_revision"],
                         pharmacy_api.read(self.db, "prescriptions", {"patient": self.patient_id})["history_revision"])

    def test_history_revision_covers_reordered_dates_and_is_patient_scoped(self):
        def page(offset=0):
            return pharmacy_api.read(self.db, "prescriptions", {"patient": self.patient_id, "offset": str(offset)})

        for _ in range(20):
            create_separate(self.db, self.values, actor=self.actor)
        first = page()
        self.assertTrue(first["more"])
        self.assertEqual(len(first["items"]), 20)
        last = page(20)
        self.assertEqual(last["history_revision"], first["history_revision"])
        self.assertEqual(last["items"][0]["prescription_id"], self.old["prescription_id"])
        other = records.create(self.db, "patient", {"name": "合成別患者", "phone": "0"},
                               actor=self.actor, registry=REGISTRY)
        prescriptions.create(self.db, dict(self.values, patient_id=other["patient_id"]), actor=self.actor)
        self.assertEqual(page()["history_revision"], first["history_revision"])
        newest = first["items"][0]
        prescriptions.update(self.db, newest["prescription_id"], {"issued_on": "2026-12-01"},
                             expected_version=newest["version"], actor=self.other)
        changed = page(20)
        self.assertEqual(changed["items"][0]["prescription_id"], newest["prescription_id"])
        self.assertNotEqual(changed["history_revision"], first["history_revision"])
        reloaded = page()
        self.assertEqual(changed["history_revision"], reloaded["history_revision"])
        self.assertEqual(len({row["prescription_id"] for row in reloaded["items"] + changed["items"]}), 21)
