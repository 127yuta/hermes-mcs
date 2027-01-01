"""Gradual handoff of pre-upgrade publications using the real worker and synthetic originals."""
import json
import sqlite3
import unittest
from unittest.mock import patch

import inference_baseline as baseline
import patient_context_quota as quota
import patient_context_refresh as refresh
import patient_context_status as status
import patient_context_refresh_readiness as readiness
import patient_context_refresh_save as save
import patient_context_refresh_state as state
import test_context_ready_edit as resident


class PublicationMigration(unittest.TestCase):
    def setUp(self):
        self.f = resident.ReadyEdit()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def legacy(self, pid):
        f = self.f
        row_id, doc, meta = state._shown_row(f.db, pid)
        self.assertTrue(meta["published"])
        for key in ("publication_binding", "all_scans_usable", "prior_full_publication"):
            meta.pop(key, None)
        with f.db:
            f.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps(meta), row_id))
        return row_id, doc, meta

    def two(self):
        f = self.f
        f.history(2)
        f.post(9, 10910, pid=2)
        for _ in range(3):
            self.assertEqual(f.step()["done"], 1)
        f.published(1, pid=2)
        f.calls.clear()
        f.now += quota.INTERVAL
        return {pid: self.legacy(pid) for pid in (1, 2)}

    def ledger_state(self, pid):
        return [tuple(row) for row in self.f.db.execute(
            "SELECT * FROM artifacts WHERE project_id=? ORDER BY artifact_id", (pid,))]

    def charges(self):
        return [tuple(row) for row in self.f.db.execute(
            "SELECT * FROM artifacts WHERE kind=? ORDER BY artifact_id", (quota.KIND,))]

    def migrated(self, pid):
        return bool(state._shown_row(self.f.db, pid)[2].get("publication_binding"))

    def test_one_verified_patient_per_idle_pass_restart_and_both_versions_preserved(self):
        f = self.f
        old = self.two()
        charges = self.charges()
        before = {pid: self.ledger_state(pid) for pid in old}
        self.assertEqual(readiness.status(f.db, f.cfg)["migration"]["pending"], 2)
        for remaining in (1, 0):
            f.open_ledger()
            result = f.step()
            self.assertEqual((result.get("lane"), result["done"], result.get("migration")), ("A", 1, "regenerate"))
            pending = [pid for pid in old if not self.migrated(pid)]
            self.assertEqual(len(pending), remaining)
            stages = readiness.status(f.db, f.cfg)["migration"]
            self.assertEqual((stages["pending"], stages["current"], stages["regenerate"], stages["reproject"]),
                             (remaining, 2 - remaining, 2 - remaining, 0))
            for pid in pending:
                self.assertEqual(self.ledger_state(pid), before[pid])
            for pid in old:
                updated = f.published(3 - pid, pid)["generated_at"]
                self.assertEqual(updated > old[pid][1]["generated_at"], pid not in pending)
        for pid, (original, doc, meta) in old.items():
            current, new_doc, new_meta = state._shown_row(f.db, pid)
            self.assertNotEqual(current, original)
            self.assertEqual(new_doc["facts_sig"], doc["facts_sig"])
            self.assertEqual(new_doc["summary"], doc["summary"])
            self.assertNotEqual(new_meta["generation_input_key"], meta["generation_input_key"])
            binding = new_meta["publication_binding"]
            self.assertEqual(binding["method"], "pc154.r1")
            self.assertEqual((binding["previous_id"], binding["project_id"]), (original, pid))
            self.assertEqual([entry[0] for entry in binding["sources"]], meta["source_scope"])
            copies = list(f.db.execute(
                "SELECT content,meta FROM artifacts WHERE project_id=? AND kind IN (?,?) ORDER BY artifact_id",
                (pid, baseline.OVERVIEW, baseline.HISTORY_OVERVIEW)))
            self.assertEqual([len(json.loads(row[0])["facts"]) for row in copies], [1, 2] if pid == 1 else [1])
            envelope = json.loads(copies[-1][1])
            self.assertEqual((envelope["artifact_id"], json.loads(envelope["meta"])), (original, meta))
            self.assertEqual(json.loads(copies[-1][0]), doc)
        self.assertCountEqual(f.calls, [("A", 2), ("A", 1)])
        after = self.charges()
        self.assertEqual((len(after), after[:len(charges)]), (len(charges) + 2, charges))
        f.open_ledger()
        f.calls.clear()
        self.assertEqual(f.step()["done"], 0)
        self.assertEqual((f.calls, self.charges()), ([], after))

    def test_ordinary_work_precedes_idle_migration_and_counts_as_handoff(self):
        f = self.f
        self.two()
        f.post(10, 21820, pid=2)
        first = self.ledger_state(1)
        self.assertEqual([f.step()["lane"] for _ in range(3)], ["B", "C", "A"])
        self.assertEqual(self.ledger_state(1), first)
        self.assertFalse(self.migrated(1))
        self.assertTrue(self.migrated(2))
        f.published(2, 2)
        self.assertEqual(f.step().get("migration"), "regenerate")
        self.assertEqual(f.calls, [("B", False), ("A", 2), ("A", 2)])

    def test_rejected_migration_has_a_bound_wait_and_does_not_starve_the_peer(self):
        f = self.f
        old = self.two()
        # Keep valid original evidence but lose a required generation receipt.
        key = old[1][2]["generation_input_key"]
        with f.db:
            f.db.execute("DELETE FROM artifacts WHERE kind=? AND project_id=1 "
                         "AND json_extract(content, '$.input_key')=?", (quota.KIND, key))
        for _ in range(2):
            f.open_ledger()
            f.step()
        self.assertTrue(self.migrated(2))
        self.assertEqual(state._shown_row(f.db, 1), old[1])
        waiting = state._latest(f.db, state.PROGRESS, 1)[0]["publication_migration"]
        self.assertGreater(waiting["next_try"], f.now)
        self.assertEqual((waiting["previous_id"], waiting["reason"]), (old[1][0], "generation_unverified"))
        f.open_ledger()
        self.assertEqual(f.step()["done"], 0)
        self.assertEqual(f.calls, [("A", 1)])

    def test_authorization_off_or_lost_cannot_publish_or_migrate(self):
        f = self.f
        f.history(1)
        old = self.legacy(1)
        for setting in ("publication", "enabled"):
            with patch.dict(f.cfg["extract"]["patient_context"], {setting: False}):
                f.open_ledger()
                self.assertIsNone(readiness.context_view_input(f.db, 1, cfg=f.cfg))
                if setting == "enabled":
                    self.assertFalse(f.step().get("migration"))
        with f.db:
            f.db.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=1")
        f.open_ledger()
        self.assertFalse(f.step().get("migration"))
        self.assertEqual(state._shown_row(f.db, 1), old)
        self.assertIsNone(readiness.context_view_input(f.db, 1, cfg=f.cfg))
        self.assertEqual(f.calls, [])

    def test_correction_between_proof_and_commit_keeps_history_private(self):
        f = self.f
        f.history(1)
        old = self.legacy(1)
        f.now += quota.INTERVAL
        real = save._save_unit
        events = []

        def correct(unit, fd):
            self.assertFalse(f.db.in_transaction)
            with sqlite3.connect(f.path, timeout=0) as other:
                other.execute("UPDATE messages SET content_hash='new',body_text='合成の訂正' WHERE message_id=1")
            other.close()
            events.append(1)
            return real(unit, fd)

        # The facade imports the save function once.
        with patch.object(resident.refresh, "_save_unit", correct):
            result = f.step()
        self.assertEqual(events, [1])
        self.assertEqual(result["done"], 0)
        self.assertEqual(state._shown_row(f.db, 1), old)
        self.assertIsNone(readiness.context_view_input(f.db, 1, cfg=f.cfg))
        self.assertEqual(f.calls, [("A", 1)])

    def test_lost_citation_keeps_the_previous_publication_and_retries_independently(self):
        f = self.f
        f.history(2)
        old = self.legacy(1)
        f.now += quota.INTERVAL
        with patch.object(state.local_llm, "admitted_chat", return_value=resident.wire.reply({"fact_ids": ["1"]})):
            refused = f.step()
        self.assertEqual((refused["done"], refused.get("reason")), (0, "patient_context_migration_evidence_lost"))
        f.open_ledger()
        self.assertEqual(state._shown_row(f.db, 1), old)
        f.published(2)
        progress = state._latest(f.db, state.PROGRESS, 1)[0]
        self.assertFalse(progress.get("failure"))
        self.assertFalse(progress.get("held"))
        retry = progress["publication_migration"]
        self.assertGreater(retry["next_try"], f.now)
        f.now = retry["next_try"] - 1
        self.assertEqual(f.step()["done"], 0)
        f.open_ledger()
        self.assertEqual(f.step()["migration"], "regenerate")
        self.assertTrue(self.migrated(1))
        self.assertEqual(f.slots(), 3)
        self.assertEqual(f.calls, [("A", 2)])

    def test_other_completed_input_cannot_prove_this_publication(self):
        f = self.f
        f.history(2)
        old, doc, meta = self.legacy(1)
        earlier = json.loads(f.db.execute(
            "SELECT content FROM artifacts WHERE project_id=1 AND kind=? ORDER BY artifact_id LIMIT 1",
            (quota.KIND,)).fetchone()[0])
        self.assertEqual(earlier["state"], "complete")
        self.assertNotEqual(meta["generation_input_key"], earlier["input_key"])
        meta["generation_input_key"] = earlier["input_key"]
        with f.db:
            f.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps(meta), old))
        before = self.charges()
        f.now += quota.INTERVAL
        result = f.step()
        self.assertEqual((result["done"], f.calls, self.charges() == before), (0, [], True))
        self.assertEqual(state._shown_row(f.db, 1), (old, doc, meta))
        f.published(2)
        wait = readiness.inference_coverage(f.db, 1, f.cfg)["migration"]
        self.assertEqual((wait["state"], wait["reason"]), ("waiting", "generation_unverified"))
        self.assertGreater(wait["next_try"], f.now)
        f.open_ledger()
        self.assertEqual(f.step()["done"], 0)
        self.assertFalse(f.calls)

    def test_claimed_audit_without_a_pass_cannot_be_displayed_or_reprojected(self):
        f = self.f
        f.history(1)
        row, _, _ = self.legacy(1)
        with f.db:
            f.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.quality_audit_key',?) WHERE artifact_id=?",
                         ("a" * 64, row))
        f.now += quota.INTERVAL
        before = self.charges()
        rejected = f.step()
        self.assertFalse(rejected["done"])
        self.assertIsNone(readiness.context_view_input(f.db, 1, cfg=f.cfg))
        self.assertEqual((state._shown_row(f.db, 1)[0], self.charges() == before, f.calls), (row, True, []))
        self.assertFalse(self.migrated(1))
        self.assertEqual(f.step()["done"], 0)

    def test_new_work_beyond_one_scan_slice_precedes_migration_across_restarts(self):
        f = self.f
        f.history(1)
        old = self.legacy(1)
        f.post(65, 21800, pid=65)
        # Same activity timestamp, with no extraction yet for patients 2–64.
        for pid in range(2, 65):
            f.ledger.ensure_patient(pid)
        f.ledger.save_messages([resident.Message(
            pid, pid, None, 1, "合成", "user", "", "", "2026-10-17T22:00:00+09:00",
            f"合成の確認待ち{pid}。", "full", False, 0) for pid in range(2, 65)])
        with f.db:
            rotation, meta = state._latest(f.db, state.PROGRESS, 0)
            rotation.pop("patient_scan", None)
            state._replace(f.ledger, state.PROGRESS, 0, rotation, meta)
        first = f.step()
        self.assertFalse(first["covered"])
        self.assertEqual((first["done"], f.calls), (0, []))
        self.assertEqual(state._shown_row(f.db, 1), old)
        lanes = []
        for _ in range(24):
            f.open_ledger()
            result = f.step()
            self.assertLessEqual(result["scanned"], 65)  # one bounded pass and at most one recheck
            if result.get("migration"):
                self.assertEqual((result["done"], lanes), (1, ["B", "C", "A"]))
                break
            if result.get("lane"):
                lanes.append(result["lane"])
            self.assertEqual(state._shown_row(f.db, 1), old)
        else:
            self.fail("the worker did not return to the idle migration")
        f.published(1, pid=65)
        f.published(1)
        self.assertTrue(self.migrated(1))
        self.assertEqual(f.calls, [("B", False), ("A", 1), ("A", 1)])

    def test_versioned_legacy_and_future_method_are_not_both_migrated(self):
        f = self.f
        old = self.two()
        with f.db:
            for pid, marker in ((1, "pc154.r0"), (2, "pc154.r99")):
                f.db.execute("UPDATE artifacts SET meta=json_set(meta, '$.publication_binding', json(?)) "
                             "WHERE artifact_id=?", (json.dumps({"method": marker}), old[pid][0]))
        peer = self.ledger_state(2)
        self.assertEqual(f.step().get("migration"), "regenerate")
        self.assertEqual(state._shown(f.db, 1)[1]["publication_binding"]["method"], "pc154.r1")
        self.assertEqual(f.step()["done"], 0)
        self.assertEqual(self.ledger_state(2), peer)
        self.assertEqual(f.calls, [("A", 2)])

    def test_retry_display_is_bound_to_the_publication_and_never_echoes_arbitrary_text(self):
        f = self.f
        original, doc, meta = self.two()[1]
        progress, _ = state._latest(f.db, state.PROGRESS, 1)
        def write(previous, reason):
            progress["publication_migration"] = {"previous_id": previous, "target": "pc154.r1",
                "source_sig": meta["source_sig"], "reason": reason, "next_try": f.now + 180}
            with f.db:
                f.db.execute("UPDATE artifacts SET content=? WHERE kind=? AND project_id=1",
                             (json.dumps(progress), state.PROGRESS))
            return readiness.inference_coverage(f.db, 1, f.cfg)["migration"]
        self.assertEqual(write(original + 1, "processing"), {"state": "pending"})
        self.assertEqual(write(original, "processing"),
                         {"state": "running", "reason": "processing", "next_try": f.now + 180})
        self.assertEqual(write(original, "synthetic private text"),
                         {"state": "waiting", "reason": "retry_scheduled", "next_try": f.now + 180})
        totals = readiness.status(f.db, f.cfg)
        self.assertEqual((totals["migration"]["pending"], totals["migration"]["waiting"]), (1, 1))
        self.assertEqual(totals["complete"], 2)
        self.assertNotIn("synthetic private text", json.dumps(totals))
        self.assertEqual(state._shown_row(f.db, 1), (original, doc, meta))

    def test_resident_migration_counts_survive_restart_without_recount_or_old_row_guess(self):
        f = self.f
        self.two()
        f.step()
        with patch.object(state.time, "monotonic", return_value=0.0) as mono:
            self.assertEqual(refresh.record_status(f.ledger, f.cfg, deadline=600), "waiting")
            mono.return_value = refresh.STATUS_RECORD_INTERVAL_S + 1
            self.assertEqual(refresh.record_status(f.ledger, f.cfg, deadline=mono.return_value + 600), "recorded")
        f.open_ledger()
        saved = status.recorded_work_counts(f.db, f.now)
        self.assertEqual(saved["state"], "fresh")
        counts = saved["migration"]
        self.assertEqual((counts["pending"], counts["current"], counts["regenerate"]), (1, 1, 1))
        raw, _ = state._latest(f.db, state.WORK_COUNTS, 0)
        for missing in (True, False):
            if missing:
                raw.pop("migration")
            else:
                raw["migration"] = {**counts, "pending": 4}
            with f.db:
                f.db.execute("UPDATE artifacts SET content=? WHERE kind=?", (json.dumps(raw), state.WORK_COUNTS))
            previously = status.recorded_work_counts(f.db, f.now)
            self.assertIsNone(previously.get("migration"))
            self.assertEqual(previously["counts"], saved["counts"])
