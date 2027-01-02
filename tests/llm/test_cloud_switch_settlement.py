"""Synthetic HTTP and real accounting for provider switches across a paid request."""
from contextlib import closing, contextmanager, ExitStack, nullcontext
from datetime import datetime
from itertools import product
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import cloud_backlog
import cloud_client
import cloud_inference
import cloud_policy
import cloud_profile_contract
import cloud_request_guard
import cloud_usage_record
import cloud_usage_tally
import external_transfer
import extract_llm
import extract_llm_prepare
import extract_llm_provider
import extract_llm_runner
import extract_llm_selection
import extract_llm_source_contract
import extraction_context
import inference_dependency_loss
from ledger import Ledger
from mcs_contract import Message, UnreadPatient
import mcs_util
import patient_context_refresh as refresh
import provider_registry


class ExplicitProviderSwitch(unittest.TestCase):
    def test_only_one_exact_grant_in_the_private_credential_file_counts(self):
        for key, switch in mcs_util.provider_switches().items():
            with self.subTest(key=key), TemporaryDirectory() as root, patch.dict(os.environ, {switch: "on"}):
                env = Path(root) / ".env"
                self.assertFalse(mcs_util.provider_enabled(key, root, require_explicit=True))
                for setting, expected in (("", False), ("=off", False), ("=on", True), ("=ON", None),
                                          ("=on\n" + switch + "=on", None),
                                          ("=on\n\ufeff" + switch + "=off", None),
                                          ("=on\nexport " + switch + "=on", None)):
                    env.write_text(f"{key}=synthetic\n" + (switch + setting if setting else ""))
                    env.chmod(0o600)
                    self.assertIs(mcs_util.provider_enabled(key, root, require_explicit=True), expected)
                    self.assertEqual(bool(mcs_util.private_env_value(key, root, require_explicit=True)),
                                     expected is True)
                    if not setting:
                        self.assertTrue(mcs_util.provider_enabled(key, root))
                        self.assertTrue(mcs_util.private_env_value(key, root))
                        self.assertEqual(mcs_util.private_env_problem(key, root, require_explicit=True),
                                         "provider_disabled")
                for credential in ("", f"{key}=", f"{key}=a\n{key}=b", f"{key}=a b"):
                    env.write_text(f"{switch}=on\n{credential}")
                    self.assertIsNone(mcs_util.private_env_value(key, root, require_explicit=True))
                env.write_text(f"{switch}=on\n{key}=synthetic")
                env.chmod(0o644)
                self.assertIsNone(mcs_util.private_env_value(key, root, require_explicit=True))


