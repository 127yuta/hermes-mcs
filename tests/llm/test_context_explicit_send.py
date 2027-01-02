"""Patient material needs the actual sender's explicit switch for every new cloud attempt."""
from itertools import product
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import api_key_setup
import cloud_client
import cloud_inference
import cloud_mode
import cloud_policy
import cloud_profile_contract
import cloud_request_guard
import cloud_usage_tally
import mcs_util
import patient_context_refresh_readiness as readiness
import provider_registry
import semantic_runtime
import test_cloud_switch_settlement as settlement


ROUTES = ("patient_context", "reextract")


class ExplicitContextSend(unittest.TestCase):
    def setUp(self):
        self.run_cloud = settlement.CloudSwitchSettlement()

    def test_cli_repair_cannot_revive_an_ambiguous_grant(self):
        case = self.run_cloud
        for route, prefix in product(ROUTES, ("export ", "export   ", "export\t", None)):
            with self.subTest(route=route, prefix=prefix), case.scenario(route, "openai"):
                key = provider_registry.PROVIDER_MODULES[case.original].KEY_ENV
                switch = mcs_util.provider_switches()[key]
                extra = f"{prefix}{key}=synthetic-duplicate\n" if prefix else ""
                case.env.write_text(f"{key}=synthetic-old\n{extra}{switch}=on\n")
                case.on_post = lambda: None
                with (patch.object(api_key_setup, "is_terminal", return_value=True),
                      patch("builtins.input", side_effect=["2", "2", "1", "1"]),
                      patch.object(api_key_setup.getpass, "getpass", return_value="sk-synthetic"),
                      patch("builtins.print")):
                    self.assertEqual(api_key_setup.run(case.env.parent), 0)
                if prefix is None:
                    case.ask(case.unit())
                else:
                    with self.assertRaises(cloud_inference.CloudFallback):
                        case.ask(case.unit())
                expected = int(prefix is None)
                self.assertEqual((len(case.ledger.artifacts("cloud_usage_reserve")), len(case.posts)),
                                 (expected, expected))
                self.assertIsNone(mcs_util.stored_provider_key_problem(key, case.env.parent))
                self.assertIs(mcs_util.provider_enabled(key, case.env.parent, require_explicit=True), prefix is None)

    def test_a_control_character_cannot_end_an_explicit_grant(self):
        case = self.run_cloud
        inputs = (('"synthetic"', "on\vINVALID", 0), ("synthetic\vINVALID", "on", 0),
                  ('"synthetic', "on", 0), ('"synthetic"', "on", 1))
        for route, (raw, setting, expected) in product(ROUTES, inputs):
            with self.subTest(route=route, raw=raw, setting=setting), case.scenario(route):
                key = provider_registry.PROVIDER_MODULES[case.original].KEY_ENV
                switch = mcs_util.provider_switches()[key]
                case.env.write_bytes(f"{key}={raw}\r\n{switch}={setting}\r\n".encode())
                case.on_post = lambda: None
                if expected:
                    case.ask(case.unit())
                else:
                    with self.assertRaises(cloud_inference.CloudFallback):
                        case.ask(case.unit())
                self.assertEqual((len(case.ledger.artifacts("cloud_usage_reserve")), len(case.posts)),
                                 (expected, expected))

    def test_strict_switch_and_credential_boundaries(self):
        with TemporaryDirectory() as root:
            env = Path(root) / ".env"
            env.touch(mode=0o600)
            for key, switch in mcs_util.provider_switches().items():
                for sep in "\v\f\r\x1c\x1d\x1e\x85\u2028\u2029":
                    with self.subTest(key=key, sep=sep):
                        env.write_text(f"{key}=synthetic\n{switch}=on{sep}INVALID")
                        self.assertIsNone(mcs_util.provider_enabled(key, root, require_explicit=True))
                        self.assertIsNone(mcs_util.private_env_value(key, root, require_explicit=True))
                        self.assertTrue(mcs_util.provider_enabled(key, root))
                        env.write_text(f"{switch}=on\n{key}=synthetic{sep}INVALID")
                        self.assertIsNone(mcs_util.private_env_value(key, root, require_explicit=True))
                        self.assertEqual(mcs_util.stored_provider_key_problem(key, root), "key_whitespace_or_control")
                        self.assertEqual(mcs_util.private_env_value(key, root), "synthetic")
                        env.write_text(f"{switch}=on\n{key}=synthetic\nOTHER=a{sep}{key}=extra")
                        self.assertEqual(mcs_util.private_env_problem(key, root, require_explicit=True),
                                         "key_duplicate")
                        self.assertEqual(mcs_util.stored_provider_key_problem(key, root), "key_duplicate")
                for raw in ('"synthetic', "synthetic'", "'synthetic", 'sy"nthetic', "'a'b'", '"a"b"',
                            '"synthetic"\r', 'a\x80b', 'a\u200bb', '"a\\u000bb"', '"a\\ud800b"'):
                    with self.subTest(key=key, raw=raw):
                        env.write_text(f"{switch}=on\n{key}={raw}")
                        self.assertIsNone(mcs_util.private_env_value(key, root, require_explicit=True))
                        self.assertIn(mcs_util.stored_provider_key_problem(key, root),
                                      ("key_quote_invalid", "key_whitespace_or_control"))
                for raw in ('"synthetic"', "'synthetic'", "synthetic"):
                    with self.subTest(key=key, raw=raw):
                        env.write_bytes(f"{switch}=on\r\n{key}={raw}\r\n".encode())
                        self.assertEqual(mcs_util.private_env_value(key, root, require_explicit=True), "synthetic")
                env.write_text(f'{switch}=off\n{key}="a\\"b"')
                self.assertIsNone(mcs_util.stored_provider_key_problem(key, root))
                self.assertEqual(mcs_util.private_env_problem(key, root, require_explicit=True), "provider_disabled")
                env.write_text(f"{switch}=on")
                self.assertEqual(mcs_util.stored_provider_key_problem(key, root), "key_missing")
                env.write_text(f"{key}=synthetic\n{switch}=on\n\u202e{switch}=off")
                self.assertIsNone(mcs_util.provider_enabled(key, root, require_explicit=True))

    def test_mode_is_resolved_again_after_the_writer_wait_and_source_check(self):
        case = self.run_cloud
        for route, stage, mode in product(ROUTES, ("insert", "post"), ("off", "shadow", "dry_run")):
            with self.subTest(route=route, stage=stage, mode=mode), case.scenario(route):
                reserve = semantic_runtime.reserve_artifact
                changed = []

                def revoke():
                    changed.append(True)
                    case.block["mode"] = mode

                def after_wait(ledger, check, write):
                    if stage == "insert":
                        revoke()
                    return reserve(ledger, check, write)

                def current():
                    if stage == "post" and not changed and case.ledger.artifacts("cloud_usage_reserve"):
                        revoke()
                    return True

                with patch.object(semantic_runtime, "reserve_artifact", after_wait):
                    try:
                        case.ask(case.unit(current=current))
                    except cloud_inference.CloudFallback:
                        pass
                self.assertTrue(changed)
                results = [json.loads(row["meta"])["http_class"] for row in case.ledger.artifacts("cloud_usage_result")]
                self.assertEqual((len(case.ledger.artifacts("cloud_usage_reserve")), len(case.posts), results),
                                 (1, 0, ["not_sent"]) if stage == "post" else (0, 0, []))

    def test_an_exported_duplicate_is_not_a_dispatch_credential(self):
        case = self.run_cloud
        for route in ROUTES:
            with self.subTest(route=route), case.scenario(route):
                key = provider_registry.PROVIDER_MODULES[case.original].KEY_ENV
                with case.env.open("a") as stream:
                    stream.write(f"export {key}=ambiguous\n")
                try:
                    case.ask(case.unit())
                except cloud_inference.CloudFallback:
                    pass
                self.assertEqual((len(case.ledger.artifacts("cloud_usage_reserve")), len(case.posts)), (0, 0))
                self.assertEqual(cloud_policy.selected_key_problem(cloud_inference.HOME, case.cfg, route=route),
                                 "key_duplicate")

    def test_a_damaged_paid_sender_is_not_the_missing_first_choice(self):
        case = self.run_cloud
        for route in ROUTES:
            with self.subTest(route=route), case.scenario(route):
                key = provider_registry.PROVIDER_MODULES[case.original].KEY_ENV
                grant = f"{key}=synthetic-{case.original}\n{mcs_util.provider_switches()[key]}=on\n"
                case.env.write_text(grant)
                case.on_post = lambda: None
                unit = case.unit()
                case.ask(unit)
                before = cloud_usage_tally.usage_report(case.ledger)
                case.env.write_text(grant + f"{key}=ambiguous\n")
                state, reason = cloud_mode.cloud_route_mode(case.ledger, case.cfg, route, 1)
                verdict = cloud_request_guard.classify_unit_stop(("pre_send", reason), progress=True, history=True)
                loss = cloud_request_guard.terminal_loss_code(case.cfg, root=cloud_inference.HOME, route=route)
                # Untargeted ownership scans retain their existing selection rules.
                self.assertEqual(cloud_request_guard.terminal_loss_code(case.cfg, root=cloud_inference.HOME),
                                 "key_missing")
                if route == "patient_context":
                    with self.assertRaises(cloud_client.CloudError) as denied:
                        with case.ledger.db as db:
                            db.execute("BEGIN IMMEDIATE")
                            cloud_inference.supersede_context_local(case.ledger, case.cfg, "synthetic prompt",
                                project_id=1, message_id=1, unit_key=unit.unit_key, owner=unit.owner)
                    self.assertEqual(denied.exception.detail, "cloud_unit_unresolved")
                self.assertEqual((state, reason, verdict[2], loss, len(case.ledger.artifacts("cloud_usage_disposition"))),
                                 ("off", "key_duplicate", False, None, 0))
                case.env.write_text(grant)
                self.assertTrue(case.ask(case.unit())["reused_response"])
                self.assertEqual(case.posts, [case.original])
                self.assertEqual(cloud_usage_tally.usage_report(case.ledger), before)

    def test_a_local_final_needs_no_unapproved_cloud_extraction(self):
        case = self.run_cloud
        with case.callers("reextract"):
            db = case.ledger.db
            row = case.seed_local_extraction()
            self.assertFalse(readiness._cloud_extraction_ready(db, 1, case.cfg))
            case.switch(original=None, other="off")
            self.assertTrue(readiness._cloud_extraction_ready(db, 1, case.cfg))
            self.assertTrue(readiness._raw_extraction_current(db, row, case.cfg)[0])
            self.assertFalse(case.posts or case.ledger.artifacts("cloud_usage_reserve"))

    def test_registration_alone_never_reserves_or_posts(self):
        case = self.run_cloud
        for route, implicit, pinned in product(ROUTES, (False, True), (False, True)):
            with self.subTest(route=route, implicit=implicit, pinned=pinned), case.scenario(
                    route, implicit=implicit, pinned=pinned):
                case.block["provider"] = case.original
                case.switch(original=None, other="on")
                with self.assertRaises(cloud_inference.CloudFallback):
                    case.ask(case.unit())
                self.assertEqual((len(case.ledger.artifacts("cloud_usage_reserve")), len(case.posts)), (0, 0))
                self.assertEqual(cloud_mode.cloud_route_mode(case.ledger, case.cfg, route, 1)[0], "off")

    def test_shadow_and_dry_run_never_reserve_or_post(self):
        case = self.run_cloud
        for route, mode in product(ROUTES, ("shadow", "dry_run", "off")):
            with self.subTest(route=route, mode=mode), case.scenario(route):
                case.block["mode"] = mode
                with self.assertRaises(cloud_inference.CloudFallback):
                    case.ask(case.unit())
                self.assertEqual((len(case.ledger.artifacts("cloud_usage_reserve")), len(case.posts)), (0, 0))
                if mode == "shadow":
                    state, reason = cloud_mode.cloud_route_mode(case.ledger, case.cfg, route, 1)
                    self.assertEqual(state, "off")
                    self.assertFalse(cloud_request_guard.classify_unit_stop(
                        ("pre_send", reason), progress=True, history=True)[2])

    def test_auto_skips_an_implicit_first_choice_for_patient_work_only(self):
        case = self.run_cloud
        for route, sender in product(ROUTES, provider_registry.CLOUD_PROVIDERS):
            with self.subTest(route=route, sender=sender), case.scenario(route, sender, implicit=True):
                case.switch(other=None)
                self.assertEqual(cloud_policy.resolve_settings(case.cfg, route="semantic_backlog")[0]["provider"],
                                 case.other)
                self.assertEqual(cloud_mode.cloud_route_mode(case.ledger, case.cfg, route, 1), ("on", None))
                self.assertEqual(cloud_inference.resolve_cloud_settings(case.cfg, route=route)["provider"], sender)
                self.assertFalse(cloud_profile_contract.failover_available(case.cfg, sender, route=route,
                    purpose="patient_context" if route == "patient_context" else "backlog",
                    root=cloud_inference.HOME, ledger=case.ledger))
                case.on_post = lambda: case.switch(original=None, other=None)
                answer = case.ask(case.unit())
                before = cloud_usage_tally.usage_report(case.ledger)
                restored = case.ask(case.unit())
                self.assertTrue(restored.pop("reused_response"))
                self.assertEqual(restored, answer)
                self.assertEqual(case.posts, [sender])
                self.assertEqual(cloud_usage_tally.usage_report(case.ledger), before)

    def test_an_unregistered_first_choice_does_not_prove_the_paid_key_is_lost(self):
        case = self.run_cloud
        with case.scenario(implicit=True):
            key = provider_registry.PROVIDER_MODULES[case.original].KEY_ENV
            case.env.write_text(f"{key}=synthetic\n")
            self.assertEqual(cloud_mode.cloud_route_mode(case.ledger, case.cfg, case.route, 1),
                             ("off", "provider_disabled"))

    def test_sending_stays_closed_when_scope_review_budget_or_pause_denies_it(self):
        case = self.run_cloud
        with case.scenario():
            for reason in ("scope", "route", "review", "budget", "pause"):
                with self.subTest(reason=reason):
                    block = {"scope": {"exclude_project_ids": [1]}, "route": {"routes": ["reextract"]},
                             "budget": {"daily_cost_limit_usd": 0}}.get(reason, {})
                    review = {"state": "pending", "auto_enable": False} if reason == "review" else case.review
                    if reason == "pause":
                        cloud_policy.stop(case.ledger)
                    with patch.dict(case.block, block), patch.object(case, "review", review):
                        with self.assertRaises(cloud_inference.CloudFallback):
                            case.ask(case.unit())
                    self.assertFalse(case.posts or case.ledger.artifacts("cloud_usage_reserve"))

    def test_a_switch_removed_during_the_database_wait_prevents_the_insert(self):
        case = self.run_cloud
        with case.scenario():
            reserve = semantic_runtime.reserve_artifact

            def after_wait(ledger, check, write):
                case.switch(original=None, other="off")
                return reserve(ledger, check, write)

            with patch.object(semantic_runtime, "reserve_artifact", after_wait):
                with self.assertRaises(cloud_inference.CloudFallback):
                    case.ask(case.unit())
            self.assertFalse(case.posts or case.ledger.artifacts("cloud_usage_reserve"))

    def test_a_lost_grant_in_dispatch_blocks_before_reserving_and_before_posting(self):
        case = self.run_cloud
        for route, stage in product(ROUTES, ("reserve", "post")):
            with self.subTest(route=route, stage=stage), case.scenario(route):
                unit = case.unit()
                reserve = unit.reserve

                def revoke(body, timeout):
                    if stage == "reserve":
                        case.switch(original=None, other="off")
                    result = reserve(body, timeout)
                    case.switch(original=None, other="off")
                    return result

                unit.reserve = revoke
                with self.assertRaises(cloud_inference.CloudFallback):
                    case.ask(unit)
                self.assertFalse(case.posts)
                self.assertEqual(len(case.ledger.artifacts("cloud_usage_reserve")), int(stage == "post"))
                if stage == "post":
                    result, = case.ledger.artifacts("cloud_usage_result")
                    self.assertEqual(json.loads(result["meta"])["http_class"], "not_sent")
                    self.assertEqual(cloud_usage_tally.usage_report(case.ledger)["unresolved_requests"], 0)

    def test_split_and_repair_need_their_own_live_grant(self):
        case = self.run_cloud
        with case.scenario("reextract"):
            case.on_post = lambda: None
            unit = case.unit()
            case.ask(unit)
            repair = unit.spawn_quality_repair()
            case.switch(original=None, other="off")
            for request in (unit, repair):
                with self.assertRaises(cloud_inference.CloudFallback):
                    case.ask(request, "next synthetic part")
            self.assertEqual(case.posts, [case.original])
            self.assertEqual(len(case.ledger.artifacts("cloud_usage_reserve")), 1)

    def test_invalid_settings_never_enter_a_request_slot(self):
        case = self.run_cloud
        with case.scenario(), patch.object(cloud_inference.cloud_backlog, "request_slot") as slot:
            case.block["provider"] = case.original
            key = provider_registry.PROVIDER_MODULES[case.original].KEY_ENV
            switch = mcs_util.provider_switches()[key]
            for setting in (None, "off", "invalid", f"on\n{switch}=on", f"on\n{key}=duplicate"):
                with self.subTest(setting=setting):
                    case.switch(original=setting)
                    with self.assertRaises(cloud_inference.CloudFallback):
                        case.ask(case.unit())
            case.switch()
            case.env.chmod(0o644)
            with self.assertRaises(cloud_inference.CloudFallback):
                case.ask(case.unit())
            slot.assert_not_called()
            self.assertFalse(case.posts or case.ledger.artifacts("cloud_usage_reserve"))


if __name__ == "__main__":
    unittest.main()
