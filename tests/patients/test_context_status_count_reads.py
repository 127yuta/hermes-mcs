"""Synthetic work-count reads stay local to one patient's SQLite snapshot."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

from ledger import Ledger
import mcs_queries
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
from test_context_quality_scan_reuse import _seed


class StatusCountReads(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        self.enterContext(patch.object(state.local_llm, "resolve", return_value=("", "synthetic")))
        self.enterContext(patch.object(sources.patient_context_room_links, "revision", return_value=None))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.db"
        self.ledger = Ledger(str(self.path))
        self.addCleanup(self.ledger.close)
        self.db = self.ledger.db
        self.cfg = {}

    def publish(self, posts=0, keys=None):
        _seed(self.ledger, posts, state._route(self.cfg, 1))
        with self.db:
            self.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1 WHERE project_id=1")
            snap = sources._snapshot(self.db, 1, self.cfg, hydrate=False, source_keys=keys)
            scans = sources._current_scans(self.db, 1, snap["sources"], snap["route"], cfg=self.cfg)
            progress = dict(source_scope=keys, source_sig=snap["source_sig"], input_sig=snap["input_sig"])
            meta = dict(progress, contract=snap["contract"], model="synthetic", published=True,
                        provenance=state._local_provenance(self.cfg), summary_checked=True,
                        scan_facts_sig=sources._scan_facts_sig(snap["sources"], scans))
            doc = dict(facts=[], summary=[], facts_sig=state._facts_sig([]))
            state._replace(self.ledger, state.PROGRESS, 1, progress, {})
            return state._replace(self.ledger, state.KIND, 1, doc, meta)

    def count(self):
        counts, archived = readiness.empty_status_counts()
        self.assertEqual(readiness.count_status(self.db, self.cfg, [(False, 1)], counts, archived), 1)
        return {key: n for key, n in counts.items() if n}

    def test_scoped_publication_reads_originals_and_latest_records_once(self):
        self.publish(3, [1, 2, 3])
        before = self.db.total_changes
        with (patch.object(mcs_queries, "patient_context_sources", wraps=mcs_queries.patient_context_sources) as rows,
              patch.object(state, "_latest", wraps=state._latest) as latest):
            self.assertEqual(self.count(), {"audit_pending": 1})
            self.assertEqual(rows.call_count, 1)
            for kind in (state.KIND, state.PROGRESS):
                self.assertEqual(sum(call.args[1] == kind for call in latest.call_args_list), 1)
        self.assertEqual(self.db.total_changes, before)
        self.assertFalse(self.db.in_transaction)

    def test_coverage_uses_shown_overview_and_unadjusted_progress(self):
        published = self.publish()
        with self.db:
            state._replace(self.ledger, state.KIND, 1, {"private": True}, {"published": False}, keep=published)
        self.assertEqual(self.count(), {"delta_pending": 1, "complete": 1})
        with self.db:
            state._replace(self.ledger, state.PROGRESS, 1, {"input_sig": "0" * 64, "source_sig": "0" * 64,
                                                           "held": True, "failure": "synthetic"}, {})
        # The stale failure no longer blocks lane A, but the stored failure still precludes completion.
        self.assertEqual(self.count(), {"delta_pending": 1})

    def test_concurrent_corruption_is_visible_on_next_count_only(self):
        self.publish()
        pending = readiness._pending

        def race(*args, **kwargs):
            result = pending(*args, **kwargs)
            with closing(sqlite3.connect(self.path, timeout=0)) as peer, peer:
                peer.execute("UPDATE artifacts SET content=? WHERE project_id=1 AND kind=?",
                             ('{"source_scope":[true]}', state.PROGRESS))
            return result

        with patch.object(readiness, "_pending", race):
            self.assertEqual(self.count(), {"complete": 1})
        self.assertEqual(self.count(), {"invalid": 1})
        self.assertFalse(self.db.in_transaction)

    def test_only_the_worker_keeps_a_whole_read_that_crosses_the_deadline(self):
        self.publish()
        clock = SimpleNamespace(time=state.time.time, monotonic=lambda: clock.now)
        pending = readiness._pending

        def slow(*args, **kwargs):
            result = pending(*args, **kwargs)
            clock.now = 10
            return result

        with patch.object(state, "time", clock), patch.object(readiness, "_pending", slow):
            for interruptible, expected in ((True, 0), (False, 1)):
                clock.now = 0
                counts, archived = readiness.empty_status_counts()
                checked = readiness.count_status(self.db, self.cfg, [(False, 1), (True, 2)], counts, archived,
                                                 deadline=10, interruptible=interruptible)
                self.assertEqual((checked, counts["complete"], archived["patients"]), (expected, expected, 0))
                self.assertFalse(self.db.in_transaction)


if __name__ == "__main__":
    unittest.main()
