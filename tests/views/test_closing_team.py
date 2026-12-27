"""Carryover resolves the current individual patient once, before disclosing any review counts."""
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import closing_view
import local_chat_closing as route
import local_chat_homecare as hc


class ClosingTeam(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        self.server = SimpleNamespace(tailnet_host="local.invalid", cmd_int=path, live_ledger=path / "live.db",
                                      homecare=path / "homecare.db", snapshot=path / "snapshot.db",
                                      allowed={1, 2, 3, 4, 5, 6})
        self.handler = SimpleNamespace(server=self.server, user={"staff_id": 7}, _audit=Mock(return_value=True),
                                       _send=Mock(), _error=Mock(), _json=Mock())
        self.server.snapshot.touch()
        with closing(sqlite3.connect(self.server.live_ledger)) as db, db:
            db.executescript("""
                CREATE TABLE patients(project_id PRIMARY KEY,patient_name,project_type,is_archived,fetch_state,karte_id);
                CREATE TABLE messages(message_id PRIMARY KEY,project_id,posted_at_ts,organization,profession,body_text);
                CREATE TABLE daily_closings(close_date,version,unconfirmed_json);
                INSERT INTO patients VALUES(1,'甲','medical',0,'complete',1),(2,'甲','patient',0,'complete',1),
                  (3,'施設','group',0,'complete',3),(4,'失効','medical',0,'forbidden',4),
                  (5,'保留','medical',0,'complete',5),(6,'複数','medical',0,'complete',6),
                  (7,'範囲外','medical',0,'complete',7);
                INSERT INTO messages VALUES(11,1,1,'甲,乙','看護師,保健師','本文'),(12,1,2,NULL,NULL,'本文'),
                  (13,3,3,'施設','介護職','本文'),(14,4,4,'失効','失効','本文'),(15,5,5,NULL,NULL,'本文'),
                  (16,6,6,NULL,NULL,'本文'),(17,7,7,'範囲外','範囲外','本文');
                ALTER TABLE messages ADD COLUMN body_state;
                UPDATE messages SET body_state='deleted',organization='削除',profession='削除' WHERE message_id=12;
            """)
            yesterday = datetime.now(closing_view.JST).date() - timedelta(days=1)
            db.execute("INSERT INTO daily_closings VALUES(?,1,'[11,12,13,14,15,16,17]')", (yesterday.isoformat(),))
        with closing(sqlite3.connect(self.server.homecare)) as db, db:
            db.executescript("""
                CREATE TABLE patient_mcs_links(link_id INTEGER PRIMARY KEY,patient_id,project_id,action,kind);
                CREATE TABLE mcs_chart_reviews(karte_id,project_id);
                INSERT INTO mcs_chart_reviews VALUES(5,5);
                INSERT INTO patient_mcs_links(patient_id,project_id,action,kind) VALUES
                  (101,1,'link','patient_room'),(101,2,'link','patient_room'),(103,3,'link','facility_group'),
                  (104,4,'link','patient_room'),(105,5,'link','patient_room'),(106,6,'link','patient_room'),
                  (107,6,'link','patient_room'),(108,7,'link','patient_room');
            """)

    def read(self):
        route.carryover(self.handler, "")
        self.handler._json.assert_called_once()
        status, answer = self.handler._json.call_args.args
        self.assertEqual(status, 200)
        self.assertEqual(answer["count"], len(answer["items"]))
        return answer["items"]

    def test_visible_personal_posts_share_one_review_and_audit_the_observed_sibling(self):
        review = dict(patient_id=101, count=2, valid_for_seconds=40, valid_until=2000000000)

        def reader(db, snapshot, allowed, *, record_access):
            self.assertTrue(db.in_transaction)
            self.assertEqual(allowed, {1, 2, 3, 5, 6})
            return record_access

        def member_review(db, patients, *, allowed, observe, actor):
            self.assertEqual(actor, 7)
            self.assertEqual(patients, {101})
            self.assertEqual(allowed, {1, 2})
            self.assertTrue(observe(2))
            self.assertFalse(observe(7))
            self.assertFalse(observe(4))
            return {101: review}

        with patch.object(hc, "professional_reader", side_effect=reader), \
                patch("homecare_team_view.member_review", side_effect=member_review) as collect:
            items = self.read()
        collect.assert_called_once()
        self.assertEqual([item["message_id"] for item in items], [11, 12, 13, 14, 15, 16])
        self.assertEqual(items[0], dict(message_id=11, project_id=1, posted_at_ts=1, patient_name="甲",
                                        organization="甲,乙", profession="看護師,保健師",
                                        patient_id=101, member_review=review))
        self.assertEqual(items[1]["member_review"], review)
        self.assertIsNone(items[1]["organization"])
        self.assertIsNone(items[1]["profession"])
        self.assertIsNone(items[3]["organization"])
        self.assertIsNone(items[3]["profession"])
        for item in items[2:]:
            self.assertIsNone(item["patient_id"])
            self.assertIsNone(item["member_review"])
        self.assertNotIn("本文", json.dumps(items, ensure_ascii=False))
        self.handler._audit.assert_called_once_with("view", "closing_carryover", patients=[1, 2, 3, 4, 5, 6], outcome="ok")

    def test_unpublished_snapshot_preserves_posts_without_guessing_review_counts(self):
        self.server.snapshot.unlink()
        self.server.allowed = {1}
        items = self.read()
        self.assertEqual([(i["patient_id"], i["member_review"]) for i in items], [(101, None)] * 2)
        self.handler._audit.assert_called_once_with("view", "closing_carryover", patients=[1], outcome="ok")

    def test_empty_scope_never_opens_the_patient_ledger(self):
        self.server.allowed = set()
        self.server.homecare.unlink()
        self.assertEqual(self.read(), [])

    def test_failed_audit_withholds_all_fields(self):
        self.handler._audit.return_value = False
        with patch("homecare_team_view.member_review", return_value={}):
            route.carryover(self.handler, "")
        self.handler._json.assert_not_called()
        self.handler._error.assert_called_once_with(503, "access_log_unavailable")

    def test_no_session_cannot_read_any_posts(self):
        self.handler.user = None
        route.carryover(self.handler, "")
        self.handler._send.assert_called_once_with(403)
        self.handler._json.assert_not_called()
