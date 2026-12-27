"""The bundle generator only sees a temporary, handwritten fictional chat fixture."""
from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest
import uuid


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/synthetic_seed.py"
spec = importlib.util.spec_from_file_location("synthetic_seed", SCRIPT)
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)
fixture_spec = importlib.util.spec_from_file_location("careboard_fixture", Path(__file__).with_name("careboard_fixture.py"))
fixture = importlib.util.module_from_spec(fixture_spec)
fixture_spec.loader.exec_module(fixture)


class SyntheticSeed(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "fixture/public/ledger-snapshot.db"
        self.path.parent.mkdir(parents=True)
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        fixture.fill_seed(self.db)

    def freeze(self):
        original = self.db.serialize()
        self.path.write_bytes(original)
        result = seed.seed_bytes(self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        seed.validate_seed(result)
        return result

    def test_different_clocks_and_history_produce_one_reusable_database(self):
        first = self.freeze()
        self.db.executescript("""
            PRAGMA secure_delete=OFF;
            INSERT INTO notify_outbox VALUES('discarded synthetic value');
            DELETE FROM notify_outbox;
            UPDATE messages SET first_seen=123.45, updated_seen=456+message_id;
            UPDATE artifacts SET created_at=456.789+artifact_id;
            UPDATE message_revisions SET observed_at=50+seq;
            UPDATE message_metadata SET checked_at=112;
            UPDATE ledger_relation_recount SET counted_at=15;
            UPDATE cloud_usage_guard SET audited_at=17;
        """)
        with self.db:
            self.db.execute("UPDATE snapshot_meta SET generation_id=?,generated_at=900", (str(uuid.uuid4()),))
        self.assertEqual(self.freeze(), first)
        self.assertNotIn(b"discarded synthetic value", first)
        self.db.deserialize(first)
        self.assertEqual(self.freeze(), first)
        self.assertEqual(self.db.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'example'").fetchone(), (9,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM artifacts WHERE content='合成結果'").fetchone(), (19,))
        seen = self.db.execute("SELECT first_seen,updated_seen FROM messages WHERE message_id=7").fetchone()
        self.assertEqual(tuple(r[0] for r in self.db.execute("SELECT observed_at FROM message_revisions ORDER BY seq")), seen)
        events = self.db.execute("SELECT created_at FROM artifacts ORDER BY artifact_id").fetchall()
        published, = self.db.execute("SELECT generated_at FROM snapshot_meta").fetchone()
        self.assertLess(seen[0], events[0][0])
        self.assertLess(events[14][0], seen[1])
        self.assertLess(seen[1], events[15][0])
        self.assertLess(events[-1][0], published)

    def test_optional_search_index_is_not_part_of_the_seed(self):
        first = self.freeze()
        generation, = self.db.execute("SELECT generation_id FROM snapshot_meta").fetchone()
        with self.db:
            self.db.execute("CREATE TABLE search_text_index(singleton INTEGER PRIMARY KEY CHECK(singleton=1),"
                            "format INTEGER NOT NULL,fold TEXT NOT NULL,generation_id TEXT NOT NULL,"
                            "state TEXT NOT NULL,elapsed_s REAL)")
            self.db.execute("INSERT INTO search_text_index VALUES(1,0,'',?,'skipped_small',0.1)",
                            (generation,))
        self.assertEqual(self.freeze(), first)
        self.db.deserialize(first)
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'search_text%'").fetchone())

    def test_content_changes_have_a_new_identity_and_tampering_is_detected(self):
        original = self.freeze()
        with self.db:
            self.db.execute("UPDATE artifacts SET content='変更した合成結果' WHERE artifact_id=17")
        updated = self.freeze()
        self.assertNotEqual(original, updated)
        self.db.deserialize(original)
        before = self.db.execute("SELECT generation_id FROM snapshot_meta").fetchone()
        self.db.deserialize(updated)
        self.assertNotEqual(before, self.db.execute("SELECT generation_id FROM snapshot_meta").fetchone())
        with self.db:
            self.db.execute("UPDATE artifacts SET content='合成結果'")
        with self.assertRaisesRegex(ValueError, "invalid_seed_generation"):
            seed.validate_seed(self.db.serialize())

    def test_the_approved_fiction_is_required_besides_a_consistent_identity(self):
        approved = fixture.approved_seed()
        seed.verify_public_seed(approved)
        with self.assertRaisesRegex(ValueError, "invalid_seed_generation"):
            seed.verify_public_seed(fixture.published_fixture())
        self.db.deserialize(approved)
        with self.db:
            self.db.execute("UPDATE artifacts SET content='変更した合成結果' WHERE artifact_id=1")
        with self.assertRaisesRegex(ValueError, "unexpected_seed_content"):
            seed.verify_public_seed(self.freeze())

    def test_the_admission_example_is_bound_to_its_post_and_room(self):
        self.db.deserialize(fixture.approved_seed())
        self.assertEqual(self.db.execute("SELECT project_id, body_text FROM messages WHERE message_id=9").fetchall(),
                         [(103, "テストさくらさんは入院中です。入院日は確認中です。")])
        with self.db:
            self.db.execute("UPDATE messages SET body_text='入院の予定はありません。' WHERE message_id=9")
        with self.assertRaisesRegex(ValueError, "unexpected_seed_content"):
            seed.verify_public_seed(self.freeze())

    def test_demo_omits_its_file_identity_and_rejects_any_roster_state(self):
        original = fixture.published_fixture()
        for project in (-1, -2, 101):
            with self.subTest(project=project):
                self.db.deserialize(original)
                self.assertIsNone(self.db.execute("SELECT 1 FROM member_directory_state").fetchone())
                with self.db:
                    self.db.execute("INSERT INTO member_directory_state(project_id,digest) VALUES(?,?)",
                                    (project, "a" * 64))
                self.path.write_bytes(self.db.serialize())
                with self.assertRaisesRegex(ValueError, "^unexpected_seed_table$"):
                    seed.seed_bytes(self.path)

    def test_reject_other_sources_without_revealing_contents(self):
        for statement in ("UPDATE patients SET patient_name='synthetic-other' WHERE project_id=101",
                          "UPDATE messages SET organization='synthetic-other' WHERE message_id=9",
                          "UPDATE messages SET posted_at_ts=NULL WHERE message_id=7",
                          "UPDATE attachments SET local_path='synthetic-other'",
                          "INSERT INTO notify_outbox VALUES('synthetic-other')",
                          "DELETE FROM artifacts WHERE artifact_id=1"):
            with self.subTest(statement=statement):
                self.db.execute(statement)
                self.path.write_bytes(self.db.serialize())
                self.db.rollback()
                with self.assertRaisesRegex(ValueError, "^unexpected_seed_(identity|table)$"):
                    seed.seed_bytes(self.path)

    def test_invalid_or_linked_files_and_corruption_are_refused(self):
        source = self.path.parent.parent / "other.db"
        source.write_bytes(self.db.serialize())
        self.path.symlink_to(source)
        for path in (source, self.path):
            with self.assertRaisesRegex(ValueError, "unexpected_seed_path"):
                seed.seed_bytes(path)
        self.path.unlink()
        data = self.freeze()
        self.db.deserialize(data)
        root, = self.db.execute("SELECT rootpage FROM sqlite_schema WHERE name='messages'").fetchone()
        broken = bytearray(data)
        broken[(root - 1) * self.db.execute("PRAGMA page_size").fetchone()[0]] = 0
        for invalid in (b"not SQLite", data[:-1], data + b"extra", bytes(broken)):
            with self.assertRaises(ValueError):
                seed.validate_seed(invalid)

    def test_clock_replacement_does_not_invoke_or_drop_application_triggers(self):
        self.db.execute("""CREATE TRIGGER clock_update AFTER UPDATE OF first_seen ON messages
                           BEGIN UPDATE artifacts SET content='合成の更新' WHERE artifact_id=1; END""")
        self.db.deserialize(self.freeze())
        query = "SELECT content FROM artifacts WHERE artifact_id=1"
        self.assertEqual(self.db.execute(query).fetchone(), ("合成結果",))
        self.db.execute("UPDATE messages SET first_seen=0 WHERE message_id=1")
        self.assertEqual(self.db.execute(query).fetchone(), ("合成の更新",))


if __name__ == "__main__":
    unittest.main()
