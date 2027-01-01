"""Exercise new TypeSafe sends with synthetic sources, a temporary ledger and no network."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "mcs"), str(root / "tests/llm")]
    import _mcs_path  # noqa: F401

import bounded_http
import extract_llm
from inference_version import CURRENT_VERSION, VERSION_KEY
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import semantic_drain
import semantic_jev
import semantic_policy
import semantic_runtime
import semantic_store
import test_cloud_switch_settlement as settlement


class ContextJevSwitch(unittest.TestCase):
    def setUp(self):
        self.fixture = f = settlement.CloudSwitchSettlement()
        self.enterContext(f.callers("patient_context"))
        self.ledger, self.cfg = f.ledger, f.cfg
        self.cfg["semantic"] = {"mode": "assist", "judge": "jev", "project_ids": [1],
                                "daily_request_budget": 3000}
        self.cloud = f.env.read_text()
        self.now = time.time()
        self.enterContext(patch.object(time, "time", lambda: self.now))
        self.enterContext(patch.object(state, "acquire_run_lock", lambda *a, **kw: os.open(os.devnull, os.O_RDONLY)))
        self.enterContext(patch.object(readiness, "_extraction_qc_ready", return_value=True))
        self.posts = 0
        self.after_post = lambda: None
        self.enterContext(patch.object(bounded_http, "bounded_http_request", self.post))

    def switch(self, setting="", *, key=True):
        self.fixture.env.write_text(self.cloud + ("TYPESAFE_API_KEY=synthetic\n" if key else "") + setting)

    def post(self, url, method, body, timeout, **kwargs):
        self.assertEqual((url, method), (semantic_jev.JEV_ENDPOINT, "POST"))
        self.posts += 1
        self.after_post()
        answers = {}
        for name, question in body["questions"].items():
            options = question["criteria"]
            choice = next(o for o in ("supports", "omission_ok", "complete", "routine") if o in options)
            answers[name] = dict(type="choice", choice=choice, confidence=1.0,
                                 probabilities={o: float(o == choice) for o in options})
        return 200, {}, json.dumps(dict(model=body["model"], answers=answers,
                                        usage=dict(input_tokens=1, output_tokens=1))).encode()

    def seed(self):
        self.fixture.seed_summary()
        self.fixture.on_post = lambda: None

    def run_context(self, ticks=8):
        for _ in range(ticks):
            result = refresh.run_due(self.ledger, self.cfg, deadline=time.monotonic() + 600, admit=lambda: True,
                                     local_admit=lambda: False, role="any", record_status_enabled=False)
            self.now += 61
            if result.get("reason") == refresh.NOTHING_DUE_REASON:
                break

    def assert_checked(self):
        usage = [json.loads(row["meta"]) for row in self.ledger.artifacts("semantic_usage")]
        sent = [row for row in usage if "not_sent" not in row.get("quality_result", {})]
        self.assertEqual(self.posts, 3)
        self.assertCountEqual([row["operation"] for row in sent],
                              ["patient_summary_quality", "patient_source_quality", "patient_source_quality"])
        self.assertTrue(all(semantic_runtime.patient_summary_usage_resolved(self.ledger.db, 1, row)
                            for row in sent))
        self.assertTrue(self.ledger.artifacts(state.QUALITY_PASS))
        self.assertEqual(len(self.fixture.posts), 2)

    def test_invalid_or_unavailable_credentials_never_enable_quality(self):
        for setting, key in (("", True), ("MCS_JEV_ENABLED=off\n", True), ("MCS_JEV_ENABLED=on\n", False),
                             ("MCS_JEV_ENABLED=on\n" * 2, True), ("MCS_JEV_ENABLED=bad\n", True),
                             ("MCS_JEV_ENABLED=on\nTYPESAFE_API_KEY=duplicate\n", True)):
            self.switch(setting, key=key)
            self.seed_qc()
            self.run_qc()
            policy, errors, credential = semantic_policy.patient_quality_config(self.cfg)
            self.assertFalse(errors)
            self.assertFalse(semantic_policy.judge_available(policy, credential))
        self.assertEqual((self.posts, len(self.ledger.artifacts("semantic_usage"))), (0, 0))
        self.switch("MCS_JEV_ENABLED=on\n")
        self.fixture.env.chmod(0o640)
        self.assertIsNone(semantic_jev.quality_api_key())
        self.fixture.env.chmod(0o600)
        self.assertTrue(semantic_jev.quality_api_key())
        self.assertFalse(semantic_policy.local_judge(semantic_policy.patient_quality_config({})[0]))
        self.switch()
        policy, _, key = semantic_policy.patient_quality_config({})
        self.assertFalse(semantic_policy.local_judge(policy))
        self.assertFalse(semantic_policy.judge_available(policy, key))
        for cfg, present in (({}, False), ({"semantic": {"judge": "local"}}, True)):
            self.switch("MCS_JEV_ENABLED=on\n", key=present)
            policy, _, key = semantic_policy.patient_quality_config(cfg)
            self.assertTrue(semantic_policy.local_judge_available(policy))
            self.assertIsNone(key)

    def test_omitted_switch_does_not_dispatch_then_on_rechecks_both_once(self):
        self.seed()
        self.switch()
        self.assertTrue(semantic_jev.api_key())  # unrelated semantic work keeps its old default
        self.run_context()
        self.assertEqual((self.posts, len(self.ledger.artifacts("semantic_usage"))), (0, 0))
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context()
        self.assert_checked()
        self.switch("MCS_JEV_ENABLED=off\n")
        self.run_context()
        self.assert_checked()

    def test_loss_of_opt_in_after_post_preserves_the_answer(self):
        self.seed()
        self.switch("MCS_JEV_ENABLED=on\n")
        self.after_post = self.switch
        self.run_context()
        self.assertEqual(self.posts, 1)
        usage, = self.ledger.artifacts("semantic_usage")
        self.assertTrue(semantic_runtime.patient_summary_usage_resolved(self.ledger.db, 1, json.loads(usage["meta"])))
        self.after_post = lambda: None
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context()
        self.assert_checked()

    def test_final_transport_check_blocks_a_late_stop(self):
        self.seed()
        self.switch("MCS_JEV_ENABLED=on\n")
        observe = semantic_jev.JevClient._observe_post

        def stop(client, *args, **kwargs):
            self.ledger.artifact_add("cloud_control", "paused")
            return observe(client, *args, **kwargs)

        with patch.object(semantic_jev.JevClient, "_observe_post", stop):
            self.run_context(3)
        self.assertEqual(self.posts, 0)
        usage, = self.ledger.artifacts("semantic_usage")
        self.assertIn("not_sent", json.loads(usage["meta"])["quality_result"])

    def seed_qc(self):
        self.cfg["semantic"].update(extract_qc="annotate", summary_mode="off", loop_mode="off")
        digest, = self.ledger.db.execute("SELECT content_hash FROM messages").fetchone()
        self.ledger.artifact_add("extract_llm", '{"urgency":"routine"}', project_id=1, message_id=1,
            meta={VERSION_KEY: CURRENT_VERSION, "hash": digest, "extract_version": extract_llm.EXTRACT_VERSION})

    def run_qc(self, cfg_path=None):
        semantic_drain.run_due(self.ledger, self.cfg, {"errors": []}, time.monotonic() + 300,
                               max_jobs=1, cfg_path=cfg_path)

    def test_extract_qc_rechecks_consent_inside_reservation_writer(self):
        self.seed_qc()
        self.switch("MCS_JEV_ENABLED=on\n")
        reserve = semantic_runtime.reserve_artifact
        path = self.ledger.db.execute("PRAGMA database_list").fetchone()[2]
        locked, waiting, revoked = threading.Event(), threading.Event(), threading.Event()

        def writer():
            other = sqlite3.connect(path)
            try:
                other.execute("BEGIN IMMEDIATE")
                locked.set()
                if waiting.wait(5):
                    self.switch()
                    revoked.set()
            finally:
                other.close()

        def contend(ledger, check, write):
            thread = threading.Thread(target=writer)
            thread.start()
            try:
                self.assertTrue(locked.wait(5))
                ledger.db.set_trace_callback(lambda sql: waiting.set() if sql == "BEGIN IMMEDIATE" else None)
                return reserve(ledger, check, write)
            finally:
                ledger.db.set_trace_callback(None)
                thread.join()

        with patch.object(semantic_runtime, "reserve_artifact", contend):
            self.run_qc()
        self.assertTrue(revoked.is_set())
        self.assertEqual((self.posts, semantic_store.jev_usage_today(self.ledger)), (0, 0))
        self.assertFalse(self.ledger.artifacts("semantic_usage"))

    def stop_at_transport(self, path):
        observe = semantic_jev.JevClient._observe_post

        def stop(client, *args, **kwargs):
            self.cfg["semantic"]["mode"] = "off"
            path.write_text(json.dumps(self.cfg))
            return observe(client, *args, **kwargs)
        return patch.object(semantic_jev.JevClient, "_observe_post", stop)

    def test_extract_qc_mode_off_at_transport_preserves_committed_reservation(self):
        self.seed_qc()
        self.switch("MCS_JEV_ENABLED=on\n")
        path = self.fixture.env.with_name("config.json")
        path.write_text(json.dumps(self.cfg))
        with self.stop_at_transport(path):
            self.run_qc(str(path))
        self.assertEqual((self.posts, semantic_store.jev_usage_today(self.ledger)), (0, 1))
        self.assertFalse(self.ledger.artifacts("extract_qc"))

    def test_patient_mode_off_at_transport_seals_only_unsent_request(self):
        self.seed()
        self.switch("MCS_JEV_ENABLED=on\n")
        with self.stop_at_transport(self.fixture.env.with_name("config.json")):
            self.run_context(3)
        self.assertEqual((self.posts, semantic_store.jev_usage_today(self.ledger)), (0, 1))
        usage, = self.ledger.artifacts("semantic_usage")
        self.assertIn("not_sent", json.loads(usage["meta"])["quality_result"])

    def test_extract_qc_requires_own_opt_in(self):
        self.seed_qc()
        self.switch()
        self.run_qc()
        self.assertEqual((self.posts, len(self.ledger.artifacts("semantic_usage"))), (0, 0))
        self.assertTrue(self.ledger.artifacts("extract_qc_skipped"))
        self.switch("MCS_JEV_ENABLED=on\n")
        path = self.fixture.env.with_name("config.json")
        path.write_text(json.dumps(self.cfg))
        self.run_qc(str(path))
        self.assertEqual((self.posts, len(self.ledger.artifacts("semantic_usage"))), (1, 1))
        self.assertTrue(self.ledger.artifacts("extract_qc"))

    def remove_opt_in_on_reservation(self, name):
        original = getattr(semantic_runtime, name)

        def reserver(*args, **kwargs):
            reserve = original(*args, **kwargs)

            def stop(*args, **kwargs):
                row = reserve(*args, **kwargs)
                self.switch()
                return row
            return stop

        return patch.object(semantic_runtime, name, reserver)

    def test_extract_qc_rechecks_after_reservation(self):
        self.seed_qc()
        self.switch("MCS_JEV_ENABLED=on\n")
        with self.remove_opt_in_on_reservation("usage_reserver"):
            self.run_qc()
        self.assertEqual(self.posts, 0)
        self.assertEqual(len(self.ledger.artifacts("semantic_usage")), 1)
        self.assertFalse(self.ledger.artifacts("extract_qc"))

    def test_after_reservation_losing_opt_in_prevents_post(self):
        self.seed()
        self.switch("MCS_JEV_ENABLED=on\n")
        with self.remove_opt_in_on_reservation("patient_summary_usage_reserver"):
            self.run_context()
        self.assertEqual(self.posts, 0)
        usage, = self.ledger.artifacts("semantic_usage")
        self.assertIn("not_sent", json.loads(usage["meta"])["quality_result"])
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context()
        self.assert_checked()


if __name__ == "__main__":
    unittest.main()
