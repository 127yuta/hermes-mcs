"""Patient-facing readers must all reject an ambiguous link on the newest summary."""
import sqlite3
from types import SimpleNamespace
import unittest

import notify_patient_summary
import read_model
import view_status


class SummaryScope(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE patients (project_id INTEGER, karte_id INTEGER, karte_summary_failed_at REAL);
            CREATE TABLE artifacts (artifact_id INTEGER PRIMARY KEY, kind TEXT, project_id INTEGER,
                                    content TEXT, meta TEXT);
            INSERT INTO patients VALUES (1, 7, NULL);
        """)
        self.db = db

    def test_ambiguous_link_cannot_publish_the_comment_or_reuse_a_previous_row(self):
        db = self.db
        for meta, valid in (
            ('{"karte_id":7,"fetched_at":1}', True),
            ('{"karte_id":8,"karte_id":7,"fetched_at":1}', False),
            ('{"karte_id":7,"karte_id":8,"fetched_at":1}', False),
            ('{"karte_id":7,"karte_id":7,"fetched_at":1}', False),
            ('{"karte_id":7,"fetched_at":1}', True),
        ):
            with self.subTest(meta=meta):
                db.execute("INSERT INTO artifacts(kind,project_id,content,meta) VALUES ('karte_summary',1,?,?)",
                           ('{"comment":"合成記録","empty":false}', meta))
                card = notify_patient_summary.karte_summary_status(db, 1)
                detail, = read_model._project_metadata(db, "detail", 1, None)["records"]
                status = view_status.karte_summary_state(SimpleNamespace(db=db), 1)
                self.assertEqual(card["state"], "present" if valid else "unknown")
                self.assertEqual(detail["state"], "reported" if valid else "unknown")
                self.assertEqual(status, (1, False) if valid else (None, None))
                expected = "合成記録" if valid else None
                self.assertEqual(card["comment"], expected)
                self.assertEqual(detail.get("comment"), expected)

    def test_missing_empty_and_contradictory_original_are_distinct(self):
        db = self.db
        for raw, state, status in (
            (None, "not_fetched", (None, None)),
            ('{"empty":true,"comment":null}', "empty", (1, True)),
            ('{"empty":false,"comment":"合成記録","updater":["合成"]}', "present", (1, False)),
            ('{"empty":true,"comment":"合成記録"}', "unknown", (None, None)),
            ('{"empty":false,"comment":null}', "unknown", (None, None)),
            ('{"empty":1,"comment":"合成記録"}', "unknown", (None, None)),
        ):
            with self.subTest(raw=raw):
                if raw is not None:
                    db.execute("INSERT INTO artifacts(kind,project_id,content,meta) VALUES ('karte_summary',1,?,?)",
                               (raw, '{"karte_id":7,"fetched_at":1}'))
                card = notify_patient_summary.karte_summary_status(db, 1)
                self.assertEqual(card["state"], state)
                self.assertEqual(card["comment"], "合成記録" if state == "present" else None)
                self.assertIsNone(card["updater_profession"])
                self.assertEqual(view_status.karte_summary_state(SimpleNamespace(db=db), 1), status)
