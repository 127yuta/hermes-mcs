"""The chat visit picker reads only the scoped register-to-room map from the people route."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import homecare_links
import homecare_team
import homecare_testkit as kit
import homecare_visits
import ledger
import local_chat_access
import mcs_local_chat as server


class PeopleChatLinks(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "care.db"
        db = self.enterContext(closing(kit.connect(path)))
        actor, self.pair = kit.staff_and_patient(db)
        self.actor = actor
        self.shared, self.peer, self.paused, self.missing, self.conflict = [
            kit.patient(db, actor)["patient_id"] for _ in range(5)]
        with db:
            db.executemany("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,registered_patient_id,"
                           "created_at,hold_reason) VALUES(?,?,?,?,1,?)", [
                               (11, 71, "medical", self.pair, None), (22, 71, "patient", None, None),
                               (33, 72, "medical", self.paused, "inactive"), (55, 73, "medical", self.conflict, None)])
        for pid in (self.shared, self.peer):
            homecare_links.link(db, pid, 44, kind="facility_group", actor=actor)
        for pid in (self.shared, self.pair):
            homecare_team.assign(db, kit.REGISTRY, pid, actor, "pharmacy.primary_pharmacist",
                                 expected_assignments=[], actor=actor)
        with closing(ledger.Ledger(str(root / "source.db"))) as store, store.db as source:
            source.executemany("INSERT INTO patients(project_id,patient_name,project_type,karte_id,fetch_state) "
                               "VALUES(?,?,?,?,'complete')", [
                                   (11, "合成 甲", "medical", 71), (22, "合成 甲", "patient", 71),
                                   (33, "合成 乙", "medical", 72), (44, "合成 施設", "group", None),
                                   (55, "合成 丙", "medical", 73), (66, "合成 丁", "patient", 73),
                                   (77, "合成 未登録", "medical", 74)])
        snapshot = ledger.publish_snapshot(str(root / "source.db"), str(root / "published"))
        self.handler = SimpleNamespace(server=SimpleNamespace(homecare=path, homecare_registry=kit.REGISTRY,
                                                             snapshot=snapshot), user={"staff_id": actor})

    def read(self, query, launch=None):
        allowed, patients = server.ChatHandler._read_scope(self.handler, "people", query, launch)
        app = self.handler.server
        return server.response(app.snapshot, allowed, "people", query, homecare_path=app.homecare,
                               patient_ids=patients, launch_scope=launch)

    def compare(self, query="", launch=None):
        full = self.read(query, launch)
        request = "view=chat_links" + ("&" + query if query else "")
        with patch.object(homecare_visits, "next_planned_dates", side_effect=AssertionError("schedule read")), \
                patch.object(homecare_links, "snapshot_pairs", wraps=homecare_links.snapshot_pairs) as pairs:
            result = self.read(request, launch)
        pairs.assert_called_once()
        self.assertEqual(result["snapshot"], full["snapshot"])
        keys = ("patient_id", "project_id", "mcs_state", "link_kind")
        expected = [{key: row[key] for key in keys} for row in full["items"] if row["patient_id"] is not None]
        self.assertCountEqual(result["items"], expected)
        project, rooms, searched = server.read_subject("people", request, result)
        self.assertIsNone(project)
        self.assertFalse(searched)
        self.assertCountEqual(rooms, {row["project_id"] for row in expected if row["project_id"] is not None})
        audit = local_chat_access.fields("people", request, project, rooms)
        self.assertEqual(audit["shown"], len(rooms))
        return {row["patient_id"]: (row["project_id"], row["mcs_state"], row["link_kind"]) for row in expected}

    def test_all_witnesses_and_scopes(self):
        shared = (44, "in_scope", "facility_group")
        held = (None, "on_hold", None)
        self.assertEqual(self.compare(), {
            self.pair: (11, "in_scope", "patient_room"), self.paused: held, self.conflict: held,
            self.shared: shared, self.peer: shared, self.missing: (None, "missing", None)})
        self.assertEqual(self.compare(launch={55})[self.conflict], (55, "in_scope", "patient_room"))
        self.assertEqual(self.compare(launch=set())[self.pair], (None, "out_of_scope", None))
        mine = f"scope=mine&actor={self.actor}"
        self.assertEqual(self.compare(mine, {22, 44}),
                         {self.pair: (22, "in_scope", "patient_room"), self.shared: shared})
        self.assertEqual(self.compare(mine, {44})[self.pair], (None, "out_of_scope", None))
        with self.assertRaisesRegex(ValueError, "bad_scope"):
            self.read(f"view=chat_links&scope=mine&actor={self.actor + 1}")

    def test_no_individual_lookups_or_search_options(self):
        for query in ["view=", "view=unknown", "view=chat_links&view=chat_links",
                      *("view=chat_links&" + field for field in
                        ("patient=1", "patient_id=1", "project=11", "q=x", "filter=mine", "sort=name", "cursor="))]:
            with self.subTest(query=query), self.assertRaisesRegex(ValueError, "bad_arguments"):
                server.response(None, None, "people", query)
        with self.assertRaisesRegex(ValueError, "bad_arguments"):
            server.response(None, None, "patients", "view=chat_links")
        with self.assertRaisesRegex(ValueError, "bad_scope"):
            server.response(None, None, "people", "view=chat_links&scope=mine")
