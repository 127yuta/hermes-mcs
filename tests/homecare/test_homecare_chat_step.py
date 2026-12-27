"""Visit-flow rechecks use a single scheduled visit, without the full day's clinical cards."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode

import homecare_absences
import homecare_api
import homecare_facilities
import homecare_links
import homecare_rounds
import homecare_team
from homecare_testkit import REGISTRY, connect, patient, staff, staff_and_patient
import homecare_visits
import local_chat_homecare


class ChatStepTest(unittest.TestCase):
    day = "2026-12-12"

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "care.db"
        self.db = self.enterContext(closing(connect(self.path)))
        self.actor, self.pid = staff_and_patient(self.db)
        self.other = patient(self.db, self.actor, name="合成 患者")["patient_id"]
        homecare_links.link(self.db, self.pid, 11, actor=self.actor)
        homecare_links.link(self.db, self.other, 12, actor=self.actor)
        self.visit = self.create(self.pid)
        self.params = {"view": "chat-step", "date": self.day, "patient": str(self.pid), "visit": str(self.visit)}

    def create(self, pid, **fields):
        values = {"patient_id": pid, "staff_id": self.actor, "kind": "pharmacy.home_visit",
                  "visit_date": self.day, "start_time": "09:00", "note": "合成記録", **fields}
        return homecare_visits.create(self.db, REGISTRY, values, actor=self.actor)["visit_id"]

    def read(self, allowed=None, **params):
        return homecare_api.read(self.db, "schedule", {**self.params, **params}, registry=REGISTRY, allowed=allowed)

    def test_only_selected_step_matches_day_including_round_absence_and_cancellation(self):
        facility = homecare_facilities.create_facility(self.db, {"name": "合成施設"}, actor=self.actor)["facility_id"]
        homecare_facilities.start_residency(self.db, {"patient_id": self.pid, "facility_id": facility,
                                                     "started_on": self.day}, actor=self.actor)
        group = homecare_rounds.create(self.db, REGISTRY, {"facility_id": facility, "round_date": self.day,
                                       "staff_id": self.actor, "kind": "pharmacy.home_visit",
                                       "patient_ids": [self.pid]}, actor=self.actor)
        self.create(self.pid, status="cancelled", staff_id=None)
        self.create(self.pid, status="done")
        self.create(self.pid, kind="pharmacy.task.collection")
        homecare_absences.create(self.db, {"patient_id": self.pid, "kind": "hospital", "started_on": self.day},
                                 actor=self.actor)
        full = homecare_api.read(self.db, "schedule", {"date": self.day}, registry=REGISTRY)
        self.assertEqual(len(full["visits"]), 5)
        self.assertIn(group["round_id"], [v["round_id"] for v in full["visits"]])
        fields = ("visit_id", "patient_id", "patient_name", "staff_id", "staff_name", "visit_date",
                  "start_time", "kind", "status", "round_id", "version", "created_at", "absence_kind")
        for row in full["visits"]:
            with self.subTest(visit=row["visit_id"]):
                self.assertEqual(row["absence_kind"], "hospital")
                self.assertEqual(self.read(visit=str(row["visit_id"])), {"visits": [{k: row[k] for k in fields}]})

    def test_recheck_requires_exact_visit_patient_day_and_both_scopes(self):
        other_visit = self.create(self.other)
        self.assertEqual(self.read({11}, visit=str(other_visit)), {"visits": []})
        self.assertEqual(self.read(patient=str(self.other)), {"visits": []})
        self.assertEqual(self.read(date="2026-12-13"), {"visits": []})
        self.assertEqual(self.read({11}, scope=f"person:{self.other}"), {"visits": []})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read({12}, scope=f"person:{self.pid}")
        for field in ("visit", "patient", "date"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "bad_request"):
                self.read(**{field: ""})

    def test_transport_keeps_staff_scope_distinct_from_visit_assignment(self):
        colleague = staff(self.db, self.actor)["staff_id"]
        homecare_team.assign(self.db, REGISTRY, self.pid, self.actor, "pharmacy.primary_pharmacist",
                             expected_assignments=[], actor=self.actor)
        server = SimpleNamespace(homecare=self.path, homecare_registry=REGISTRY, allowed={11},
                                 tailnet_host="synthetic", snapshot=None)
        query = urlencode({**self.params, "scope": "mine", "actor": str(self.actor)})

        def answer(actor):
            return local_chat_homecare.answer(server, "GET", "schedule", query, session_member=actor)

        self.assertEqual(answer(colleague), {"visits": []})
        self.assertEqual(answer(self.actor)["visits"][0]["staff_id"], self.actor)
        homecare_visits.update(self.db, REGISTRY, self.visit, {"staff_id": None}, expected_version=1, actor=self.actor)
        row = answer(self.actor)["visits"][0]
        self.assertIsNone(row["staff_id"])
        self.assertEqual(row["version"], 2)
        for bad in (query + "&extra=1", query.replace("actor=", "extra="), query.replace("actor=", "visit="),
                    query.replace("chat-step", "overview")):
            with self.assertRaises(ValueError):
                local_chat_homecare._read_params("schedule", bad)
