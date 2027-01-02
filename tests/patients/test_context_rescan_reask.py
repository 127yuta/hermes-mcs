"""Hidden rescans use the source question's hold, claim and one-reask limit."""
import json
import time
import unittest
from unittest.mock import patch

import cloud_policy
import external_transfer
import extract_llm
from mcs_contract import Message
import patient_context_quality_receipts as receipts
from patient_context_refresh import _Claim
import patient_context_refresh_readiness as readiness
import patient_context_refresh_save as save
import patient_context_refresh_state as state
from patient_context_refresh_unit import _open_unit
import patient_context_refresh_work as work
import semantic_jev
import semantic_runtime
import semantic_store
import semantic_usage_receipts as usage
import test_context_rebuild_resume as rebuild


class RescanReask(unittest.TestCase):
    def setUp(self):
        self.p = p = rebuild.RebuildResume()
        self.addCleanup(p.doCleanups)
        p.now = 1800000000
        self.enterContext(patch.object(time, "time", lambda: p.now))
        p.setUp()
        self.start = p.now
        # Multiple completed chunks, one coverage question and no other pages to send.
        p.ask.return_value = {"new": []}
        self.ids = p.complete_rescan()
        with p.db:
            p.db.execute("BEGIN IMMEDIATE")
            state._replace(p.ledger, state.KIND, 1, {"summary": []}, {"published": True})
        self.shown = state._shown_row(p.db, 1)
        self.cfg = {"semantic": {"mode": "assist", "project_ids": [1], "daily_request_budget": 100, "judge": "jev"}}
        self.enterContext(patch.object(extract_llm, "load_config", return_value=self.cfg))
        self.enterContext(patch.object(extract_llm, "_writer_current", return_value=True))
        self.enterContext(patch.object(cloud_policy, "selected_credential", return_value=(None, None)))
        self.enterContext(patch.object(cloud_policy, "selected_key", return_value=None))
        self.enterContext(patch.object(external_transfer, "status", return_value={"state": "not_required", "auto_enable": True}))
        # A prior refusal requires QA even on a local scan.
        self.enterContext(patch.object(receipts, "_has_prior_quality_failure",
            side_effect=lambda *args, purpose=None: purpose == "source"))
        self.key = self.enterContext(patch.object(semantic_jev, "api_key", return_value="synthetic"))
        self.window = self.enterContext(patch.object(semantic_runtime, "_jev_window_check"))
        self.circuit = self.enterContext(patch.object(semantic_runtime, "circuit_open", return_value=False))
        client = semantic_jev.JevClient
        self.enterContext(patch.object(semantic_jev, "JevClient", lambda **kw: client(post_fn=self.post, **kw)))
        self.sent = []
        self.on_reask = None

    def post(self, body, timeout):
        self.sent.append(body["questions"])
        if self.on_reask is None:
            return 402, {}, b""
        self.on_reask()
        (key, question), = body["questions"].items()
        answer = dict(type="choice", choice="complete", confidence=1.0,
                      probabilities={option: float(option == "complete") for option in question["criteria"]})
        return 200, {}, json.dumps(dict(model=body["model"], answers={key: answer},
                                        usage=dict(input_tokens=1, output_tokens=1))).encode()

    def plan(self, elapsed):
        self.p.now = self.start + elapsed
        return readiness._pending(self.p.db, 1, self.cfg, now=self.p.now)[0]

    def audit(self, snapshot, *, save_result=True):
        p = self.p
        claim = _Claim(1, "C", snapshot, {}, None, None, None, None, {}, {}, 0)
        unit, refusal = _open_unit(p.ledger, self.cfg, claim, now=p.now, workday_id=state.workday_window(p.now)[0],
            deadline=time.monotonic() + 600, admit=lambda: True, complete=True, local_admit=lambda: True, role="local")
        self.assertIsNone(refusal)
        self.assertIsNone(work._work_unit(unit))
        self.assertTrue(unit.rescan)
        self.assertIsNone(unit.failure)
        if save_result:
            unit.live_cfg = self.cfg
            with p.db:
                p.db.execute("BEGIN IMMEDIATE")
                self.assertIsNone(save._save_records(unit))
        return unit

    def unanswered(self):
        unit = self.audit(self.plan(0))
        self.assertEqual(unit.deferred_reason, "source_quality_unknown")
        self.assertEqual(unit.source_quality_reask_at, self.start + 21600)
        self.assertEqual(len(self.sent), 1)

    def assert_waiting(self, elapsed):
        snapshot = self.plan(elapsed)
        self.assertEqual(list(snapshot["_rescan_targets"]), [])
        self.assertEqual(snapshot["_rescan_pending"], {"B": False, "C": False})
        self.assertEqual(state._shown_row(self.p.db, 1), self.shown)
        self.assertEqual(state._scan_sig(self.p.db, 1), self.p.active)
        self.assertEqual(self.p.chunk_ids(state.CHUNK_RESCAN), self.ids)

    def test_unchanged_question_waits_six_hours_and_never_gets_a_third_send(self):
        self.unanswered()
        self.key.reset_mock()
        for elapsed in (59, 60, 21599):
            with self.subTest(elapsed=elapsed):
                self.assert_waiting(elapsed)
        self.key.assert_not_called()
        retry = self.audit(self.plan(21600))
        self.assertEqual(retry.deferred_reason, "source_quality_unknown")
        self.assertIsNone(retry.source_quality_reask_at)
        self.assertEqual(retry.saved["cursor"], len(self.ids))
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0], self.sent[1])
        for elapsed in (21720, 64800):
            with self.subTest(elapsed=elapsed):
                self.assert_waiting(elapsed)
        rows = self.p.ledger.artifacts("semantic_usage", project_id=1)
        self.assertEqual(len(rows), 2)
        self.assertEqual(json.loads(rows[0]["meta"])["quality_result"]["superseded"], usage.SUPERSEDED_UNANSWERED)

    def test_due_reask_requires_an_available_judge(self):
        self.unanswered()
        self.circuit.return_value = True
        self.assert_waiting(21600)
        self.circuit.return_value = False
        with patch.object(semantic_store, "jev_usage_today", return_value=90):
            self.assert_waiting(21600)
        self.window.side_effect = semantic_jev.JevError("budget_exceeded", "semantic_until_expired")
        self.assert_waiting(21600)
        self.window.side_effect = None
        self.key.return_value = None
        self.assert_waiting(21600)
        self.key.return_value = "synthetic"
        with patch.dict(self.cfg["semantic"], project_ids=[2]):
            self.assert_waiting(21600)
        self.key.reset_mock()
        snapshot = self.plan(21600)
        self.key.assert_called_once()
        self.assertTrue(snapshot["_rescan_pending"]["C"])
        self.assertEqual(snapshot["_rescan_targets"][1]["lane"], "C")
        self.assertEqual(len(self.sent), 1)

    def test_cloud_stop_preserves_the_due_reask_and_accepts_an_inflight_answer(self):
        self.unanswered()
        ledger = self.p.ledger
        cloud_policy.stop(ledger)
        for elapsed in (21600, 21660):
            with self.subTest(elapsed=elapsed):
                self.assert_waiting(elapsed)
        self.assertEqual(len(self.sent), 1)
        cloud_policy.resume(ledger)
        snapshot = self.plan(21660)
        hidden = snapshot["_rescan_targets"][1]["hidden"]
        self.assertEqual(hidden["quality_reask_at"], self.start + 21600)
        # A stop after sending must still let the answer settle against its reservation.
        self.on_reask = lambda: cloud_policy.stop(ledger)
        self.assertEqual(self.audit(snapshot).deferred_reason, "source_quality_pending")
        self.assertTrue(cloud_policy.stopped(ledger))
        rows = ledger.artifacts("semantic_usage", project_id=1)
        self.assertEqual(len(rows), 2)
        self.assertTrue(json.loads(rows[1]["meta"])["quality_result"]["answers"])
        cloud_policy.resume(ledger)
        recovered = self.audit(self.plan(21661))
        self.assertEqual(recovered.result["_audited_chunk_ids"], self.ids)
        self.assertEqual(len(self.sent), 2)

    def test_cloud_stop_does_not_block_the_local_judge(self):
        self.unanswered()
        cloud_policy.stop(self.p.ledger)
        self.cfg["semantic"]["judge"] = "local"
        self.key.return_value = None
        self.window.reset_mock()
        self.circuit.reset_mock()
        snapshot = self.plan(21600)
        self.assertTrue(snapshot["_source_recheck"])
        self.assertEqual(snapshot["_rescan_targets"][1]["lane"], "C")
        self.window.assert_not_called()
        self.circuit.assert_not_called()
        self.assertEqual(len(self.sent), 1)

    def test_stop_between_selection_and_reask_preserves_the_unanswered_question(self):
        self.unanswered()
        selected = self.plan(21600)
        prior = selected["_rescan_targets"][1]["hidden"]
        cloud_policy.stop(self.p.ledger)
        stopped = self.audit(selected)
        self.assertEqual(stopped.deferred_reason, "source_quality_deferred")
        self.assertEqual(stopped.quality_detail, "cloud_stopped")
        for elapsed in (21659, 21660, 21661, 21720, 22000):
            with self.subTest(elapsed=elapsed):
                self.assert_waiting(elapsed)
        self.assertEqual(len(self.sent), 1)
        cloud_policy.resume(self.p.ledger)
        resumed = self.plan(22000)
        hidden = resumed["_rescan_targets"][1]["hidden"]
        self.assertEqual(hidden["quality_state"], "unknown")
        self.assertEqual(hidden["quality_hold_key"], prior["quality_hold_key"])
        self.assertEqual(hidden["quality_reask_at"], self.start + 21600)
        self.assertEqual(hidden["next_try"], self.start + 21720)
        self.assertIsNone(self.audit(resumed).source_quality_reask_at)
        self.assert_waiting(65200)
        self.assertEqual(len(self.sent), 2)

    def test_stop_after_another_worker_reserved_the_reask_does_not_restore_its_timer(self):
        self.unanswered()
        selected = self.plan(21600)
        def compete():
            cloud_policy.stop(self.p.ledger)
            self.assertEqual(self.audit(selected).quality_detail, "cloud_stopped")
        self.on_reask = compete
        owner = self.audit(selected, save_result=False)
        self.assertEqual(owner.deferred_reason, "source_quality_pending")
        self.assert_waiting(21659)
        # The owner already sent the reask. Its saved answer needs no new send.
        recovery = self.plan(21660)
        hidden = recovery["_rescan_targets"][1]["hidden"]
        self.assertEqual(hidden["quality_state"], "unknown")
        self.assertIsNone(hidden["quality_reask_at"])
        cloud_policy.resume(self.p.ledger)
        self.assertEqual(self.audit(recovery).result["_audited_chunk_ids"], self.ids)
        self.assertEqual(len(self.sent), 2)

    def test_stop_after_a_saved_answer_leaves_only_the_plain_retry(self):
        self.unanswered()
        selected = self.plan(21600)
        self.on_reask = lambda: None
        owner = self.audit(selected, save_result=False)
        self.assertEqual(owner.deferred_reason, "source_quality_pending")
        cloud_policy.stop(self.p.ledger)
        self.assertEqual(self.audit(selected).quality_detail, "cloud_stopped")
        recovery = self.plan(21660)
        hidden = recovery["_rescan_targets"][1]["hidden"]
        self.assertEqual(hidden["quality_state"], "deferred")
        self.assertIsNone(hidden["quality_reask_at"])
        cloud_policy.resume(self.p.ledger)
        self.assertEqual(self.audit(recovery).result["_audited_chunk_ids"], self.ids)
        self.assertEqual(len(self.sent), 2)

    def test_competing_claim_recovers_the_answer_without_sending_again(self):
        self.unanswered()
        observed = []
        def compete():
            observed.append(self.audit(self.plan(21600)))
        self.on_reask = compete
        owner = self.audit(self.plan(21600), save_result=False)
        self.assertEqual(owner.deferred_reason, "source_quality_pending")
        (other,) = observed
        self.assertEqual(other.quality_detail, "claim_unavailable")
        self.assertIsNone(other.source_quality_reask_at)
        self.assertFalse(other.source_quality_unknown_held)
        self.assert_waiting(21659)
        recovered = self.audit(self.plan(21660))
        self.assertEqual(recovered.result["_audited_chunk_ids"], self.ids)
        self.assertEqual(recovered.promoted_chunk_ids, self.p.chunk_ids(state.CHUNK))
        self.assertEqual(len(self.sent), 2)

    def test_plain_deferral_only_waits_for_next_try(self):
        key = "f" * 64
        claim = receipts._quality_claim(self.p.ledger, 1, key, time.monotonic() + 600, lambda *_: True)
        self.assertIsNotNone(claim)
        try:
            self.assertEqual(self.audit(self.plan(0)).deferred_reason, "source_quality_deferred")
        finally:
            receipts._quality_release(self.p.ledger, 1, key, claim)
        self.assert_waiting(59)
        self.assertEqual(self.audit(self.plan(60)).deferred_reason, "source_quality_unknown")
        self.assertEqual(len(self.sent), 1)

    def test_new_settings_or_original_do_not_inherit_an_old_hold(self):
        self.unanswered()
        with patch.dict(self.cfg["semantic"], daily_request_budget=101):
            self.assertEqual(self.plan(60)["_rescan_targets"][1]["lane"], "C")
        self.assert_waiting(60)
        self.p.ledger.save_messages([Message(1, 1, None, 1, "synthetic", "user", "", "",
            "2026-01-01T00:00:00+09:00", "合成の訂正。", "full", False, 0)])
        snapshot, _, pending = readiness._pending(self.p.db, 1, self.cfg, now=self.p.now)
        self.assertTrue(pending["B"])
        self.assertFalse(snapshot["_rescan_targets"])
        self.assertEqual(len(self.sent), 1)

    def test_waiting_rescan_leaves_the_next_completed_rescan_eligible(self):
        self.unanswered()
        p = self.p
        p.ledger.save_messages([Message(2, 1, None, 1, "synthetic", "user", "", "",
            "2026-01-02T00:00:00+09:00", "別の合成記録。", "full", False, 0)])
        with patch.object(receipts, "_has_prior_quality_failure", return_value=False):
            p.step("B")
            p.step("C")
            with p.db:
                p.db.execute("UPDATE artifacts SET content=json_set(content,'$.dropped.invalid',1,"
                             "'$.retry_generation',?) WHERE kind=? AND message_id=2",
                             (state.RETRY_GENERATION - 1, state.SCAN))
            self.assertTrue(p.step("B").rescan)
        self.assertEqual(list(self.plan(60)["_rescan_targets"]), [2])
        self.circuit.return_value = True
        snapshot = self.plan(21600)
        self.assertEqual(list(snapshot["_rescan_targets"]), [2])
        self.assertTrue(snapshot["_rescan_pending"]["C"])
        self.circuit.return_value = False
        self.assertEqual(self.audit(snapshot).source["message_id"], 2)
