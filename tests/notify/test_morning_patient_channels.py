"""Synthetic morning visits for paired MCS channels, including stored and scoped summaries."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import homecare_catalog
import homecare_links
import homecare_mcs_import
import homecare_records
import homecare_store
import homecare_visits
import ledger
import mcs_queries
import notify_digest
import notify_homecare
import notify_morning_brief as morning
import notify_periodic_summary as summary
import patient_channels
import periodic_summary_view


class MorningChannelTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.store = ledger.Ledger(str(root / "ledger.db"))
        self.addCleanup(self.store.close)
        self.db = self.store.db
        self.slot = datetime(2026, 1, 2, 8, tzinfo=mcs_queries.JST)
        self.now = self.slot.timestamp()
        with self.db:
            self.db.executemany("""INSERT INTO patients(project_id,patient_name,project_type,karte_id)
                                 VALUES(?,'合成 訪問',?,71)""", [(11, "medical"), (22, "patient")])
            self.db.executemany("""INSERT INTO requests(project_id,source_message_id,source_hash,title,due_date,
                                 status,revision,created_at,updated_at) VALUES(?,1,?,'合成',?,'open',1,0,0)""",
                                [(11, "1" * 64, "2026-01-01"), (22, "2" * 64, "2026-01-02")])
        self.path = root / "data" / "homecare.db"
        registry = homecare_catalog.registry(["pharmacy"])
        hc = homecare_store.connect(self.path, registry.modules)
        self.addCleanup(hc.close)
        homecare_mcs_import.sync(hc, patient_channels.rooms(self.db, None), registry=registry, generation="test")
        actor = homecare_records.create(hc, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                                        actor=None, registry=registry)["staff_id"]
        with homecare_store.transaction(hc):
            homecare_visits.create_tx(hc, registry, {"patient_id": homecare_links.patient_of(hc, 11),
                                      "visit_date": "2026-01-02", "kind": "pharmacy.home_visit", "staff_id": actor},
                                      actor=actor)
        self.enterContext(patch.object(notify_homecare, "open_readonly",
                                       side_effect=lambda: (homecare_store.connect_readonly(self.path), "ok")))

    def snapshot(self, allowed=None):
        return morning.snapshot(self.db, {}, self.now - 100, self.now,
                                ok=None if allowed is None else allowed.__contains__)

    def test_visit_survives_on_either_side_and_is_never_counted_twice(self):
        for allowed, ids in [(None, [11, 22]), ({11}, [11]), ({22}, [22])]:
            item, = self.snapshot(allowed)["today_visits"]["items"]
            self.assertEqual(morning.visit_projects(item), ids)
            self.assertEqual(item["project_id"], ids[0])
            self.assertEqual(item["counts"], {"late": int(11 in ids), "due": int(22 in ids), "urgent": 0, "recent": 0})
        self.assertEqual(self.snapshot(set())["today_visits"]["items"], [])
        with self.db:
            self.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=22")
        visit, = self.snapshot()["today_visits"]["items"]
        self.assertEqual(morning.visit_projects(visit), [11])
        self.assertNotIn("due_task", visit["flags"])
        with self.db:
            self.db.execute("UPDATE patients SET is_archived=0")
            self.db.execute("UPDATE requests SET due_date='2026-01-03' WHERE project_id=22")
        visit, = self.snapshot()["today_visits"]["items"]
        self.assertEqual(morning.visit_projects(visit), [11])

    def test_morning_visit_scope_and_placements_use_the_collection_before_the_board_refreshes(self):
        brief = summary._brief_from_snapshot(self.snapshot())
        record = {"entries": [], "morning_brief": {"visits": brief["visits"]}}
        self.assertEqual(set(summary._homecare_places(record, self.now, mcs_db=self.db)[0]), {11, 22})
        with self.db:
            self.db.execute("UPDATE patients SET karte_id=72 WHERE project_id=22")
        visit, = self.snapshot()["today_visits"]["items"]
        self.assertEqual(morning.visit_projects(visit), [11])
        self.assertEqual(visit["counts"]["due"], 0)
        self.assertEqual(self.snapshot({22})["today_visits"]["items"], [])
        self.assertEqual(set(summary._homecare_places(record, self.now, mcs_db=self.db)[0]), {11})
        self.assertEqual(notify_digest.scope_projects(self.db, notify_digest.parse_scope("home")), {11})
        with self.db:
            self.db.execute("UPDATE patients SET karte_id=71,patient_name='合成 別人' WHERE project_id=22")
        self.assertEqual(self.snapshot()["today_visits"]["items"], [])
        with self.db:
            self.db.execute("UPDATE patients SET patient_name='合成 訪問' WHERE project_id=22")
        visit, = self.snapshot()["today_visits"]["items"]
        self.assertEqual(morning.visit_projects(visit), [11, 22])

    def test_stored_brief_refilters_the_source_counts_before_display_and_archive(self):
        brief = summary._brief_from_snapshot(self.snapshot())
        self.assertNotIn("patient_id", json.dumps(brief))
        record = {"slot": self.slot.isoformat(), "until": self.now, "total": 0, "own": None, "other": 0,
                  "entries": [], "attachment_only": 0, "morning_brief": brief}
        self.assertEqual(summary.record_project_ids({"entries": [], "morning_brief": {"visits": brief["visits"]}}),
                         [11, 22])
        with self.db:
            artifact = self.store.artifact_add_tx(summary.KIND, json.dumps(record))
        for allowed, ids in [(None, [11, 22]), ({11}, [11]), ({22}, [22]), (set(), [])]:
            result = periodic_summary_view.summaries(SimpleNamespace(db=self.db, meta={}), allowed)
            self.assertEqual(periodic_summary_view.listed_projects(result), ids)
            rows = result["items"][0]["morning_brief"]["rows"]
            self.assertEqual(len(rows), int(bool(ids)))
            if ids:
                self.assertEqual(rows[0]["kind"], "visit")
                self.assertEqual(rows[0]["project_id"], ids[0])
                self.assertEqual("期限切れ" in rows[0]["reason"], 11 in ids)
                self.assertEqual("本日期限" in rows[0]["reason"], 22 in ids)
        payload = {"record_id": artifact, "render": {}, "project_ids": [11, 22]}
        archived = summary.payload_without_archived(self.db, payload, {11})
        self.assertEqual(archived["project_ids"], [22])
        self.assertIn("本日期限", archived["text"])
        self.assertNotIn("期限切れ", archived["text"])
        self.assertEqual(archived["text"].count("📅"), 1)
        both = summary.payload_without_archived(self.db, archived, {22})
        self.assertNotIn("📅", both["text"])

    def test_digest_filters_a_prepared_snapshot_and_preserves_old_visit_rows(self):
        snap = self.snapshot()
        legacy = {"project_id": 11, "visit_time": "10:00", "flags": ["recent_post"], "counts": {"recent": 1}}
        self.assertEqual(list(morning.visible_visits([legacy], {11}.__contains__)), [legacy])
        self.assertEqual(list(morning.visible_visits([legacy], {22}.__contains__)), [])
        for allowed in ({11}, {22}, {11, 22}):
            shown = set()
            parts = notify_digest.build(self.db, {}, self.now - 100, self.now, private=True,
                                        allowed=allowed, shown=shown, snapshot_data=snap)
            self.assertEqual(shown, allowed)
            text = notify_digest.parts_text(parts, "plain")
            self.assertEqual(text.count("本日訪問・要確認（1人）"), 1)
            line, = [line for line in text.splitlines() if "時刻未定" in line]
            self.assertEqual("期限切れタスク" in line, 11 in allowed)
            self.assertEqual("本日期限タスク" in line, 22 in allowed)

    def test_malformed_contribution_never_falls_back_to_the_combined_total(self):
        row, = self.snapshot()["today_visits"]["items"]
        row["sources"][0]["counts"] = {"late": "unknown"}
        self.assertEqual(list(morning.visible_visits([row], {11}.__contains__)), [])
        other, = morning.visible_visits([row], {11, 22}.__contains__)
        self.assertEqual(morning.visit_projects(other), [22])
        self.assertEqual((other["counts"]["late"], other["counts"]["due"]), (0, 1))
        self.assertNotIn("late_task", other["flags"])
