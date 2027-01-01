"""Exercise retained results only in synthetic ledgers, including a restore to another temporary file."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import inference_baseline as archive
import inference_version
from ledger import Ledger
import patient_context_refresh_state as state


class ContextHistoryLifecycle(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "ledger.db"
        self.ledger = self.enterContext(closing(Ledger(str(self.path))))
        self.db = self.ledger.db
        with self.db:
            self.db.executemany("INSERT INTO patients(project_id,karte_id,project_type,patient_name) "
                                "VALUES(?,71,?,'合成 検証')", [(11, "medical"), (22, "patient")])
            self.db.executemany("INSERT INTO messages(message_id,project_id,posted_at_ts,body_text,body_state,content_hash) "
                                "VALUES(?,?,1700000000,'合成の投稿','full',?)", [(1, 11, "a" * 64), (2, 22, "b" * 64)])

    def history(self, db=None):
        return [tuple(row) for row in (db or self.db).execute(
            "SELECT * FROM artifacts WHERE kind IN (" + ",".join("?" * len(archive.KINDS)) +
            ") ORDER BY artifact_id", archive.KINDS)]

    def overview(self, text, pid=11):
        with self.db:
            return state._replace(self.ledger, state.KIND, pid, {"summary": text},
                                  {"published": True, "model": "synthetic"})

    def test_replay_checks_both_original_id_and_slot_before_creating_a_second_copy(self):
        self.overview("first")
        second = self.overview("second")
        original = self.db.execute("SELECT * FROM artifacts WHERE artifact_id=?", (second,)).fetchone()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for _ in range(2):
                copies = archive.retain_context_tx(self.db, archive.OVERVIEW, 11, [original])
                self.assertEqual(len(copies), 2)
        before = self.history()
        for field in ("slot", "artifact_id"):
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
                self.db.execute("UPDATE artifacts SET meta=json_set(meta,?,'wrong') WHERE kind=?",
                                ("$." + field, archive.HISTORY_OVERVIEW))
                state._replace(self.ledger, state.KIND, 11, {"summary": "third"}, {"published": True})
            self.assertEqual(self.history(), before)
            self.assertEqual(state._shown_row(self.db, 11)[0], second)

    def test_duplicate_inserted_by_a_later_write_cannot_pass_the_commit_check(self):
        self.overview("first")
        second = self.overview("second")
        self.db.execute(f"""CREATE TEMP TRIGGER duplicate_history AFTER INSERT ON artifacts
            WHEN NEW.kind='{state.PROGRESS}' BEGIN
            INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at)
            SELECT kind,project_id,message_id,content,model,meta,created_at FROM artifacts
            WHERE kind='{archive.HISTORY_OVERVIEW}'; END""")
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
            self.db.execute("BEGIN IMMEDIATE")
            with archive.verify_displacements(self.db):
                state._replace(self.ledger, state.KIND, 11, {"summary": "third"}, {"published": True})
                state._replace(self.ledger, state.PROGRESS, 11, {"cursor": 1}, {})
        self.assertEqual(state._shown_row(self.db, 11)[0], second)
        self.assertEqual(len(self.history()), 1)

    def displace(self, pid=11, mid=1):
        """Retire two generations from one room, leaving no current result."""
        copies = []
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for n in (1, 2):
                meta = {inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
                        "source_key": mid, "source_sig": str(n) * 64, "published": True,
                        "unit_key": "unit", "backend_slot": "local", "extract_version": inference_version.LLM_EXTRACT_VERSION}
                rows = []
                for kind in (state.KIND, "extract_llm", state.SCAN, state.CHUNK):
                    aid = self.ledger.artifact_add_tx(kind, json.dumps(
                        {"complete": True, "summary": f"historyonly{pid}v{n}"}, ensure_ascii=False),
                        project_id=pid, message_id=None if kind == state.KIND else mid, model="synthetic", meta=meta)
                    rows.append(self.db.execute("SELECT * FROM artifacts WHERE artifact_id=?", (aid,)).fetchone())
                copies = archive.retain_context_tx(self.db, archive.OVERVIEW, pid, rows[:1])
                copies.extend(archive.retain_extraction_tx(self.db, pid, rows[1]))
                copies.extend(archive.retain_source_tx(self.db, pid, rows[2:]))
                self.db.executemany("DELETE FROM artifacts WHERE artifact_id=?", [(row["artifact_id"],) for row in rows])
                for copy in copies:
                    archive.verify_tx(self.db, copy)
        return copies

    def test_extraction_commit_also_checks_for_duplicate_history(self):
        import extract_llm_proofs as proofs

        copies = self.displace()
        with self.assertRaisesRegex(RuntimeError, "inference_baseline_unverified"), self.db:
            self.db.execute("""INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at)
                SELECT kind,project_id,message_id,content,model,meta,created_at FROM artifacts WHERE kind=?""",
                (archive.HISTORY_EXTRACTION,))
            with patch.object(proofs, "_source_writable", return_value=True):
                proofs._verify_atomic_witness(self.db, {}, [row for row in copies if row["kind"] == archive.HISTORY_EXTRACTION])

    def test_inert_after_room_link_and_unlink_and_outside_patient_scope(self):
        import homecare_catalog
        import homecare_links
        import homecare_mcs_import
        import homecare_records
        import homecare_store
        import patient_channels
        import patient_context_room_links

        self.displace()
        self.displace(22, 2)
        before = self.history()
        self.assertEqual(len(before), 16)
        for pid in (11, 22):
            self.assertEqual(len(self.ledger.artifacts(archive.HISTORY_OVERVIEW, project_id=pid)), 1)
            self.assertIn(f"historyonly{pid}v2", self.ledger.artifacts(archive.HISTORY_OVERVIEW, project_id=pid)[0]["content"])
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("UPDATE artifacts SET project_id=22 WHERE kind=? AND project_id=11", (archive.HISTORY_SCAN,))
        registry = homecare_catalog.registry(["pharmacy"])
        care = self.enterContext(closing(homecare_store.connect(self.root / "care.db", registry.modules)))
        actor = homecare_records.create(care, "staff", {"name": "合成 職員"}, actor=None, registry=registry)["staff_id"]
        homecare_mcs_import.sync(care, patient_channels.rooms(self.db, None), registry=registry, generation="test")
        patient = homecare_links.patient_of(care, 11)
        self.assertIsNotNone(patient)
        self.assertEqual(patient, homecare_links.patient_of(care, 22))
        homecare_links.require_patient_scope(care, patient, {11})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            homecare_links.require_patient_scope(care, patient, {33})
        self.assertEqual(patient_channels.projects(self.db, {11}, 11), (11,))
        revision = patient_context_room_links._revision(care, 11)
        homecare_links.unlink(care, patient, 22, actor=actor)
        self.assertNotEqual(revision, patient_context_room_links._revision(care, 11))
        self.assertFalse(homecare_links.patient_in_scope(care, patient, {11, 22}))
        self.assertEqual(self.history(), before)

    def test_retention_does_not_promote_history_or_count_it_as_input_or_spending(self):
        import cloud_usage_tally
        import history_retention
        import mcs_queries
        import notify_views
        import patient_context_refresh_readiness
        import patient_context_view
        import read_model
        import time

        now = time.time()
        def readers():
            return (patient_context_view.evidence(self.db, 11, cfg={}),
                    notify_views.patient_context_list(self.db, 11, "background", cfg={}, since=0, now=now),
                    list(mcs_queries.patient_context_sources(self.db, 11, cfg={})),
                    cloud_usage_tally.usage_report(self.ledger, now=now))

        before = readers()
        self.assertTrue(before[2])
        self.displace()
        history = self.history()
        self.assertEqual(len(history), 8)
        self.ledger.artifact_add("semantic_drain_run", "{}", project_id=11)
        removed = history_retention.prune_history(self.db, now=now + 365 * 86400)
        self.assertTrue(any(removed.values()))
        self.assertFalse(self.ledger.artifacts("semantic_drain_run"))
        self.assertEqual(self.history(), history)
        self.assertIsNone(patient_context_refresh_readiness.context_view_input(self.db, 11, cfg={}))
        self.assertIsNone(archive.current_extraction(self.db, 11, 1))
        self.assertEqual(mcs_queries.current_extraction_blobs(self.db, 11), {})
        self.assertFalse(read_model.message_artifacts(self.db, [{"project_id": 11, "message_id": 1}]))
        self.assertEqual(patient_context_view.search(self.db, 11, "historyonly11v2", cfg={})["items"], [])
        self.assertTrue(patient_context_view.search(self.db, 11, "合成の投稿", cfg={})["items"])
        self.assertEqual(readers(), before)

    def test_receipted_reset_and_restore_preserve_scopes_and_private_backup(self):
        import cloud_policy
        import local_backup
        import mcs_requests
        import mcs_util
        import patient_context_reset as reset
        import tenant_database
        import time
        import update_restore

        tenant = "a" * 32
        tenant_database.bind(self.db, "ledger", tenant)
        cfg = {"extract": {"patient_context": {"enabled": False}}}
        self.enterContext(patch.object(reset, "load_config", return_value=cfg))
        self.enterContext(patch.object(local_backup, "BACKUP_DIR", str(self.root / "backups")))
        self.enterContext(patch.object(local_backup, "_short_of_room", return_value=False))
        self.displace()
        before = self.history()
        cloud_policy.stop(self.ledger)
        preview = reset.preview(self.db, cfg=cfg, now=time.time())
        self.assertIsNone(preview["refusal"])
        backup = Path(local_backup.reset_backup(str(self.path)))
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(backup.parent.stat().st_mode & 0o777, 0o700)
        digest = mcs_util.file_sha256(str(backup))
        req = {"version": 1, "cmd": reset.COMMAND, "command_id": "00000000-0000-4000-8000-000000000001",
               "actor": "synthetic", "human_confirmed": True, "project_id": None, "reason": "synthetic rebuild",
               "preview_hash": preview["preview_hash"],
               "backup": {"name": backup.name, "bytes": backup.stat().st_size, "sha256": digest}}
        refused = dict(req, human_confirmed=False, command_id="00000000-0000-4000-8000-000000000002")
        self.assertEqual(mcs_requests.apply_command(self.ledger, refused)["error"], "human_confirmation_required")
        self.assertEqual(self.history(), before)
        receipt = mcs_requests.apply_command(self.ledger, req)
        self.assertEqual(receipt["outcome"], "applied", receipt.get("error"))
        self.assertEqual(receipt["backup"], req["backup"])
        self.assertEqual(receipt["reason"], req["reason"])
        self.assertEqual(receipt["erased"]["kinds"], preview["kinds"])
        self.assertNotIn("historyonly", json.dumps([preview, receipt]))
        self.assertEqual(mcs_requests.apply_command(self.ledger, req), receipt)
        self.assertEqual(self.db.execute("SELECT count(*) FROM command_receipts").fetchone()[0], 2)
        self.assertEqual(self.history(), [row for row in before if row[1] in (archive.EXTRACTION, archive.HISTORY_EXTRACTION)])

        destination = self.root / "restore.db"
        with closing(Ledger(str(destination))) as target:
            tenant_database.bind(target.db, "ledger", tenant)
        journal = str(self.root / "update.json")
        update_restore.journal_store.save_state(journal, {**update_restore.journal_store.default_state(), "applying": {}})
        self.enterContext(patch.multiple(update_restore, LEDGER=str(destination), STATE_PATH=journal, DATA=str(self.root)))
        with patch.object(update_restore.mcs_tenant, "tenant_id", return_value="b" * 32):
            with self.assertRaisesRegex(update_restore.UpdateError, "restore_tenant_unverified"):
                update_restore._replace_database(str(backup), digest, lambda: self.fail("wrong tenant"))
        with patch.object(update_restore.mcs_tenant, "tenant_id", return_value=tenant):
            update_restore._replace_database(str(backup), digest, lambda: None)
        with closing(sqlite3.connect(destination)) as restored:
            restored.row_factory = sqlite3.Row
            self.assertEqual(self.history(restored), before)
            self.assertIsNone(state._shown_row(restored, 11)[0])
            self.assertIsNone(archive.current_extraction(restored, 11, 1))
