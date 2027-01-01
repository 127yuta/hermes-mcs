"""Standalone publication reads share shallow originals only within one unwitnessed observation."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

from ledger import Ledger
from mcs_contract import Message
import mcs_queries
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
from patient_readiness_witness import Recording
from test_context_quality_scan_reuse import _seed


class PublicationReadCost(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        self.enterContext(patch.object(state.local_llm, "resolve", return_value=("", "synthetic")))
        self.enterContext(patch.object(sources.patient_context_room_links, "revision", return_value=None))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.db"
        self.ledger = self.enterContext(closing(Ledger(str(self.path))))
        self.db = self.ledger.db

    def publish(self, *, scoped=False):
        _seed(self.ledger, 3, state._route({}, 1))
        with self.db:
            self.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1 WHERE project_id=1")
            whole = sources._snapshot(self.db, 1, {}, hydrate=False)
            scans = sources._current_scans(self.db, 1, whole["sources"], whole["route"], cfg={})
            self.db.executemany(
                "UPDATE artifacts SET content=json_set(content,'$.audited',json('true'),'$.audited_chunks_sig',?) "
                "WHERE kind=? AND message_id=?",
                [(scan["_chunks_sig"], state.SCAN, key) for key, scan in scans.items()])
            # Keep the whole-patient progress signature even when publication explicitly names every post.
            state._replace(self.ledger, state.PROGRESS, 1, dict(source_sig=whole["source_sig"],
                           input_sig=whole["input_sig"]), {})
            snap = sources._snapshot(self.db, 1, {}, hydrate=False, source_keys=[1, 2, 3]) if scoped else whole
            meta = dict(source_scope=snap.get("source_scope"), source_sig=snap["source_sig"],
                        input_sig=snap["input_sig"], contract=snap["contract"], model="synthetic",
                        provenance=state._local_provenance({}), published=True, summary_checked=True,
                        scan_facts_sig=sources._scan_facts_sig(snap["sources"], scans))
            cutoff = max(row["first_seen"] for row in whole["sources"])
            doc = dict(as_of=cutoff, facts=[], summary=[], facts_sig=state._facts_sig([]))
            state._replace(self.ledger, state.KIND, 1, doc, meta)
        if not scoped:
            self.ledger.save_messages([Message(4, 1, None, 1, "合成", "user", "", "",
                "2026-10-12T00:00:00+09:00", "合成の追記。", "full", False, 0)])
            with self.db:
                self.db.execute("UPDATE messages SET first_seen=? WHERE message_id=4", (cutoff + 1,))

    def test_legacy_cutoff_keeps_original_facts_and_counts_later_posts(self):
        self.publish()
        for cfg in (None, {}, {"extract": {"patient_context": {"enabled": True}}}):
            with self.subTest(cfg=cfg), patch.object(
                    mcs_queries, "patient_context_sources", wraps=mcs_queries.patient_context_sources) as rows:
                view = readiness.context_view_input(self.db, 1, cfg=cfg)
                self.assertEqual(rows.call_count, 1)
                self.assertEqual({fact["source_key"] for fact in view["facts"]}, {1, 2, 3})
                self.assertEqual(view["coverage"]["unreflected"], 1)
                self.assertEqual(view, readiness.context_view_read(self.db, 1, cfg=cfg)[0])
                self.assertEqual(rows.call_count, 2)
                self.assertFalse(self.db.in_transaction)

    def test_scoped_publication_checks_whole_progress_and_rechecks_a_revision_on_the_next_read(self):
        self.publish(scoped=True)
        self.db.execute("BEGIN")
        with patch.object(mcs_queries, "patient_context_sources", wraps=mcs_queries.patient_context_sources) as rows:
            view = readiness.context_view_input(self.db, 1, cfg={})
            self.assertEqual(view["coverage"]["unreflected"], 0)
            self.assertEqual(rows.call_count, 1)
            with closing(sqlite3.connect(self.path, timeout=0)) as peer, peer:
                peer.execute("UPDATE messages SET content_hash=? WHERE message_id=1", ("a" * 64,))
            self.assertEqual(readiness.context_view_input(self.db, 1, cfg={}), view)
            self.assertTrue(self.db.in_transaction)
            self.db.rollback()
            self.assertIsNone(readiness.context_view_input(self.db, 1, cfg={}))
            self.assertEqual(rows.call_count, 3)

    def test_unavailable_or_invalid_publication_never_loads_originals(self):
        self.publish()
        with patch.object(mcs_queries, "patient_context_sources", wraps=mcs_queries.patient_context_sources) as rows:
            off = {"extract": {"patient_context": {"publication": False}}}
            self.assertIsNone(readiness.context_view_input(self.db, 1, cfg=off))
            self.assertIsNone(readiness.context_view_input(self.db, 2))
            with self.db:
                self.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.source_scope',json('[1,1]')) "
                                "WHERE kind=?", (state.KIND,))
            self.assertIsNone(readiness.context_view_input(self.db, 1))
            rows.assert_not_called()

    def test_observed_read_still_witnesses_both_source_queries(self):
        self.publish()
        expected = readiness.context_view_input(self.db, 1)
        with (sources._candidate_reader(self.ledger, float("inf")) as reader, Recording(reader.db) as witness,
              patch.object(mcs_queries, "patient_context_sources", wraps=mcs_queries.patient_context_sources) as rows):
            self.assertIs(reader.db.read_witness, witness)
            self.assertEqual(readiness.context_view_input(reader.db, 1), expected)
            self.assertEqual(rows.call_count, 2)

    def test_same_connection_write_invalidates_the_read_and_rolls_back_only_the_savepoint(self):
        self.publish()
        self.db.execute("BEGIN")
        original = readiness._legacy_publication_snapshot

        def revise(*args, **kwargs):
            self.db.execute("UPDATE messages SET content_hash=? WHERE message_id=1", ("a" * 64,))
            return original(*args, **kwargs)

        with (patch.object(readiness, "_legacy_publication_snapshot", revise),
              patch.object(mcs_queries, "patient_context_sources", wraps=mcs_queries.patient_context_sources) as rows):
            with self.assertRaisesRegex(RuntimeError, "patient_context_read_changed"):
                readiness.context_view_input(self.db, 1)
            self.assertEqual(rows.call_count, 2)
        self.assertTrue(self.db.in_transaction)
        self.assertIsNotNone(readiness.context_view_input(self.db, 1))


if __name__ == "__main__":
    unittest.main()
