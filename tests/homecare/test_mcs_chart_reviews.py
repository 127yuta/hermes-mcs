"""A partial publication cannot settle an unregistered chart dispute."""

from pathlib import Path
import tempfile
import unittest

import homecare_api
import homecare_catalog
import homecare_links
import homecare_mcs_import as importer
import homecare_records
import homecare_store


class ChartReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.registry = homecare_catalog.registry(["pharmacy"])
        self.db = homecare_store.connect(Path(tmp.name) / "data" / "homecare.db", self.registry.modules)
        self.addCleanup(self.db.close)
        self.rows = [
            dict(project_id=11, karte_id=90, project_type="medical", patient_name="合成甲", is_archived=0),
            dict(project_id=22, karte_id=90, project_type="patient", patient_name="合成乙", is_archived=0),
        ]
        self.assertEqual(self.sync(None)["deferred"], 1)

    def sync(self, allowed):
        return importer.sync(self.db, self.rows, registry=self.registry, generation="synthetic", allowed=allowed)

    def test_partial_then_complete(self):
        for allowed in ({11}, {22}):
            self.assertEqual(self.sync(allowed), dict(created=0, rooms=0, deferred=1))
        self.assertIsNone(self.db.execute("SELECT 1 FROM mcs_patient_channels").fetchone())
        self.assertEqual(homecare_links.review_projects(self.db, [dict(self.rows[0], project_id=33)]), {11, 22, 33})
        self.rows[1]["patient_name"] = "合成甲"
        self.assertEqual(self.sync({11, 22}), dict(created=1, rooms=2, deferred=0))
        self.assertFalse(homecare_links.review_projects(self.db))

    def test_partial_staff_decisions(self):
        self.sync({11})
        actor = homecare_records.create(self.db, "staff", {"name": "合成職員"}, actor=None,
                                        registry=self.registry)["staff_id"]
        patient = homecare_records.create(self.db, "patient", {"name": "合成丙", "phone": "000"},
                                          actor=actor, registry=self.registry)["patient_id"]
        decision = dict(patient=patient, project=11)

        def write(route, body):
            return homecare_api.write(self.db, route, dict(body, actor=actor), registry=self.registry,
                                      allowed={11}, mcs_patients=lambda: self.rows[:1])

        with self.assertRaisesRegex(homecare_store.Conflict, "version_conflict"):
            write("link", decision)
        self.assertEqual(write("link.bulk", {"rows": [decision]})["results"][0]["error"], "version_conflict")
        self.assertIsNone(self.db.execute("SELECT 1 FROM patient_mcs_links").fetchone())