class CloudSwitchSettlement(unittest.TestCase):
    @contextmanager
    def scenario(self, route="patient_context", original="openai", *, pinned=False, implicit=False,
                 mid=1, body="synthetic"):
        other, = set(provider_registry.CLOUD_PROVIDERS) - {original}
        self.original, self.other = original, other
        self.route, self.pinned = route, pinned
        self.block = {"provider": "auto", "provider_order": [other, original],
                      "provider_budgets": {name: {"daily_cost_limit_usd": 1, "monthly_cost_limit_usd": 2}
                                           for name in (other, original)}}
        if not implicit:
            self.block.update(mode="on", project_ids=[1])
        self.cfg = {"cloud_llm": self.block}
        self.current, self.posts, self.status = True, [], 200
        self.reply = "{}"
        self.review = {"state": "not_required", "auto_enable": True}
        self.on_post = self.switch
        day = max(module.PRICE_CHECKED_ON for module in provider_registry.PROVIDER_MODULES.values())
        now = datetime.fromisoformat(day).replace(hour=12, tzinfo=cloud_policy.JST).timestamp()
        with (TemporaryDirectory() as root, patch.object(cloud_inference, "HOME", root),
              patch.object(mcs_util, "HOME", root), patch.object(time, "time", return_value=now),
              patch.object(cloud_inference, "load_config", lambda: self.cfg),
              patch.object(external_transfer, "status", lambda root=None: self.review),
              patch.object(cloud_inference.writer_lock, "updater_state", return_value=(False, 1)),
              patch.object(cloud_backlog, "owner_alive", return_value=True),
              patch.object(cloud_backlog, "request_slot", lambda *_: nullcontext(True)),
              patch.dict(os.environ, {cloud_policy.BACKLOG_WORKER_ENV: "1"}),
              patch("socket.socket.connect", side_effect=AssertionError("network forbidden")),
              closing(Ledger(str(Path(root) / "synthetic.db"))) as self.ledger):
            self.env = Path(root) / ".env"
            self.switch(other="off")
            self.ledger.save_patient(UnreadPatient(1, "medical", "synthetic", "", "", ""))
            self.ledger.save_messages([Message(mid, 1, None, 1, "synthetic", "user", "", "",
                day + "T10:00:00+09:00", f"<p>{body}</p>", "full", False, 0)])
            yield

    def switch(self, *, other="on", original="on", replace=False):
        lines = []
        for provider, enabled in ((self.other, other), (self.original, original)):
            key = provider_registry.PROVIDER_MODULES[provider].KEY_ENV
            value = "changed" if replace and provider == self.original else provider
            lines.append(f"{key}=synthetic-{value}")
            if enabled is not None:
                lines.append(f"{mcs_util.provider_switches()[key]}={enabled}")
        self.env.write_text("\n".join(lines) + "\n")
        self.env.chmod(0o600)

    def transport(self, call, *args, **kwargs):
        if call is time.sleep:
            return
        return self.post(call.__self__, *args, **kwargs)

    def post(self, client, method, body, timeout, **kwargs):
        self.assertEqual(method, "POST")
        self.posts.append(client.PROVIDER)
        self.on_post()
        if self.status != 200:
            return self.status, {"Retry-After": "0"}, b"{}"
        reply = {"model": body["model"], "usage": {"input_tokens": 2, "output_tokens": 1}}
        if self.posts[-1] == "openai":
            reply.update(status="completed", service_tier="default", output=[{"type": "message",
                "role": "assistant", "content": [{"type": "output_text", "text": self.reply}]}])
            reply["usage"].update(total_tokens=3, input_tokens_details={"cached_tokens": 0, "cache_write_tokens": 0})
        else:
            reply.update(stop_reason="end_turn", content=[{"type": "text", "text": self.reply}])
        return 200, {}, json.dumps(reply).encode()

    @contextmanager
    def callers(self, route, original="openai", *, mid=1, body="synthetic"):
        with self.scenario(route, original, mid=mid, body=body), ExitStack() as stack:
            self.block["routes"] = [route]
            self.cfg["semantic"] = {"mode": "off"}
            for module in (extract_llm, extract_llm_provider, extract_llm_selection, extract_llm_prepare):
                stack.enter_context(patch.object(module, "HOME", cloud_inference.HOME))
            for module in (extract_llm, extract_llm_runner, extract_llm_selection, extract_llm_prepare):
                stack.enter_context(patch.object(module, "load_config", lambda: self.cfg))
            stack.enter_context(patch.object(extract_llm_source_contract, "_WRITER_STATE", (False, 1)))
            for module in provider_registry.PROVIDER_MODULES.values():
                stack.enter_context(patch.object(module.client_class(), "request",
                    lambda client, *args, **kw: self.post(client, *args, **kw)))
            yield

    def seed_local_extraction(self):
        db = self.ledger.db
        row = dict(db.execute("SELECT * FROM messages WHERE message_id=1").fetchone())
        row.update(_source_binding=inference_dependency_loss.source_binding(db, 1, 1),
                   _target=("", "synthetic"))
        integrity = {"completeness_chunks": 1, "completeness": {
            "0": {"state": "hint_gaps_resolved", "remaining_hint_candidates": 0}}}
        with db:
            db.execute("UPDATE patients SET fetch_state='complete', history_floor=-1 WHERE project_id=1")
            self.assertEqual(extract_llm._replace_current_tx(self.ledger, row, '{"summary":"synthetic"}',
                             integrity=integrity, extra_meta={"thin_retried": True}), "written")
        return row

    def seed_summary(self):
        self.seed_local_extraction()
        self.on_post = lambda: None
        self.reply = '{"new":[{"u":[0],"category":"living","subject":"unspecified","details":[]}]}'
        self.save_context(self.context_work("B"))
        self.assertEqual(self.posts, [self.original])
        self.on_post = self.switch
        self.reply = '{"fact_ids":["1"]}'

    def context_work(self, lane="A"):
        db = self.ledger.db
        snapshot = refresh._snapshot(db, 1, self.cfg, hydrate=False, source_keys=[1])
        plan = refresh._generation_plan(db, 1, self.cfg, snapshot, time.time()) if lane == "A" else None
        claim = refresh._Claim(1, lane, snapshot, {}, refresh._published_version(db, 1), [1],
                               plan, None, {}, {}, time.monotonic())
        unit, error = refresh._open_unit(self.ledger, self.cfg, claim, now=time.time(),
            workday_id=refresh.workday_window(time.time())[0], deadline=time.monotonic() + 600,
            admit=lambda: True, complete=None, local_admit=lambda: False, role="cloud")
        self.assertIsNone(error)
        self.assertIsNone(refresh._work_unit(unit))
        return unit

    def save_context(self, unit):
        self.assertIsNone(unit.failure)
        self.assertIsNone(unit.deferred_reason)
        self.assertIsNone(refresh._read_save_proofs(unit))
        self.assertIsNone(refresh._save_unit(unit, os.open(os.devnull, os.O_RDONLY)))

    def test_priority_switch_during_real_overview_preserves_original_response(self):
        for restart in (None, "on", "off"):
            with self.subTest(restart=restart), self.callers("patient_context"):
                self.seed_summary()
                unit = self.context_work()
                self.assertIsNone(unit.failure)
                self.assertIsNone(unit.deferred_reason)
                current = refresh._snapshot(self.ledger.db, 1, self.cfg, source_keys=[1])
                self.assertNotEqual(current["source_sig"], unit.snapshot["source_sig"])
                self.assertEqual(current["input_sig"], unit.snapshot["input_sig"])
                if restart is not None:
                    # Lose the in-memory answer after settlement but before saving the overview.
                    unit.return_generation("unknown")
                    self.switch(other=restart)
                    resumed = self.context_work()
                    self.assertTrue(resumed.generation_decision["resume"])
                    self.assertEqual(resumed.meta["cloud_receipts"], unit.meta["cloud_receipts"])
                    unit = resumed
                self.save_context(unit)
                doc, meta = refresh._latest(self.ledger.db, refresh.KIND, 1)
                self.assertEqual(doc["summary"][0]["text"], "synthetic")
                self.assertEqual(meta["provider"]["backend"], self.original)
                self.assertEqual(self.posts, [self.original, self.original])  # scan and overview
                self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))

    def test_overview_restart_checks_the_key_used_for_the_paid_answer(self):
        with self.callers("patient_context"):
            self.seed_summary()
            paid = self.context_work()
            self.assertIsNone(paid.deferred_reason)
            paid.return_generation("unknown")
            self.switch(replace=True)
            held = self.context_work()
            self.assertTrue(held.generation_decision["resume"])
            self.assertIsNone(held.result)
            self.assertEqual(held.deferred_reason, "patient_context_readiness_unverified")
            self.assertNotIn("cloud_receipts", held.meta)
            self.assertFalse(self.ledger.artifacts(refresh.KIND))
            self.assertEqual(self.posts, [self.original, self.original])
            self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))
            held.return_generation("unknown")
            self.switch()
            recovered = self.context_work()
            self.save_context(recovered)
            self.assertEqual(recovered.meta["cloud_receipts"], paid.meta["cloud_receipts"])
            self.assertEqual(self.posts, [self.original, self.original])

    def test_overview_restart_checks_sender_before_retrying_an_unanswered_send(self):
        class Interrupted(BaseException):
            pass

        for failure in ("timeout", "http_500"):
            for proof, priority in product(("changed", "legacy", "same"), ("off", "on")):
                with self.subTest(failure=failure, proof=proof, priority=priority), self.callers("patient_context"):
                    self.seed_summary()
                    self.on_post = lambda: None
                    self.status = 500

                    def fail():
                        raise TimeoutError()

                    if failure == "timeout":
                        self.on_post = fail
                    record = cloud_usage_record.record_result

                    def stop_after_receipt(*args, **kwargs):
                        record(*args, **kwargs)
                        raise Interrupted()

                    with patch.object(cloud_usage_record, "record_result", stop_after_receipt):
                        with self.assertRaises(Interrupted):
                            self.context_work()
                    self.assertEqual(self.posts, [self.original, self.original])
                    results = self.ledger.artifacts("cloud_usage_result")
                    self.assertEqual(len(results), 2)
                    failure_field = "error_kind" if failure == "timeout" else "http_class"
                    self.assertIn(failure, [json.loads(row["meta"])[failure_field] for row in results])
                    if proof == "legacy":
                        with self.ledger.db as db:
                            db.execute("UPDATE artifacts SET meta=json_remove(meta, '$.credential_tag_v1') "
                                       "WHERE artifact_id=(SELECT max(artifact_id) FROM artifacts "
                                       "WHERE kind='cloud_usage_reserve')")
                    before = cloud_usage_tally.usage_report(self.ledger)
                    self.status = 200
                    self.on_post = lambda: None
                    self.switch(other=priority, replace=proof == "changed")
                    self.assertEqual(cloud_inference.resolve_cloud_settings(self.cfg)["provider"],
                                     self.other if priority == "on" else self.original)
                    with patch.object(time, "time", return_value=time.time() + 1800):
                        resumed = self.context_work()
                        if proof == "same":
                            self.save_context(resumed)
                    self.assertTrue(resumed.generation_decision["resume"])
                    if proof == "same":
                        self.assertIsNone(resumed.deferred_reason)
                        self.assertIsNotNone(resumed.result)
                        self.assertEqual(self.posts, [self.original] * 3)
                        self.assertEqual(self.ledger.artifacts("cloud_usage_result")[:2], results)
                        self.assertEqual(cloud_usage_tally.usage_report(self.ledger)["daily_requests"], 3)
                        reservations = self.ledger.artifacts("cloud_usage_reserve")
                        _, failed, retried = [json.loads(r["meta"]) for r in reservations]
                        fields = ("unit_key", "input_binding", "request_fp", "model", "effort", "profile", "max_tokens")
                        for field in fields:
                            self.assertEqual(retried[field], failed[field])
                        self.assertNotIn("pin", retried)
                    else:
                        self.assertIsNone(resumed.result)
                        self.assertEqual(resumed.deferred_reason, "patient_context_readiness_unverified")
                        self.assertEqual(self.posts, [self.original] * 2)
                        self.assertEqual(before, cloud_usage_tally.usage_report(self.ledger))
                        self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))

    def test_priority_switch_cannot_rebind_an_overview(self):
        for change in ("patient", "occurrence", "key", "review"):
            with self.subTest(change=change), self.callers("patient_context"):
                self.seed_summary()

                def revoke():
                    self.switch(replace=change == "key")
                    if change == "review":
                        self.review = {"state": "acknowledged", "acknowledged": {"services": [self.other]}}
                    with self.ledger.db as db:
                        if change == "patient":
                            db.execute("UPDATE patients SET karte_id=99 WHERE project_id=1")
                        elif change == "occurrence":
                            db.execute("UPDATE messages SET first_seen=first_seen+1 WHERE message_id=1")

                self.on_post = revoke
                unit = self.context_work()
                self.assertIsNone(unit.result)
                result = self.ledger.artifacts("cloud_usage_result")[-1]
                self.assertEqual(json.loads(result["meta"])["disposition"], "discarded_scope")
                self.assertEqual(self.posts, [self.original, self.original])

    def seed_extraction(self):
        self.assertEqual(cloud_profile_contract.distributed_provider(self.cfg, ("reextract", "3")), self.other)
        db = self.ledger.db
        self.reply = '{"symptoms":[]}'
        with db:
            db.execute("UPDATE messages SET first_seen=?", (time.time() - 1200,))
            db.execute("UPDATE message_revisions SET observed_at=?", (time.time() - 1200,))
            cloud_policy.capture_history_tx(db, "synthetic", time.time())
        row = dict(db.execute("SELECT * FROM messages WHERE message_id=3").fetchone())
        self.ledger.artifact_add(extract_llm.KIND, "{}", project_id=1, message_id=3,
            meta={"hash": row["content_hash"], "extract_version": extract_llm.EXTRACT_VERSION - 1})
        return row

    def run_extraction(self, seconds=0):
        with patch.object(time, "time", return_value=time.time() + seconds):
            return extract_llm.run_pending(self.ledger, limit=1, background=True, cloud_only=True)

    def test_priority_switch_between_extraction_passes_reuses_the_paid_frame(self):
        with self.callers("reextract", mid=3):
            row = self.seed_extraction()

            record = cloud_inference.cloud_usage_record.record_result

            def interrupt(*args, **kwargs):
                record(*args, **kwargs)
                raise cloud_inference.CloudObservationIncomplete("synthetic_interruption")

            with patch.object(cloud_inference.cloud_usage_record, "record_result", interrupt):
                first = self.run_extraction()
            self.assertEqual(first["done"], 0)
            self.assertEqual(self.posts, [self.original], first)
            frame, = self.ledger.artifacts(extraction_context.KIND)
            self.assertEqual(cloud_inference.resolve_cloud_settings(self.cfg)["provider"], self.other)
            # Resume after the interrupted pass's bounded claim has expired.
            resumed = self.run_extraction(1800)
            self.assertEqual(resumed["done"], 1, resumed)
            self.assertEqual(extract_llm.cloud_completion_any(self.ledger.db, row)[1]["backend"], self.original)
            self.assertEqual(self.ledger.artifacts(extraction_context.KIND), [frame])
            self.assertEqual(self.posts, [self.original])
            self.assertEqual(len(self.ledger.artifacts("cloud_usage_reserve")), 1)
            self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))

    def test_priority_switch_during_split_extraction_finishes_only_unsent_chunks(self):
        for restart in (None, "cap", "off"):
            with (self.subTest(restart=restart),
                  self.callers("reextract", mid=3, body="確認。" * 5 + "<br>" + "変更。" * 5)):
                row = self.seed_extraction()
                self.assertEqual(len(extract_llm_prepare.plan_chunks(row["body_text"])), 2)
                if restart:
                    budget = self.block["provider_budgets"][self.original]

                    def pause_sender():
                        if restart == "off":
                            self.switch(original="off")
                        else:
                            self.switch()
                            budget["daily_cost_limit_usd"] = 0

                    self.on_post = pause_sender
                    self.assertEqual(self.run_extraction()["done"], 0)
                    self.assertEqual(len(self.ledger.artifacts("extract_llm_chunk")), 1)
                    self.assertEqual(self.posts, [self.original])
                    self.on_post = self.switch
                    if restart == "cap":
                        budget["daily_cost_limit_usd"] = 1
                        self.switch(replace=True)
                    self.assertEqual(self.run_extraction(1800)["done"], 0)
                    self.assertEqual(self.posts, [self.original])
                    self.switch()
                result = self.run_extraction(3600 if restart else 0)
                self.assertEqual(result["done"], 1, result["defer_reasons"])
                self.assertEqual(self.posts, [self.original, self.original])
                self.assertEqual(extract_llm.cloud_completion_any(self.ledger.db, row)[1]["backend"], self.original)
                self.assertEqual(len(self.ledger.artifacts(extraction_context.KIND)), 1)
                reservations = self.ledger.artifacts("cloud_usage_reserve")
                self.assertEqual(len(reservations), 2)
                self.assertEqual(len({json.loads(r["meta"])["logical_request_fp"] for r in reservations}), 2)
                self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))

    def unit(self, *, binding="original", max_attempts=2, current=None):
        pin = None
        if self.pinned:
            pin = cloud_profile_contract.route_contract(self.cfg, {"provider": self.original},
                route=self.route, purpose="patient_context" if self.route == "patient_context" else "backlog",
                root=cloud_inference.HOME)
            self.assertIsNotNone(pin)
        return cloud_inference.CloudInferenceUnit(self.ledger, self.cfg, route=self.route, project_id=1,
            unit_key="synthetic", message_id=1, deadline=time.monotonic() + 120,
            current=current or (lambda: self.current), dispatch=lambda call, **kw: call(), transport=self.transport,
            input_binding=mcs_util.payload_hash(binding), pin=pin, max_attempts=max_attempts)

    def ask(self, unit, prompt="synthetic prompt"):
        return unit(prompt, deadline=time.monotonic() + 60, max_tokens=100)

    def test_auto_priority_change_keeps_the_original_paid_response(self):
        for route in ("patient_context", "reextract"):
            for original in ("openai", "anthropic"):
                with self.subTest(route=route, original=original), self.scenario(route, original):
                    unit = self.unit()
                    self.assertIsNone(unit.pin)
                    answer = self.ask(unit)
                    unit.commit_guard()
                    self.assertEqual(cloud_inference.resolve_cloud_settings(self.cfg)["provider"], self.other)
                    report = cloud_usage_tally.usage_report(self.ledger)
                    self.assertEqual((report["daily_requests"], report["unresolved_requests"]), (1, 0))
                    self.assertFalse(report["pricing_unverified"])
                    self.assertEqual(report["providers"][original]["cost_usd"], report["settled_cost_usd"])
                    for switch in ("on", "off"):
                        self.switch(other=switch)
                        resumed = self.unit()
                        self.assertEqual((resumed.scope, resumed.contract), (unit.scope, unit.contract))
                        saved = self.ask(resumed)
                        self.assertTrue(saved.pop("reused_response"))
                        self.assertEqual(saved, answer)
                        self.assertEqual(resumed.completed_reservations, unit.completed_reservations)
                    self.assertEqual(self.posts, [original])
                    self.assertEqual(cloud_usage_tally.usage_report(self.ledger), report)
                    self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))

    def test_stopping_the_sender_keeps_only_the_already_paid_answer(self):
        for route, pinned in (("patient_context", False), ("patient_context", True),
                              ("reextract", False), ("reextract", True)):
            with self.subTest(route=route, pinned=pinned), self.scenario(route, pinned=pinned, implicit=True):
                self.on_post = lambda: self.switch(original="off", other="on" if pinned else "off")
                unit = self.unit()
                answer = self.ask(unit)
                self.assertIsNone(cloud_policy.provider_key(self.original, cloud_inference.HOME))
                with self.assertRaises(cloud_inference.CloudFallback):
                    unit.guard()
                with self.assertRaises(cloud_inference.CloudFallback):
                    self.ask(unit, "another synthetic prompt")
                unit.commit_guard()
                self.switch(other="off")
                recovered = self.ask(self.unit())
                self.assertTrue(recovered.pop("reused_response"))
                self.assertEqual(recovered, answer)
                self.assertEqual(self.posts, [self.original])
                self.assertEqual(len(self.ledger.artifacts("cloud_usage_reserve")), 1)
                self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))

    def test_switch_uses_the_senders_own_split_settings(self):
        with self.scenario("reextract"):
            self.block["model"] = "gpt-6.2-sol"
            original_view = {"cloud_llm": dict(self.block)}

            def view(path, *, provider, wait):
                return original_view if provider == self.original else self.cfg

            def move():
                self.switch()
                self.block.pop("model", None)

            self.on_post = move
            with (patch.object(mcs_util, "_provider_config_active", return_value=True),
                  patch.object(mcs_util, "load_config_checked", view)):
                first = self.ask(self.unit())
                self.assertEqual(first["model"], "gpt-6.2-sol")
                recovered = self.ask(self.unit())
                self.assertTrue(recovered.pop("reused_response"))
                self.assertEqual(recovered, first)
                self.assertEqual(self.posts, [self.original])

    def test_an_alternate_for_new_work_cannot_validate_a_stale_sender_profile(self):
        with self.scenario("reextract", "anthropic"):
            self.block["provider_order"] = [self.original, self.other]
            self.block["provider_budgets"][self.original]["daily_cost_limit_usd"] = 0.05
            unit = self.unit()
            self.assertEqual(unit.selection["profile"], "haiku-medium")
            self.switch()
            self.block["provider_profiles"] = {self.original: {"backlog": "sonnet-high"}}
            chosen, errors = cloud_profile_contract.resolve_profile(
                self.cfg, route=self.route, purpose="backlog", root=cloud_inference.HOME,
                ledger=self.ledger, ordered=True)
            self.assertFalse(errors)
            self.assertEqual(chosen["provider"], self.other)
            with self.assertRaisesRegex(cloud_inference.CloudObservationIncomplete, "cloud_profile_changed"):
                self.ask(unit)
            self.assertFalse(self.posts or self.ledger.artifacts("cloud_usage_reserve"))

    def test_a_switch_never_hides_loss_of_the_original_grant(self):
        for change in ("replace", "replace_stopped", "review", "review_stopped", "source",
                       "mode", "shadow", "dry_run", "project", "route", "provider", "order", "model"):
            with self.subTest(change=change), self.scenario():
                def revoke():
                    self.switch(original="off" if change.endswith("_stopped") else "on",
                                replace=change.startswith("replace"))
                    if change.startswith("review"):
                        self.review = {"state": "acknowledged", "acknowledged": {"services": [self.other]}}
                    elif change == "source":
                        self.current = False
                    elif not change.startswith("replace"):
                        self.block.update({
                            "mode": {"mode": "off"}, "shadow": {"mode": "shadow"}, "dry_run": {"mode": "dry_run"},
                            "project": {"exclude_project_ids": [1]}, "route": {"routes": ["reextract"]},
                            "provider": {"provider": self.other}, "order": {"provider_order": [self.original, self.other]},
                            "model": {"model": "gpt-6.2-sol"},
                        }[change])
                self.on_post = revoke
                unit = self.unit()
                with self.assertRaisesRegex(cloud_inference.CloudFallback, "cloud_unit_changed"):
                    self.ask(unit)
                result, = self.ledger.artifacts("cloud_usage_result")
                self.assertEqual(json.loads(result["meta"])["disposition"], "discarded_scope")
                self.assertEqual(self.posts, [self.original])

    def test_unknown_switch_holds_without_discarding_or_sending(self):
        with self.scenario():
            self.on_post = lambda: self.switch(original="invalid")
            with self.assertRaises(cloud_inference.CloudObservationIncomplete):
                self.ask(self.unit())
            self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))
            self.switch()
            self.assertTrue(self.ask(self.unit())["reused_response"])
            self.assertEqual(self.posts, [self.original])

    def test_missing_or_wrong_sender_proof_preserves_accounting_without_a_resend(self):
        for proof in ("missing", "mismatched"):
            with self.subTest(proof=proof), self.scenario("patient_context", "anthropic", pinned=True):
                self.ask(self.unit())
                before = cloud_usage_tally.usage_report(self.ledger)
                for kind in ("cloud_usage_reserve", "cloud_usage_result"):
                    row, = self.ledger.artifacts(kind)
                    for provider in (self.original, self.other):
                        self.assertNotIn("synthetic-" + provider, row["meta"] + row["content"])
                with self.ledger.db as db:
                    if proof == "missing":
                        db.execute("UPDATE artifacts SET meta=json_remove(meta, '$.credential_tag_v1') "
                                   "WHERE kind='cloud_usage_reserve'")
                    else:
                        db.execute("UPDATE artifacts SET meta=json_set(meta, '$.credential_tag_v1', ?) "
                                   "WHERE kind='cloud_usage_reserve'", ("0" * 64,))
                with self.assertRaisesRegex(cloud_inference.CloudObservationIncomplete, "cloud_key_unverified"):
                    self.ask(self.unit())
                self.assertEqual(self.posts, [self.original])
                self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))
                self.assertEqual(before, cloud_usage_tally.usage_report(self.ledger))

    def test_review_loss_before_a_send_still_names_the_original_denial(self):
        with self.scenario():
            self.block["provider"] = self.original
            unit = self.unit()
            self.review = {"state": "acknowledged", "acknowledged": {"services": [self.other]}}
            with self.assertRaisesRegex(cloud_inference.CloudFallback, "cloud_unit_changed"):
                self.ask(unit)
            self.assertEqual(unit.refusal, ("pre_send", "provider_not_approved"))
            self.assertFalse(self.posts or self.ledger.artifacts("cloud_usage_reserve"))

    def test_switch_after_reservation_prevents_the_first_post(self):
        with self.scenario():
            unit = self.unit()
            reserve = unit.reserve

            def stop_after_reserve(body, timeout):
                reservation = reserve(body, timeout)
                self.switch(original="off")
                return reservation

            unit.reserve = stop_after_reserve
            with self.assertRaises(cloud_inference.CloudFallback):
                self.ask(unit)
            self.assertFalse(self.posts)
            result, = self.ledger.artifacts("cloud_usage_result")
            self.assertEqual(json.loads(result["meta"])["http_class"], "not_sent")
            self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))

    def test_split_continuation_rechecks_the_sender_before_each_post(self):
        for change in ("off", "key", "mode", "review", "model", "source", "cap"):
            with self.subTest(change=change), self.scenario("reextract"):
                unit = self.unit()
                self.ask(unit)
                reserve = unit.reserve

                def stop_after_reserve(body, timeout):
                    reservation = reserve(body, timeout)
                    if change == "off":
                        self.switch(original="off")
                    elif change == "key":
                        self.switch(replace=True)
                    elif change == "mode":
                        self.block["mode"] = "off"
                    elif change == "review":
                        self.review = {"state": "acknowledged", "acknowledged": {"services": [self.other]}}
                    elif change == "model":
                        self.block["model"] = "gpt-6.2-sol"
                    elif change == "source":
                        self.current = False
                    else:
                        self.block["provider_budgets"][self.original]["daily_cost_limit_usd"] = 0
                    return reservation

                unit.reserve = stop_after_reserve
                with self.assertRaises(cloud_inference.CloudFallback):
                    self.ask(unit, "second synthetic prompt")
                self.assertEqual(self.posts, [self.original])
                self.assertCountEqual([json.loads(r["meta"])["http_class"]
                                       for r in self.ledger.artifacts("cloud_usage_result")], ["http_200", "not_sent"])
                self.assertEqual(cloud_usage_tally.usage_report(self.ledger)["unresolved_requests"], 0)

    def test_switch_between_attempts_never_retries_or_moves_the_request(self):
        for disabled in (False, True):
            with self.subTest(disabled=disabled), self.scenario():
                self.status = 429
                self.on_post = lambda: self.switch(original="off" if disabled else "on")
                unit = self.unit()
                with self.assertRaises(cloud_inference.CloudFallback):
                    self.ask(unit)
                self.assertEqual(unit.refusal, ("after_send", "http_429"))
                self.assertEqual(self.posts, [self.original])
                result, = self.ledger.artifacts("cloud_usage_result")
                self.assertNotIn("disposition", json.loads(result["meta"]))
                self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))

    def test_retry_permission_does_not_outlive_an_explicit_provider_change_or_cover_another_prompt(self):
        with self.scenario():
            self.status = 500
            with self.assertRaises(cloud_inference.CloudFallback):
                self.ask(self.unit(max_attempts=1))
            self.status = 200
            with patch.object(time, "time", return_value=time.time() + 1800):
                unit = self.unit()
                reserve = unit.reserve

                def change_after_reserve(body, timeout):
                    reservation = reserve(body, timeout)
                    self.block["provider"] = self.other
                    return reservation

                unit.reserve = change_after_reserve
                with self.assertRaises(cloud_inference.CloudObservationIncomplete):
                    self.ask(unit)
                self.assertEqual(self.posts, [self.original])
                self.assertEqual(json.loads(self.ledger.artifacts("cloud_usage_result")[-1]["meta"])["http_class"],
                                 "not_sent")
                self.block["provider"] = "auto"
                resumed = self.unit()
                self.ask(resumed)
                with self.assertRaises(cloud_inference.CloudObservationIncomplete):
                    self.ask(resumed, "another synthetic request")
                self.assertEqual(self.posts, [self.original, self.original])

    def test_switch_and_restarts_do_not_reset_the_billed_retry_limit(self):
        with self.scenario():
            self.status = 500
            limit = cloud_request_guard.FAILED_SEND_BILLED_LIMIT
            for attempt in range(limit):
                with patch.object(time, "time", return_value=time.time() + attempt * 1800):
                    unit = self.unit(max_attempts=1)
                    with self.assertRaises(cloud_inference.CloudFallback):
                        self.ask(unit)
                    self.assertEqual(unit.refusal, ("after_send", "http_5xx"))
            self.status = 200
            with (patch.object(time, "time", return_value=time.time() + limit * 1800),
                  self.assertRaises(cloud_client.CloudNotSent)):
                self.ask(self.unit())
            self.assertEqual(self.posts, [self.original] * limit)
            self.assertEqual(len(self.ledger.artifacts("cloud_usage_result")), limit)
            self.assertFalse(self.ledger.artifacts("cloud_usage_disposition"))

    def test_recovery_still_requires_the_original_binding_and_receipt(self):
        with self.scenario("reextract"):
            self.ask(self.unit())
            with self.assertRaises(cloud_client.CloudNotSent):
                self.ask(self.unit(binding="different"))
            with self.ledger.db:
                self.ledger.db.execute("UPDATE artifacts SET content='{}' WHERE kind='cloud_usage_result'")
            with self.assertRaises(cloud_client.CloudNotSent):
                self.ask(self.unit())
            self.assertEqual(self.posts, [self.original])
            self.assertEqual(len(self.ledger.artifacts("cloud_usage_reserve")), 1)


if __name__ == "__main__":
    unittest.main()
