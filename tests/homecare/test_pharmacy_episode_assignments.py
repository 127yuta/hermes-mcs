"""Synthetic cross-patient and staff-review reads for pharmacy visit work items."""
import sqlite3
import unittest

import homecare_api
import homecare_catalog
import homecare_links
import homecare_modules
import homecare_records as records
import homecare_store
import homecare_visits as visits
import pharmacy_episodes as episodes

REGISTRY = homecare_catalog.registry(["pharmacy"])
CORE = homecare_modules.Registry([])


class EpisodeAssignments(unittest.TestCase):
    def ledger(self, registry):
        db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        homecare_store._migrate(db, registry.modules)
        return db

    def setUp(self):
        self.db = self.ledger(REGISTRY)
        self.actor = records.create(self.db, "staff", {"name": "合成管理", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
        self.staff = records.create(self.db, "staff", {"name": "合成担当"}, actor=self.actor, registry=REGISTRY)["staff_id"]

    def assignment(self, project, start):
        pid = records.create(self.db, "patient", {"name": "合成同名", "phone": "0"},
                             actor=self.actor, registry=REGISTRY)["patient_id"]
        if project:
            homecare_links.link(self.db, pid, project, actor=self.actor)
        visit = visits.create(self.db, REGISTRY, {"patient_id": pid, "kind": episodes.EPISODE_KIND,
                              "visit_date": "2026-12-07", "start_time": start, "staff_id": self.actor}, actor=self.actor)
        parent = episodes.create_episode(self.db, {"visit_id": visit["visit_id"]}, actor=self.actor)
        return episodes.create_work_item(self.db, {"episode_id": parent["episode_id"], "kind": "report",
                                         "title": "合成報告", "assignee_staff_id": self.staff}, actor=self.actor)

    def read(self, route, allowed=None, **params):
        return homecare_api.read(self.db, "pharmacy/" + route, {key: str(value) for key, value in params.items()},
                                 registry=REGISTRY, allowed=allowed)

    def test_office_list_masks_other_rooms_and_unlinked_names_but_keeps_patient_details(self):
        one = self.assignment(101, "09:00")
        two = self.assignment(102, "10:00")
        three = self.assignment(None, "11:00")
        self.assertEqual(self.read("work-items", assignee=self.staff)["items"], [three, two, one])
        scoped = self.read("work-items", {101}, assignee=self.staff, status="open")["items"]
        self.assertEqual(scoped, [three | {"patient_name": None}, two | {"patient_name": None}, one])
        self.assertEqual(self.read("work-items", set(), episode=two["episode_id"], patient="")["items"], [scoped[1]])
        self.assertEqual(self.read("work-items", {101}, patient=two["patient_id"])["items"], [two])
        visit = two["visit_id"]
        self.assertIsNone(self.read("episodes", {101}, visit=visit)["episode"]["patient_name"])
        self.assertEqual(self.read("episodes", {102}, visit=visit)["episode"]["patient_name"], "合成同名")
        specific = self.read("episodes", {101}, visit=visit, patient=two["patient_id"])["episode"]
        self.assertEqual(specific, self.read("episodes", {101}, patient=two["patient_id"])["items"][0])
        self.assertEqual(specific["patient_name"], "合成同名")
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read("episodes", {101}, visit=visit, patient=one["patient_id"])

    def summary(self, registry=REGISTRY):
        return homecare_api.read(self.db, "staff-offboarding", {"actor": str(self.actor), "staff_id": str(self.staff)},
                                 registry=registry)

    def test_offboarding_separates_visits_that_prevent_reassignment_and_preserves_records(self):
        one = self.assignment(101, "09:00")
        two = self.assignment(102, "10:00")
        changed = self.assignment(None, "11:00")
        self.assertNotIn("module_work_items", self.summary(CORE))
        self.assertEqual(self.summary()["module_work_items"], [{"label": "薬局", "open": 3, "unavailable": 0}])
        for row, changes in [(one, {"status": "done", "actual_start_time": "09:00", "actual_end_time": "09:30"}),
                             (two, {"status": "cancelled"}), (changed, {"kind": "pharmacy.delivery"})]:
            visits.update(self.db, REGISTRY, row["visit_id"], changes, expected_version=1, actor=self.actor)
        summary = self.summary()
        self.assertEqual((summary["open_tasks"], summary["upcoming_visits"]), (0, 0))
        self.assertEqual(summary["module_work_items"], [{"label": "薬局", "open": 1, "unavailable": 2}])
        listed = self.read("work-items", assignee=self.staff, status="open")["items"]
        self.assertEqual(listed, [changed | {"visit_kind": "pharmacy.delivery"}, two | {"visit_status": "cancelled"},
                                  one | {"visit_status": "done"}])
        self.assertEqual(self.read("episodes", visit=two["visit_id"])["episode"]["visit_status"], "cancelled")
        visits.update(self.db, REGISTRY, two["visit_id"], {"status": "planned"}, expected_version=2, actor=self.actor)
        episodes.assign_work_item(self.db, one["work_item_id"], self.actor, expected_version=1, actor=self.actor)
        self.assertEqual(self.summary()["module_work_items"], [{"label": "薬局", "open": 1, "unavailable": 1}])
        records.update(self.db, "staff", self.staff, {"active": False}, expected_version=1, actor=self.actor, registry=REGISTRY)
        self.assertEqual(self.read("work-items", assignee=self.staff)["items"], [listed[0], two])

    def test_ledger_without_work_items_keeps_the_core_offboarding_summary(self):
        db = self.ledger(CORE)
        actor = records.create(db, "staff", {"name": "合成管理"}, actor=None, registry=CORE)["staff_id"]
        params = {"actor": str(actor), "staff_id": str(actor)}
        original = homecare_api.read(db, "staff-offboarding", params, registry=CORE)
        self.assertNotIn("module_work_items", original)
        self.assertEqual(homecare_api.read(db, "staff-offboarding", params, registry=REGISTRY), original)
