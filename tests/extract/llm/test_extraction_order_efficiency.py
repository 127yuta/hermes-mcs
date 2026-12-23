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
