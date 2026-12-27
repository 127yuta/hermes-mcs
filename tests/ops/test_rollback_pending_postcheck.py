"""A completed rollback retires the reverted recovery check without erasing either receipt."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ops_testkit import _load
import recovery_postcheck as check
import update_apply
import update_execution
import update_journal
import update_lifecycle_context
import update_recovery


OLD, NEW = "a" * 40, "b" * 40


class RollbackPostcheck(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=root, MCS_ROOT=root))
        self.tool = _load()
        self.path = self.tool.mcs_recovery_core.STATE_PATH
        self.enterContext(patch.multiple(check, UPDATE_STATE=self.path, RESULT_FILE=str(Path(root) / "check.json")))
        self.enterContext(patch.multiple(self.tool.mcs_recovery_core, _head=lambda: OLD, _clean=lambda: True,
                                         _runtime_mode=lambda: "hermes", _clean_stale_git_locks=lambda: []))
        self.enterContext(patch.multiple(self.tool.mcs_recovery_services,
                                         _notify=lambda *a: None, _start_care_board=lambda: None,
                                         _reconcile_membership=lambda *a: [], _restart_drainers=lambda **kw: [],
                                         _restart_services=lambda *a, **kw: 0))
        self.enterContext(patch.multiple(self.tool, _provider_settings_state=lambda: "legacy",
                                         _notices_cancelled=lambda: True))
        entry = {"sha": NEW, "prev_sha": OLD, "tag": "v1.5.2", "command_id": "C1", "schema_bump": False}
        state = {**update_journal.default_state(), "applied": [entry], "stages": [{"stage": "done"}]}
        update_journal.save_state(self.path, state)
        with patch.object(self.tool.mcs_recovery_core, "_head", lambda: NEW):
            self.assertEqual(self.tool.recover(), 0)
        self.state = update_journal.load_state(self.path)
        self.receipt = self.state["executed"]["C1"].copy()
        self.assertEqual(self.receipt["postcheck"], "pending")
        self.due = self.receipt["at"] + check.SETTLE_S + 1
        self.assertIsNone(check.verify_pending(now=self.due - 2))

    def normal(self, cid, *, fail=False):
        # Substitute the host effects, keeping the real rollback journal and its terminal save.
        def lock():
            return os.open(os.devnull, os.O_RDONLY)

        def swap(*args, **kwargs):
            if fail:
                raise update_apply.UpdateError("synthetic")
            return ""

        with (
            patch.multiple(update_lifecycle_context, STATE_PATH=self.path, HOME=os.environ["MCS_ROOT"],
                           DATA=str(Path(self.path).parent)),
            patch.object(update_apply.llm_operation, "hold_for_update", lock),
            patch.object(update_apply.mcs_util, "load_config", lambda: {}),
            patch.multiple(update_apply.update_homecare, plan_restore=lambda entry: {"needed": False, "error": None},
                           audio_rollback_error=lambda prev: None),
            patch.multiple(update_apply, STATE_PATH=self.path, acquire_update_lock=lock, _acquire_run_lock_wait=lock,
                           _restore_hold_active=lambda: False,
                           _head_sha=lambda: NEW, _tree_clean=lambda: True, _provider_rollback_preflight=lambda ref: None,
                           approval_refused=lambda cid: None, _rollback_refusal=lambda entry: None,
                           _check_runtime_restore=lambda entry: None, _local_changes_outside=lambda *args: [],
                           _retire_auto_mode=lambda: None, quiesce=lambda: [], _rollback_tree=swap,
                           restart_agents=lambda: [], _remove_marker=lambda: None, start_care_board=lambda: [],
                           _enqueue_notice=lambda *a, **kw: True, restart_services=lambda *a, **kw: None),
        ):
            return update_apply.rollback(cid)

    def assert_retired(self, cid="C2"):
        saved = update_journal.load_state(self.path)
        self.assertEqual(saved["applied"], [])
        self.assertEqual(saved["executed"]["C1"], {**self.receipt, "postcheck": "rolled_back"})
        self.assertEqual(saved["attempts"]["v1.5.2"]["result"], "rolled_back")
        if cid:
            self.assertEqual(saved["executed"][cid]["result"], "rolled_back")
        else:
            self.assertEqual(list(saved["executed"]), ["C1"])
        self.assertIsNone(check.verify_pending(now=self.due))
        self.assertIsNone(check.last_failed())

    def test_normal_rollback_keeps_both_receipts(self):
        self.assertEqual(self.normal("C2"), 0)
        self.assert_retired()

    def test_terminal_rollback_without_a_command(self):
        self.assertEqual(self.normal(None), 0)
        self.assert_retired(None)

    def test_failed_rollback_still_checks_the_recovered_version(self):
        self.assertEqual(self.normal("C2", fail=True), 1)
        saved = update_journal.load_state(self.path)
        self.assertEqual(saved["executed"]["C1"], self.receipt)
        self.assertEqual(saved["executed"]["C2"]["result"], "rollback_failed")
        ledger = str(Path(self.path).with_name("synthetic.db"))
        with closing(sqlite3.connect(ledger)) as db:
            db.execute("CREATE TABLE synthetic(id INTEGER)")
        with patch.multiple(update_execution, LEDGER=ledger, _postcheck_core=lambda state, sha, probe: probe()):
            self.assertEqual(check.verify_pending(now=self.due)["result"], "passed")

    def resume(self, *, independent):
        applying = update_apply._rollback_applying(self.state["applied"][-1], NEW, "C2")
        self.state.update(applying=applying, stages=[{"stage": "rollback"}])
        update_journal.save_state(self.path, self.state)
        if independent:
            self.assertEqual(self.tool.recover(), 0)
            return
        with (
            patch.multiple(update_recovery, STATE_PATH=self.path, _provider_recovery_ready=lambda: True,
                           _remove_marker=lambda: None, _report=lambda *a: None, _enqueue_notice=lambda *a, **kw: True,
                           restart_services=lambda *a, **kw: None),
            patch.object(update_recovery.mcs_util, "load_config", lambda: {}),
        ):
            with (Path(self.path).with_name("update.lock").open("a+b") as upd,
                  Path(self.path).with_name("run.lock").open("a+b") as run,
                  patch.object(update_recovery, "_head_sha", lambda: OLD)):
                self.assertEqual(update_recovery._finish_resumed(self.state, applying, (upd.fileno(), run.fileno())), 0)

    def test_internal_resume(self):
        self.resume(independent=False)
        self.assert_retired()

    def test_independent_resume(self):
        self.resume(independent=True)
        self.assert_retired()

    def test_unrelated_applied_version_keeps_its_pending_check(self):
        self.state["applied"][-1]["sha"] = "c" * 40
        self.resume(independent=True)
        saved = update_journal.load_state(self.path)
        self.assertEqual(saved["applied"], self.state["applied"])
        self.assertEqual(saved["executed"]["C1"], self.receipt)

    def test_rollback_does_not_erase_an_actual_failure_of_that_version(self):
        with patch.object(update_execution, "_postcheck_core", lambda *a: ["ledger_open_failed"]):
            failed = check.verify_pending(now=self.due)
        self.assertEqual(failed["errors"], ["ledger_open_failed"])
        self.assertEqual(self.normal("C2"), 0)
        self.assertEqual(check.last_failed(), failed)

    def test_reverted_check_cannot_clear_an_earlier_failure(self):
        earlier = check._record("prior", self.receipt["at"] - 100, self.due, failed=["ledger_open_failed"])
        self.resume(independent=True)
        self.assertIsNone(check.verify_pending(now=self.due))
        self.assertEqual(check.last_failed(), earlier)

    def test_a_different_unmatched_receipt_still_alerts(self):
        other = {**self.receipt, "at": self.receipt["at"] - 10}
        self.state["executed"]["other"] = other
        self.resume(independent=False)
        self.assertEqual(update_journal.load_state(self.path)["executed"]["other"], other)
        result = check.verify_pending(now=self.due)
        self.assertEqual((result["command_id"], result["errors"]), ("other", ["postcheck_sha_unknown"]))
        self.assertEqual(check.last_failed(), result)

    def test_missing_sha_or_a_nonpending_receipt_is_not_retired(self):
        for record in (update_journal.record_reverted, self.tool._record_reverted):
            for sha, receipt in ((None, self.receipt), (NEW, {"result": "applied", "at": 4}),
                                 (NEW, {**self.receipt, "result": "failed"})):
                state = {"executed": {"C1": receipt.copy()}}
                record(state, [{"command_id": "C1", "sha": sha}], self.due)
                self.assertEqual(state["executed"]["C1"], receipt)
