"""Resume paid semantic stages on their own provider after an automatic priority change."""
from contextlib import contextmanager
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

import cloud_inference
import cloud_policy
import cloud_usage_record
import inference_dependency_loss
from mcs_contract import Message
from mcs_util import payload_hash
import provider_registry
import semantic_extraction
import semantic_llm
import semantic_store
import semantic_transport as transport
import test_cloud_switch_settlement as settlement


class Interrupted(BaseException):
    pass


class SemanticSwitchRecovery(unittest.TestCase):
    def setUp(self):
        self.cloud = cloud = settlement.CloudSwitchSettlement()
        self.enterContext(cloud.scenario("semantic_backlog"))
        self.enterContext(patch.object(transport, "HOME", cloud_inference.HOME))
        self.enterContext(patch.object(transport, "load_config", lambda: cloud.cfg))
        self.enterContext(patch.object(time, "monotonic", return_value=100))
        cloud.cfg["semantic"] = {"mode": "assist", "judge": "jev"}
        cloud.block.update(routes=["semantic_backlog"], semantic_backlog_until="2999-01-01T00:00:00+09:00")
        cloud.on_post = lambda: None
        cloud.ledger.save_messages([Message(2, 1, 1, 1, "synthetic", "user", "", "",
            "2026-01-01T10:00:00+09:00", "<p>synthetic reply</p>", "full", False, 0)])
        with cloud.ledger.db as db:
            db.execute("UPDATE messages SET first_seen=?", (time.time() - 1200,))
            db.execute("UPDATE message_revisions SET observed_at=?", (time.time() - 1200,))
            cloud_policy.capture_history_tx(db, "synthetic-scope", time.time())
        self.bundle = semantic_store.thread_bundle(db, 1, 1, [1, 2])
        self.job = {"project_id": 1, "message_id": 1, "job_id": 2,
                    "payload": json.dumps({"generation": "synthetic-job", "targets": [1, 2]})}

    @contextmanager
    def session(self):
        with (transport.inference_targets("synthetic-generation"),
              transport.backlog_inference(self.cloud.ledger, self.cloud.cfg, self.job, time.monotonic() + 120,
                  lambda: True, self.cloud.transport, restart_facts=True) as chat):
            self.assertIsNotNone(chat)
            yield chat

    def stage(self, chat, phase, *, split=False):
        transport.set_inference_target(2, phase)
        if phase == "facts":
            self.cloud.reply = '{"facts":[]}'
            member = next(m for m in self.bundle["members"] if m["message_id"] == 2)
            options = {"chunk_size": 10, "ledger": self.cloud.ledger} if split else {}
            result = semantic_extraction.extract_facts_resumable(chat, member, **options)
            self.assertTrue(result["complete"])
            self.assertEqual(result["chunks_completed"], 2 if split else 1)
            self.assertEqual(result["producer_evidence"]["providers"], ["openai"])
        else:
            self.cloud.reply = '{"claims":[],"limitations":["synthetic"]}'
            facts = [{"kind": "other", "status": "planned", "polarity": "affirmed", "statement": str(i)}
                     for i in range(2)] if split else []
            with transport.trace_inference() as observed:
                result = semantic_llm.summarize(chat, self.bundle, 2, facts, {}, parts=[[0], [1]] if split else None)
            self.assertEqual(result["limitations"], ["synthetic"])
            self.assertEqual(observed, ["openai"] * (2 if split else 1))
        return result

    def interrupt(self, phase, *, split=False):
        record = cloud_usage_record.record_result

        def stop_after_receipt(*args, **kwargs):
            record(*args, **kwargs)
            raise Interrupted()

        with (self.session() as chat, patch.object(cloud_usage_record, "record_result", stop_after_receipt),
              self.assertRaises(Interrupted)):
            self.stage(chat, phase, split=split)
        ledger = self.cloud.ledger
        receipt = json.loads(ledger.artifacts("cloud_usage_reserve")[-1]["meta"])
        result = json.loads(ledger.artifacts("cloud_usage_result")[-1]["meta"])
        self.assertEqual(result["http_class"], "http_200")
        self.assertEqual(result["reservation_id"], receipt["reservation_id"])
        self.assertEqual(receipt["unit_key"], "semantic:2:synthetic-job")
        sources = inference_dependency_loss.thread_source_bindings(ledger.db, 1, 1)
        owner = {"semantic_thread_root": 1, "semantic_target_id": 2, "semantic_phase": phase,
                 "semantic_source": payload_hash(sources if phase == "summary" else [sources[1]]),
                 "semantic_generation": "synthetic-generation"}
        self.assertEqual(receipt["owner"], owner)
        scope = cloud_policy.scope_generation(cloud_inference.resolve_cloud_settings(self.cloud.cfg))
        self.assertEqual(receipt["input_binding"], payload_hash([payload_hash(owner), scope]))
        return receipt

    def test_resume_each_member_phase_before_chunk_lookup_and_summary_planning(self):
        paid = {phase: self.interrupt(phase) for phase in ("facts", "summary")}
        self.cloud.switch()
        self.assertEqual(cloud_inference.resolve_cloud_settings(self.cloud.cfg)["provider"], "anthropic")
        with self.session() as chat:
            for phase in ("summary", "facts", "summary"):
                transport.set_inference_target(1, phase)
                self.assertEqual(transport.inference_provider(), "anthropic")
                transport.set_inference_target(2, phase)
                self.assertEqual(transport.inference_provider(), "openai")
                self.stage(chat, phase)
                self.assertEqual(transport.inference_receipt(), paid[phase])
            self.assertCountEqual(transport.inference_requests(), [r["reservation_id"] for r in paid.values()])
        self.assertEqual(self.cloud.posts, ["openai", "openai"])
        self.assertEqual(len(self.cloud.ledger.artifacts("cloud_usage_reserve")), 2)
        self.assertEqual(len(self.cloud.ledger.artifacts("cloud_usage_result")), 2)
        self.assertFalse(self.cloud.ledger.artifacts("cloud_usage_disposition"))

    def test_split_stages_recover_the_first_answer_and_send_only_the_remainder(self):
        paid = {phase: self.interrupt(phase, split=True) for phase in ("facts", "summary")}
        self.cloud.switch()
        with self.session() as chat:
            for phase, first in paid.items():
                self.stage(chat, phase, split=True)
                last = transport.inference_receipt()
                self.assertEqual(transport.inference_requests()[-2:], [first["reservation_id"], last["reservation_id"]])
                self.assertNotEqual(first["logical_request_fp"], last["logical_request_fp"])
                for field in ("unit_key", "owner", "input_binding", "model", "effort", "profile", "max_tokens"):
                    self.assertEqual(last[field], first[field])
                self.assertNotIn("pin", last)
        self.assertEqual(self.cloud.posts, ["openai"] * 4)
        self.assertEqual(len(self.cloud.ledger.artifacts("cloud_usage_reserve")), 4)
        self.assertEqual(len(self.cloud.ledger.artifacts("cloud_usage_result")), 4)
        self.assertFalse(self.cloud.ledger.artifacts("cloud_usage_disposition"))

    def test_cached_first_chunk_still_requires_the_original_key_and_live_budget(self):
        first = self.interrupt("facts", split=True)
        self.cloud.switch()
        budget = self.cloud.block["provider_budgets"]["openai"]
        budget["daily_cost_limit_usd"] = 0
        with self.session() as chat:
            with self.assertRaises(transport.runtime.LLMNotSent):
                self.stage(chat, "facts", split=True)
            self.assertEqual(transport.inference_requests(), [first["reservation_id"]])
        self.assertEqual(len(self.cloud.ledger.artifacts(semantic_extraction.KIND_CHUNK)), 1)
        budget["daily_cost_limit_usd"] = 1
        self.cloud.switch(replace=True)
        with self.session() as chat, self.assertRaisesRegex(transport.runtime.LLMNotSent, "^cloud_guard$"):
            self.stage(chat, "facts", split=True)
        self.assertEqual(self.cloud.posts, ["openai"])
        self.cloud.switch()
        with self.session() as chat:
            result = self.stage(chat, "facts", split=True)
            self.assertEqual(result["reused_chunks"], [0])
        self.assertEqual(self.cloud.posts, ["openai", "openai"])
        self.assertFalse(self.cloud.ledger.artifacts("cloud_usage_disposition"))

    def test_a_missing_result_does_not_authorize_a_different_part(self):
        with (self.session() as chat, patch.object(cloud_usage_record, "record_result", side_effect=Interrupted),
              self.assertRaises(Interrupted)):
            self.stage(chat, "facts", split=True)
        self.cloud.switch()
        with self.session() as chat:
            transport.set_inference_target(2, "facts")
            with self.assertRaisesRegex(transport.runtime.LLMNotSent, "^cloud_guard$"):
                chat("synthetic next part")
        self.assertEqual(self.cloud.posts, ["openai"])
        self.assertEqual(len(self.cloud.ledger.artifacts("cloud_usage_reserve")), 1)
        self.assertFalse(self.cloud.ledger.artifacts("cloud_usage_result"))
        self.assertFalse(self.cloud.ledger.artifacts("cloud_usage_disposition"))

    def test_recovery_holds_until_sender_and_approval_are_verified(self):
        receipt = self.interrupt("facts")
        for change in ("changed", "unreadable", "disabled", "missing", "changed_after_selection", "unapproved"):
            with self.subTest(change=change):
                self.cloud.switch(replace=change == "changed", original="off" if change == "disabled" else "on")
                if change == "unreadable":
                    self.cloud.env.chmod(0o644)
                if change == "missing":
                    key = provider_registry.PROVIDER_MODULES["openai"].KEY_ENV
                    lines = self.cloud.env.read_text().splitlines(keepends=True)
                    self.cloud.env.write_text("".join(line for line in lines if not line.startswith(key + "=")))
                if change == "unapproved":
                    self.cloud.review = {"state": "acknowledged", "acknowledged": {"services": ["anthropic", "jev"]}}
                with self.session() as chat:
                    if change == "changed_after_selection":
                        transport.set_inference_target(2, "facts")
                        self.cloud.switch(replace=True)
                    with self.assertRaises(transport.runtime.LLMNotSent) as held:
                        self.stage(chat, "facts")
                    self.assertIn(held.exception.stage, ("cloud_guard", "cloud_unit_unresolved"))
                    self.assertEqual(transport.inference_requests(), [])
        self.cloud.review = {"state": "not_required", "auto_enable": True}
        self.cloud.switch()
        with self.session() as chat:
            self.stage(chat, "facts")
            self.assertEqual(transport.inference_receipt(), receipt)
        self.assertEqual(self.cloud.posts, ["openai"])
        self.assertEqual(len(self.cloud.ledger.artifacts("cloud_usage_reserve")), 1)
        self.assertFalse(self.cloud.ledger.artifacts("cloud_usage_disposition"))

    def test_unknown_history_or_missing_sender_proof_cannot_authorize_a_retry(self):
        self.interrupt("summary")
        self.cloud.switch()
        with patch.object(cloud_inference, "_history_shape", side_effect=sqlite3.OperationalError("synthetic")):
            with self.session() as chat, self.assertRaisesRegex(transport.runtime.LLMNotSent, "^cloud_guard$"):
                self.stage(chat, "summary")
        with self.cloud.ledger.db as db:
            db.execute("UPDATE artifacts SET meta=json_remove(meta, '$.credential_tag_v1') "
                       "WHERE kind='cloud_usage_reserve'")
        with self.session() as chat:
            with self.assertRaisesRegex(transport.runtime.LLMNotSent, "^cloud_guard$"):
                self.stage(chat, "summary")
            self.assertEqual(transport.inference_requests(), [])
        self.assertEqual(self.cloud.posts, ["openai"])
        self.assertEqual(len(self.cloud.ledger.artifacts("cloud_usage_reserve")), 1)
        self.assertFalse(self.cloud.ledger.artifacts("cloud_usage_disposition"))
