"""Synthetic HTTP and real accounting for provider switches across a paid request."""
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime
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
import cloud_usage_tally
import external_transfer
from ledger import Ledger
from mcs_contract import Message, UnreadPatient
import mcs_util
import provider_registry


class CloudSwitchSettlement(unittest.TestCase):
    @contextmanager
    def scenario(self, route="patient_context", original="openai", *, pinned=False, implicit=False):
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
            self.ledger.save_messages([Message(1, 1, None, 1, "synthetic", "user", "", "",
                day + "T10:00:00+09:00", "<p>synthetic</p>", "full", False, 0)])
            yield

    def switch(self, *, other="on", original="on", replace=False):
        lines = []
        for provider, enabled in ((self.other, other), (self.original, original)):
            key = provider_registry.PROVIDER_MODULES[provider].KEY_ENV
            value = "changed" if replace and provider == self.original else provider
            lines.extend([f"{key}=synthetic-{value}", f"{mcs_util.provider_switches()[key]}={enabled}"])
        self.env.write_text("\n".join(lines) + "\n")
        self.env.chmod(0o600)

    def transport(self, call, *args, **kwargs):
        if call is time.sleep:
            return
        method, body, _timeout = args
        self.assertEqual(method, "POST")
        self.posts.append(call.__self__.PROVIDER)
        self.on_post()
        if self.status != 200:
            return self.status, {"Retry-After": "0"}, b"{}"
        reply = {"model": body["model"], "usage": {"input_tokens": 2, "output_tokens": 1}}
        if self.posts[-1] == "openai":
            reply.update(status="completed", service_tier="default", output=[{"type": "message",
                "role": "assistant", "content": [{"type": "output_text", "text": "{}"}]}])
            reply["usage"].update(total_tokens=3, input_tokens_details={"cached_tokens": 0, "cache_write_tokens": 0})
        else:
            reply.update(stop_reason="end_turn", content=[{"type": "text", "text": "{}"}])
        return 200, {}, json.dumps(reply).encode()

    def unit(self, *, binding="original"):
        pin = None
        if self.pinned:
            pin = cloud_profile_contract.route_contract(self.cfg, {"provider": self.original},
                route=self.route, purpose="patient_context" if self.route == "patient_context" else "backlog",
                root=cloud_inference.HOME)
            self.assertIsNotNone(pin)
        return cloud_inference.CloudInferenceUnit(self.ledger, self.cfg, route=self.route, project_id=1,
            unit_key="synthetic", message_id=1, deadline=time.monotonic() + 120,
            current=lambda: self.current, dispatch=lambda call, **kw: call(), transport=self.transport,
            input_binding=mcs_util.payload_hash(binding), pin=pin, max_attempts=2)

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
