"""No delivery. Check audience and grouping decisions against two synthetic databases."""
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import homecare_catalog
import homecare_links
import homecare_mcs_import
import homecare_records
import homecare_store
import ledger
import notify_assignment
import notify_batch
import notify_cards
import notify_homecare
import notify_render
import patient_channels


class ChannelDeliveryTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = self.enterContext(closing(ledger.Ledger(str(root / "source.db"))))
        self.db = self.store.db
        path = root / "care.db"
        registry = homecare_catalog.registry(["pharmacy"])
        self.hc = self.enterContext(closing(homecare_store.connect(path, registry.modules)))
        self.enterContext(patch.object(notify_homecare, "open_readonly",
                                       side_effect=lambda: (homecare_store.connect_readonly(path), "ok")))
        with self.db:
            self.db.executemany("INSERT INTO patients(project_id,project_type,karte_id,patient_name) VALUES(?,?,?,?)",
                                [(11, "medical", 71, "合成 あお"), (22, "patient", 71, "合成 あお"),
                                 (33, "medical", 72, "合成 みどり")])
        homecare_mcs_import.sync(self.hc, patient_channels.rooms(self.db, None), registry=registry, generation="test")
        actor = homecare_records.create(self.hc, "staff", {"name": "合成 担当", "qualifications": ["pharmacy.pharmacist"]},
                                        actor=None, registry=registry)["staff_id"]
        first = homecare_links.patient_of(self.hc, 11)
        second = homecare_links.patient_of(self.hc, 33)
        with self.hc:
            self.hc.execute("INSERT INTO facilities(name,created_at,updated_at) VALUES('合成ホーム',1,1)")
            self.hc.execute("INSERT INTO facility_units(facility_id,name,created_at,updated_at) VALUES(1,'合成棟',1,1)")
            self.hc.executemany("INSERT INTO patient_residencies(patient_id,facility_id,unit_id,started_on)"
                                " VALUES(?,1,1,'2020-01-01')", [(first,), (second,)])
            self.hc.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) "
                            "VALUES(?,?,'pharmacy.pharmacist',1,?)", (first, actor, actor))
            self.hc.execute("INSERT INTO staff_identities(staff_id,kind,external_id,verified_by,verified_at) "
                            "VALUES(?,'discord_user','synthetic',?,1)", (actor, actor))
        target = {"profile": "mcs", "application_id": "synthetic-a", "guild_id": "synthetic-g", "channel_id": "shared"}
        self.cfg = {"notify": {"interactive": "discord", "discord": target,
                               "routes": [{**target, "transport": "discord", "route_id": "assigned", "channel_id": "own"}],
                               "assignment": {"enabled": True, "shared": "keep", "routes": {"discord:synthetic": "assigned"}},
                               "batch": {"enabled": True, "grouping": "unit"}}}
        self.card = {"kind": "thread", "route_id": "assigned", "project_id": 22, "anchor_key": "{}"}
        self.batch = {**self.card, "route_id": "default", "anchor_key": json.dumps(
            {"batch_message_ids": [1, 2], "batch_groups": {"11": [1], "22": [2]}})}

    def routes(self, pid):
        return {route["route_id"] for route in notify_cards._event_routes(
            self.db, self.cfg, {"kind": "new_messages", "project_id": pid}, {"message_ids": []})}

    def group(self, pid):
        return notify_batch.residency_group(self.cfg, pid, today="2026-01-02", mcs_db=self.db)

    def test_one_room_lookup_matches_bulk_in_both_directions_and_during_review(self):
        def check():
            for source in (None, self.db):
                rows = homecare_links.current_rows(self.hc, mcs_db=source)
                for project in (11, 22, 33, 44, 45, 99):
                    for kind in (None, "patient_room", "facility_group"):
                        expected = sorted(r["patient_id"] for r in rows if r["project_id"] == project
                                          and (kind is None or r["kind"] == kind))
                        self.assertEqual(homecare_links.patients_of(self.hc, project, kind=kind, mcs_db=source),
                                         expected, (project, kind, source is not None))

        registry = homecare_catalog.registry(["pharmacy"])
        with self.db:
            self.db.execute("INSERT INTO patients(project_id,project_type,patient_name) VALUES(44,'group','合成施設')")
        for name in ("合成 入居者甲", "合成 入居者乙"):
            pid = homecare_records.create(self.hc, "patient", {"name": name, "phone": "000"},
                                          actor=1, registry=registry)["patient_id"]
            homecare_links.link(self.hc, pid, 44, actor=1, kind="facility_group")
        first = homecare_links.patient_of(self.hc, 11)
        check()
        homecare_links.unlink(self.hc, first, 22, actor=1)
        check()
        homecare_links.link(self.hc, first, 22, actor=1)
        check()
        with self.db:
            self.db.execute("UPDATE patients SET karte_id=99 WHERE project_id=22")
            self.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=44")
            self.db.execute("INSERT INTO patients(project_id,project_type,karte_id,patient_name) "
                            "VALUES(45,'medical',72,'合成 みどり')")
        self.assertEqual(homecare_links.patients_of(self.hc, 44, mcs_db=self.db), [])
        check()
        homecare_mcs_import.sync(self.hc, patient_channels.rooms(self.db, None), registry=registry, generation="changed")
        self.assertEqual(homecare_links.holds(self.hc), {22: "identity_changed", 33: "ambiguous"})
        check()

    def test_changed_chart_drops_the_previous_assignee_and_facility_before_board_sync(self):
        self.assertEqual(self.routes(22), {"assigned", "default"})
        self.assertTrue(notify_assignment.card_may_update(self.cfg, self.card, mcs_db=self.db))
        self.assertEqual(self.group(22), ("unit", 1))
        self.assertEqual(notify_render.batch_residency_names(self.db, self.batch), ("合成ホーム", "合成棟", 2))
        with self.db:
            self.db.execute("UPDATE patients SET karte_id=99 WHERE project_id=22")
        self.assertEqual(self.routes(22), {"default"})
        self.assertFalse(notify_assignment.card_may_update(self.cfg, self.card, mcs_db=self.db))
        self.assertTrue(notify_assignment.card_may_update(self.cfg, self.batch, mcs_db=self.db))
        self.assertIsNone(self.group(22))
        self.assertEqual(notify_render.batch_residency_names(self.db, self.batch), (None, None, 2))
        self.assertEqual(notify_render.thread_heading(self.db, self.batch), "💬 まとめ配信")
        self.assertEqual(self.routes(11), {"assigned", "default"})
        self.assertEqual(self.group(11), ("unit", 1))
        self.assertEqual(homecare_links.holds(self.hc), {})
        self.assertEqual(homecare_links.patient_of(self.hc, 11), homecare_links.patient_of(self.hc, 22))
        with self.db:
            self.db.execute("UPDATE patients SET karte_id=71 WHERE project_id=22")
        self.assertTrue(notify_assignment.card_may_update(self.cfg, self.card, mcs_db=self.db))

    def test_a_shared_unit_or_facility_must_cover_every_current_resident(self):
        card = {**self.batch, "anchor_key": json.dumps({"batch_message_ids": [1, 3],
                                                       "batch_groups": {"11": [1], "33": [3]}})}
        second = homecare_links.patient_of(self.hc, 33)
        self.assertEqual(notify_render.batch_residency_names(self.db, card), ("合成ホーム", "合成棟", 2))
        with self.hc:
            self.hc.execute("UPDATE patient_residencies SET unit_id=NULL WHERE patient_id=?", (second,))
        self.assertEqual(notify_render.batch_residency_names(self.db, card), ("合成ホーム", None, 2))
        with self.hc:
            self.hc.execute("UPDATE patient_residencies SET ended_on='2021-01-01' WHERE patient_id=?", (second,))
        self.assertEqual(notify_render.batch_residency_names(self.db, card), (None, None, 2))

    def test_office_default_never_resolves_an_inactive_or_ambiguous_room(self):
        self.cfg["notify"]["assignment"]["shared"] = "replace"

        def targets(pid, always=False):
            return {route["route_id"] for route in notify_assignment.routes_for_event(
                self.cfg, pid, always_pass=always, mcs_db=self.db)}

        self.assertEqual(targets(33), {"assigned"})
        self.assertEqual(targets(33, always=True), {"assigned", "default"})
        self.assertIsNone(notify_assignment.assigned_route_id(self.cfg, 33, office_default=False, mcs_db=self.db))
        with self.db:
            self.db.execute("UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=33")
            self.db.execute("UPDATE patients SET patient_name='合成 別人' WHERE project_id=22")
        for project in (11, 22, 33):
            self.assertEqual(targets(project), {"default"})
            self.assertIsNone(notify_assignment.assigned_route_id(self.cfg, project, mcs_db=self.db))
            self.assertIsNone(self.group(project))
        self.cfg["notify"]["assignment"]["enabled"] = False
        self.assertEqual(self.routes(33), {"default"})

    def test_changed_room_cannot_enter_the_former_patients_waiting_facility_batch(self):
        self.cfg["notify"]["assignment"]["enabled"] = False
        settings = notify_batch.settings(self.cfg)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            first = notify_batch.merge_messages(self.store, self.db, 11, [1], 1700000000, settings, self.cfg)
            self.db.execute("UPDATE patients SET karte_id=99 WHERE project_id=22")
            second = notify_batch.merge_messages(self.store, self.db, 22, [2], 1700000001, settings, self.cfg)
        self.assertNotEqual(first, second)
        payloads = [json.loads(row[0]) for row in self.db.execute("SELECT payload FROM notify_outbox ORDER BY event_id")]
        self.assertEqual([p["group"] for p in payloads], [["unit", 1], ["patient", 22]])
        self.assertEqual([p["groups"] for p in payloads], [{"11": [1]}, {"22": [2]}])
