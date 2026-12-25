"""Exercise the actual priority walk against a synthetic ledger and stubbed cloud permissions."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import time

import extract_llm_qc
import extract_llm_selection as selection
from ledger import Ledger
from mcs_contract import Message


class ExtractionOrderEfficiency(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = Ledger(str(Path(tmp.name) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.ledger.save_messages([Message(
            message_id=i, project_id=1, parent_id=None, sender_id=1, sender_name="synthetic",
            sender_type="user", profession="", organization="", posted_at="2026-01-01T00:00:00+09:00",
            body_html="完全合成の経過報告。", body_state="full", is_unread=False, reply_count=0)
            for i in range(1, 65)])
        self.cfg = {"mode": "on", "routes": ["reextract"], "project_ids": None, "exclude_project_ids": None}
        self.receipts = []
        self.accepted = {1, 2, 3, 4}
        self.now = time.time()
        clock = SimpleNamespace(time=lambda: self.now, monotonic=time.monotonic)
        for target, attr, function in (
            (selection, "time", clock),
            (extract_llm_qc, "time", clock),
            (selection.upgrade_scope, "live", lambda: selection.upgrade_scope.resolve({})),
            (selection, "load_config", lambda: {}),
            (selection.cloud_inference, "resolve_cloud_settings", lambda cfg: self.cfg),
            (selection.cloud_profile_contract, "resolve_runtime_profile", lambda *a, **kw: ({}, [])),
            (selection.cloud_inference, "cloud_provider_contract", lambda **kw: {}),
            (selection.cloud_policy, "route_open", lambda *a: True),
            (selection.cloud_policy, "history_selection_check", lambda db: nullcontext(self.receipt)),
            (selection.cloud_policy, "history_target_ready", lambda *a: True)):
            stub = patch.object(target, attr, function)
            stub.start()
            self.addCleanup(stub.stop)

    def receipt(self, pid, mid):
        self.receipts.append(mid)
        return mid in self.accepted

    def select(self):
        return selection._select_pending(self.ledger, 4, None, None, False, cloud_only=True,
                                         prioritize_patients=True, deadline=time.monotonic() + 120)[0]

    def test_reuse_statement_preserves_order_and_rechecks_every_receipt(self):
        with patch.object(selection, "_selection_sql", wraps=selection._selection_sql) as build:
            self.assertEqual([r["message_id"] for r in self.select()], [4, 3, 2, 1])
            self.assertEqual(self.receipts, list(range(64, 0, -1)))
            self.assertEqual(build.call_count, 1)

            # Retained candidates still have to pass this walk's receipt. A new
            # connection and every archive/hold phase need their own SQL.
            self.accepted.remove(4)
            self.receipts.clear()
            build.reset_mock()
            self.assertEqual([r["message_id"] for r in self.select()], [3, 2, 1])
            self.assertEqual(self.receipts, [4, 3, 2, 1])
            self.assertEqual(build.call_count, 4)

    def test_retry_budget_statement_expires_at_jst_midnight_within_one_walk(self):
        self.now = selection.semantic_store._jst_day_start(self.now) - 1
        receipt = self.receipt

        def cross_midnight(pid, mid):
            self.now += 2
            return receipt(pid, mid)

        with (patch.object(self, "receipt", cross_midnight),
              patch.object(selection, "_selection_sql", wraps=selection._selection_sql) as build):
            self.assertEqual([r["message_id"] for r in self.select()], [4, 3, 2, 1])
            self.assertEqual(build.call_count, 2)

    def test_local_priority_walk_uses_patient_index_and_matches_full_order(self):
        # Populate active and archived patients, undated posts, ties, and NULL project_id.
        now = time.time()
        self.ledger.db.execute("DELETE FROM messages")
        self.ledger.db.execute("DELETE FROM patients")
        self.ledger.db.execute("INSERT INTO patients(project_id, patient_name, is_archived) VALUES (1, 'A', 0), (2, 'B', 0), (3, 'C', 1)")
        # Ids stay clear of setUp's 1..64: the message_acquisition insert trigger keeps
        # its row past this hard delete, so reusing one of those ids violates its UNIQUE constraint.
        rows_data = [
            (110, 1, now - 100),  # active, newest patient (max=now-100)
            (111, 1, now - 200),
            (112, 1, None),       # undated post on active patient
            (120, 2, now - 500),  # active, second patient
            (121, 2, now - 40 * 86400),  # older than 30 days
            (130, 3, now - 50),   # archived patient with recent post
            (140, None, now - 10),  # NULL project_id with recent post
        ]
        for mid, pid, ts in rows_data:
            self.ledger.db.execute(
                "INSERT INTO messages(message_id, project_id, body_text, posted_at_ts, content_hash, body_state) "
                "VALUES (?, ?, '合成本文', ?, ?, 'full')",
                (mid, pid, ts, f"h{mid}"))
        self.ledger.db.commit()

        # Leading patient has enough recent work for limit=1: should not fall back to full sorted scan.
        with patch.object(selection, "_selection_sql", wraps=selection._selection_sql) as build:
            top1 = selection._select_pending(self.ledger, 1, None, None, False, prioritize_patients=True)[0]
            self.assertEqual([r["message_id"] for r in top1], [110])
            # Only the per-patient recent query (prioritize_patients=False) ran.
            self.assertEqual(build.call_count, 1)
            self.assertFalse(build.call_args.kwargs.get("prioritize_patients", False))

        # Full list (limit=10) covers recent active, older/undated active, NULL project_id, then archived.
        all_rows = selection._select_pending(self.ledger, 10, None, None, False, prioritize_patients=True)[0]
        all_ids = [r["message_id"] for r in all_rows]
        self.assertEqual(len(all_ids), len(rows_data))
        self.assertEqual(len(set(all_ids)), len(rows_data))
        self.assertEqual(all_ids[:3], [110, 111, 120])
        self.assertEqual(all_ids[-1], 130)
        # exclude_ids skips already-selected leading row cleanly.
        excluded = selection._select_pending(
            self.ledger, 2, None, None, False, prioritize_patients=True, exclude_ids={110})[0]
        self.assertEqual([r["message_id"] for r in excluded], [111, 120])
