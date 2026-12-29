"""Resume paid semantic stages on their own provider after an automatic priority change."""
from contextlib import contextmanager
import hashlib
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
import mcs_util
from mcs_util import payload_hash
import provider_registry
import provider_settings
import semantic_drain
import semantic_extraction
import semantic_job_processor
import semantic_llm
import semantic_policy
import semantic_runtime as runtime
import semantic_store
import semantic_transport as transport
import test_cloud_switch_settlement as settlement


class Interrupted(BaseException):
    pass


def interrupt_after_receipt():
    record = cloud_usage_record.record_result

    def stop(*args, **kwargs):
        record(*args, **kwargs)
        raise Interrupted()

    return patch.object(cloud_usage_record, "record_result", stop)


def capture_history(ledger):
    with ledger.db as db:
        db.execute("UPDATE messages SET first_seen=?", (time.time() - 1200,))
        db.execute("UPDATE message_revisions SET observed_at=?", (time.time() - 1200,))
        cloud_policy.capture_history_tx(db, "synthetic-scope", time.time())


class SemanticJobSwitch(unittest.TestCase):
    """Exercise the real job, configuration loader and guard across the HTTP boundary."""

    def setUp(self):
        self.cloud = cloud = settlement.CloudSwitchSettlement()
        self.enterContext(cloud.scenario("semantic_backlog", body="synthetic. " * 280 + "tail."))
        self.enterContext(patch.object(time, "monotonic", return_value=100))
        self.enterContext(patch.object(transport, "HOME", cloud_inference.HOME))
        self.path = cloud.env.parent / "config.json"
        for module in (transport, cloud_inference):
            self.enterContext(patch.object(module, "load_config", self.load))
        cloud.cfg["semantic"] = {"mode": "assist", "judge": "jev", "project_ids": [1],
                                 "loop_mode": "shadow", "summary_mode": "off", "job_budget_seconds": 1260}
        cloud.block["routes"] = ["semantic_backlog"]
        cloud.reply = '{"facts":[{"statement":"synthetic"}]}'
        self.common, self.providers = provider_settings.split_legacy(
            cloud.cfg, {model: name for name, model in cloud_policy.PROVIDERS.items()})
        self.ledger = cloud.ledger
        self.ledger.semantic_seed(1, [1], {"source": "history_import"})
        capture_history(self.ledger)

    def save(self):
        data = self.path.parent / "data"
        data.mkdir(mode=0o700, exist_ok=True)
        authority = {"version": provider_settings.SINGLE_FILE_AUTHORITY_VERSION, "state": "committed",
                     "common_policy_sha256": provider_settings.common_policy_digest(self.common),
                     "files": {name: hashlib.sha256(provider_settings._json_bytes(value)).hexdigest()
                               for name, value in self.providers.items()}}
        for path, value in ((self.path, {**self.common, "provider_settings": self.providers}),
                            (data / ".provider-settings-authority.json", authority)):
            path.write_bytes(provider_settings._json_bytes(value))
            path.chmod(0o600)

    def load(self):
        return mcs_util.load_config(str(self.path))

    def process(self):
        job = self.ledger.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone()
        scfg, errors, generation = semantic_drain._drain_config(self.load(), {"errors": []})
        self.assertFalse(errors)
        self.diagnostics = {"code": None}
        return semantic_job_processor._process_job(
            self.ledger, scfg, job, None, None, time.monotonic() + 1800, cfg_path=str(self.path),
            config_generation=generation, lane="backlog", cloud_only=True, cloud_transport=self.cloud.transport,
            diagnostics=self.diagnostics, jev_skip="disabled")

    def assert_completed(self, expected_model):
        self.assertEqual(self.process(), "done", self.diagnostics)
        self.assertEqual(cloud_inference.resolve_cloud_settings(self.load())["provider"], "anthropic")
        self.assertEqual(self.cloud.posts, ["openai", "openai"])
        first, second = (json.loads(row["meta"]) for row in self.ledger.artifacts("cloud_usage_reserve"))
        self.assertEqual(first["model"], expected_model)
        self.assertNotEqual(first["logical_request_fp"], second["logical_request_fp"])
        for key in ("owner", "input_binding", "model", "profile", "effort"):
            self.assertEqual(first.get(key), second.get(key))
        facts, = self.ledger.artifacts(semantic_policy.KIND_FACTS)
        self.assertEqual(json.loads(facts["meta"])["inference_requests"],
                         [first["reservation_id"], second["reservation_id"]])
        self.assertEqual(len(self.ledger.artifacts(semantic_extraction.KIND_CHUNK)), 2)
        self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))
        results = [json.loads(row["meta"]) for row in self.ledger.artifacts("cloud_usage_result")]
        self.assertEqual([(r["http_class"], r.get("disposition")) for r in results], [("http_200", None)] * 2)

    def test_auto_switch_during_first_chunk_keeps_the_senders_model(self):
        model = provider_registry.PROVIDER_MODULES["openai"].SOL62_MODEL
        self.providers["openai"]["model"] = model
        self.save()
        self.assertEqual(self.load()["cloud_llm"]["model"], model)
        self.assert_completed(model)
        self.assertNotIn("model", self.load()["cloud_llm"])

    def test_auto_switch_then_restart_recovers_the_answer_before_sending_the_remainder(self):
        self.providers["openai"]["profiles"] = {"backlog": "sol-medium"}
        self.providers["anthropic"]["profiles"] = {"backlog": "haiku-medium"}
        self.save()
        with interrupt_after_receipt(), self.assertRaises(Interrupted):
            self.process()
        self.assertEqual(self.cloud.posts, ["openai"])
        self.assertFalse(self.ledger.artifacts(semantic_extraction.KIND_CHUNK))
        self.assertIn("provider_profiles", self.load()["cloud_llm"])
        self.assert_completed(provider_registry.PROVIDER_MODULES["openai"].SOL_MODEL)

    def test_live_cap_stops_only_the_next_chunk_after_a_switch(self):
        self.providers["openai"]["profiles"] = {"backlog": "luna-medium"}
        self.save()
        before = runtime.config_generation(self.load())

        def stop():
            self.cloud.switch()
            self.providers["openai"]["budget"]["daily_cost_limit_usd"] = 0
            self.save()

        self.cloud.on_post = stop
        self.assertEqual(self.process(), "deferred")
        self.assertEqual(runtime.config_generation(self.load()), before)
        self.assertEqual(self.cloud.posts, ["openai"])
        self.assertEqual(len(self.ledger.artifacts(semantic_extraction.KIND_CHUNK)), 1)
        self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))
        self.cloud.on_post = self.cloud.switch
        self.providers["openai"]["budget"]["daily_cost_limit_usd"] = 1
        self.save()
        self.assertEqual(self.process(), "done")
        self.assertEqual(self.cloud.posts, ["openai", "openai"])

    def test_switch_does_not_hide_an_edit_to_the_original_profile(self):
        self.providers["openai"]["profiles"] = {"backlog": "sol-medium"}
        self.save()

        def edit():
            self.cloud.switch()
            self.providers["openai"]["profiles"]["backlog"] = "sol-high"
            self.save()

        self.cloud.on_post = edit
        self.assertEqual(self.process(), "stale")
        self.assertEqual(self.diagnostics["code"], "generation_changed")
        result, = self.ledger.artifacts("cloud_usage_result")
        self.assertEqual(json.loads(result["meta"])["disposition"], "discarded_scope")
        self.assertEqual(self.cloud.posts, ["openai"])
        self.assertFalse(self.ledger.artifacts(semantic_extraction.KIND_CHUNK))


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
        capture_history(cloud.ledger)
        self.bundle = semantic_store.thread_bundle(cloud.ledger.db, 1, 1, [1, 2])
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
        with self.session() as chat, interrupt_after_receipt(), self.assertRaises(Interrupted):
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
