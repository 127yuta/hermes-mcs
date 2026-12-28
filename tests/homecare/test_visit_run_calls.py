"""Patient-specific house calls during a pharmacy visit, including writes and rollback."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import homecare_api
import homecare_external_visits as external
import homecare_organizations as organizations
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_visit_run


class VisitRunCalls(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "care.db"
        self.db = self.enterContext(closing(kit.connect(path)))
        self.actor, self.pid = kit.staff_and_patient(self.db)
        self.visit = homecare_visits.create(self.db, kit.REGISTRY, {
            "patient_id": self.pid, "staff_id": self.actor, "kind": "pharmacy.home_visit", "visit_date": "2026-11-24"
        }, actor=self.actor)["visit_id"]
        self.first, self.second = [organizations.create(self.db, {"kind": "medical", "name": name},
                                   actor=self.actor)["organization_id"] for name in ("合成第一", "合成第二")]

    def call(self, org, **values):
        row = {"patient_id": self.pid, "organization_id": org, "kind": "house_call", "start_date": "2026-11-24",
               "start_time": "14:00", **values}
        with homecare_store.transaction(self.db):
            return external.create_tx(self.db, kit.REGISTRY, row, actor=self.actor)["external_id"]

    def read(self):
        return homecare_api.read(self.db, "pharmacy/visit-run", {"visit": self.visit, "patient": self.pid},
                                 registry=kit.REGISTRY)

    def write(self, run, action, **values):
        request = dict(actor=self.actor, visit=self.visit, expected_visit_version=run["visit"]["version"],
                       expected_patient_version=run["visit"]["patient_version"],
                       expected_episode_version=run["episode"] and run["episode"]["version"], **values)
        return homecare_api.write(self.db, "pharmacy/visit-run." + action, request, registry=kit.REGISTRY, allowed=None,
                                  actor_context={"staff_id": self.actor, "resident": True, "auth_method": "session"})["run"]

    def test_progress_batches_names_reports_same_day_and_keeps_sort_order(self):
        a = self.call(self.first)
        b = self.call(self.second, start_date="2026-11-17", rule="weekly", weekday=1)
        c = self.call(self.first, start_time="10:00")
        unnamed = self.call(None)
        self.call(self.second, start_date="2026-11-25")
        self.call(self.second, kind="nursing")
        self.call(self.first, patient_id=kit.patient(self.db, self.actor)["patient_id"])
        run = self.read()
        self.assertEqual([(row["external_id"], row["organization"]) for row in run["planned_calls"]],
                         [(c, "合成第一"), (a, "合成第一"), (b, "合成第二"), (unnamed, "")])
        for stage in ("departed", "onsite"):
            queries = []
            self.db.set_trace_callback(queries.append)
            try:
                run = self.write(run, "progress", to=stage)
            finally:
                self.db.set_trace_callback(None)
            self.assertEqual(sum("FROM external_visits" in q for q in queries), 1)
            self.assertEqual(sum("FROM organizations" in q for q in queries), 1)
            self.assertEqual(run, self.read())
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write(run, "save", accompany={"state": "yes", "external_id": b, "organization_id": self.first})
        saved = self.write(run, "save", accompany={"state": "yes", "external_id": b})
        self.assertEqual(saved["accompany"]["organization"], "合成第二")

    def test_failure_reading_the_reply_rolls_back_departure_and_audit(self):
        self.call(self.first)
        run = self.read()
        before = list(self.db.iterdump())
        with patch.object(pharmacy_visit_run, "_calls", side_effect=sqlite3.OperationalError("synthetic")) as calls:
            with self.assertRaisesRegex(sqlite3.OperationalError, "synthetic"):
                self.write(run, "progress", to="departed")
            calls.assert_called_once()
        self.assertEqual(list(self.db.iterdump()), before)
