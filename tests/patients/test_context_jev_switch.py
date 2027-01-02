"""Exercise new TypeSafe sends with synthetic sources, a temporary ledger and no network."""
from contextlib import ExitStack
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
import cloud_circuit
import extract_llm
from inference_version import CURRENT_VERSION, VERSION_KEY
from mcs_contract import Message, UnreadPatient
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import semantic_drain
import semantic_jev
import semantic_policy
import semantic_runtime
import semantic_store
import semantic_transport
import test_cloud_switch_settlement as settlement


class ContextJevSwitch(unittest.TestCase):
    def setUp(self):
        self.open_case(self.enterContext)

    def open_case(self, enter):
        self.fixture = f = settlement.CloudSwitchSettlement()
        enter(f.callers("patient_context"))
        self.ledger, self.cfg = f.ledger, f.cfg
        self.cfg["semantic"] = {"mode": "assist", "judge": "jev", "project_ids": [1],
                                "daily_request_budget": 3000}
        self.cloud = f.env.read_text()
        self.now = time.time()
        enter(patch.object(time, "time", lambda: self.now))
        enter(patch.object(state, "acquire_run_lock", lambda *a, **kw: os.open(os.devnull, os.O_RDONLY)))
        enter(patch.object(readiness, "_extraction_qc_ready", return_value=True))
        self.posts = 0
        self.after_post = lambda: None
        enter(patch.object(bounded_http, "bounded_http_request", self.post))

    def switch(self, setting="", *, key=True):
        self.fixture.env.write_text(self.cloud + ("TYPESAFE_API_KEY=synthetic\n" if key else "") + setting)

    def post(self, url, method, body, timeout, **kwargs):
        self.assertEqual((url, method), (semantic_jev.JEV_ENDPOINT, "POST"))
        self.posts += 1
        self.after_post()
        answers = self.answers(body["questions"])
        return 200, {}, json.dumps(dict(model=body["model"], answers=answers,
                                        usage=dict(input_tokens=1, output_tokens=1))).encode()

    @staticmethod
    def answers(questions):
        answers = {}
        for name, question in questions.items():
            options = question["criteria"]
            choice = next(o for o in ("supports", "omission_ok", "complete", "routine") if o in options)
            answers[name] = dict(type="choice", choice=choice, confidence=1.0,
                                 probabilities={o: float(o == choice) for o in options})
        return answers

    def seed(self):
        self.fixture.seed_summary()
        self.fixture.on_post = lambda: None

    def run_context(self, ticks=8, *, admit_local=False, seconds=61):
        for _ in range(ticks):
            result = refresh.run_due(self.ledger, self.cfg, deadline=time.monotonic() + 600, admit=lambda: True,
                                     local_admit=lambda: admit_local, role="any", record_status_enabled=False)
            self.now += seconds
            if result.get("reason") == refresh.NOTHING_DUE_REASON:
                break
        return result

    def automatic(self):
        self.cfg["semantic"].pop("judge")
        self.seed()
        self.local_calls = 0

        def evaluate(prompt, timeout=None, max_tokens=None):
            self.local_calls += 1
            questions = json.loads(prompt.rsplit("\nquestions:\n", 1)[1])
            return json.dumps({"answers": self.answers(questions)})

        self.enterContext(patch.object(semantic_transport, "llm_chat", evaluate))

    def assert_local_checks(self):
        usage = self.ledger.artifacts("semantic_usage")
        self.assertEqual((self.posts, self.local_calls, len(usage)), (0, 3, 3))
        self.assertEqual(semantic_store.jev_usage_today(self.ledger), 0)
        self.assertTrue(all(row["model"].startswith("local-jev/") for row in usage))
        self.assertTrue(all(json.loads(row["meta"])["judge_provider"] == "local" for row in usage))
        self.assertEqual(len(self.ledger.artifacts(state.QUALITY_PASS)), 1)
        self.assertEqual(len(self.ledger.artifacts("patient_context_source_quality_pass_v1")), 1)
        self.assertTrue(refresh.context_view_input(self.ledger.db, 1, cfg=self.cfg))
        self.assertEqual(len(self.fixture.posts), 2)

    def test_missing_quality_grant_uses_local_and_recovery_reuses_both_passes(self):
        self.automatic()
        self.switch()
        self.run_context(admit_local=True)
        self.assert_local_checks()
        self.switch("MCS_JEV_ENABLED=on\n")
        self.assertEqual(self.run_context(admit_local=True)["done"], 0)
        self.assert_local_checks()

    def test_open_payment_circuit_uses_local_without_resetting_the_circuit(self):
        self.automatic()
        self.switch("MCS_JEV_ENABLED=on\n")
        for _ in range(6):
            cloud_circuit.record_circuit_result(self.ledger, semantic_jev.JevError("payment_required", status=402))
        self.assertTrue(cloud_circuit.circuit_open(self.ledger))
        self.run_context(admit_local=True, seconds=1)
        self.assert_local_checks()
        self.assertTrue(cloud_circuit.circuit_open(self.ledger))

    def test_zero_external_budget_uses_local_only(self):
        self.cfg["semantic"]["daily_request_budget"] = 0
        self.automatic()
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context(admit_local=True)
        self.assert_local_checks()

    def test_off_and_out_of_scope_never_dispatch_a_fallback(self):
        for setting in ({"mode": "off"}, {"project_ids": [2]}):
            with self.subTest(setting=setting), ExitStack() as stack:
                self.open_case(stack.enter_context)
                self.cfg["semantic"].update(setting)
                self.automatic()
                self.switch()
                self.run_context(admit_local=True)
                self.assertEqual((self.posts, self.local_calls), (0, 0))
                self.assertFalse(self.ledger.artifacts("semantic_usage"))

    def test_local_source_timeout_retries_after_the_wait_without_a_jev_key(self):
        self.automatic()
        self.switch()
        self.run_context(3, admit_local=True)
        first = self.now
        with patch.object(semantic_transport, "llm_chat", side_effect=TimeoutError) as request:
            self.assertEqual(self.run_context(1, admit_local=True)["reason"], "source_quality_deferred")
            self.now = first + 299
            self.assertEqual(self.run_context(1, admit_local=True)["done"], 0)
            request.assert_called_once()
        self.now = first + 299 + 120  # the early visit doubled the lane wait
        self.assertEqual(self.run_context(1, admit_local=True).get("lane"), "C")
        self.run_context(admit_local=True)
        self.assertEqual((self.posts, self.local_calls), (0, 3))
        self.assertEqual(semantic_store.jev_usage_today(self.ledger), 0)
        self.assertEqual(len(self.ledger.artifacts("patient_context_source_quality_pass_v1")), 1)
        self.assertTrue(refresh.context_view_input(self.ledger.db, 1, cfg=self.cfg))
        self.assertEqual(self.run_context(admit_local=True)["done"], 0)
        self.assertEqual(len(self.ledger.artifacts("semantic_usage")), 4)

    def test_healthy_then_disabled_keeps_settled_jev_results(self):
        self.automatic()
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context(admit_local=True)
        self.assert_checked()
        self.switch()
        self.run_context(admit_local=True)
        self.assert_checked()
        self.assertEqual(self.local_calls, 0)
        self.assertTrue(refresh.context_view_input(self.ledger.db, 1, cfg=self.cfg))

    def test_recovery_during_source_pages_finishes_locally_then_prefers_jev(self):
        self.automatic()
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context(3, admit_local=True)
        self.assertTrue(self.ledger.artifacts(state.QUALITY_PASS))
        self.switch()
        self.assertEqual(self.run_context(1, admit_local=True)["lane"], "C")
        self.assertEqual((self.posts, self.local_calls), (1, 1))
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context(admit_local=True)
        self.assertEqual((self.posts, self.local_calls), (1, 2))
        self.assertEqual(len(self.ledger.artifacts("semantic_usage")), 3)
        self.assertTrue(refresh.context_view_input(self.ledger.db, 1, cfg=self.cfg))

    def test_recovery_after_first_local_summary_routes_new_source_to_jev(self):
        self.automatic()
        self.switch()
        self.run_context(2, admit_local=True)
        self.assertEqual((self.posts, self.local_calls), (0, 1))
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context(admit_local=True)
        self.assertEqual((self.posts, self.local_calls), (2, 1))
        self.assertEqual(len(self.ledger.artifacts("semantic_usage")), 3)
        self.assertTrue(refresh.context_view_input(self.ledger.db, 1, cfg=self.cfg))

    def test_jev_answers_can_finish_without_sending_again_after_switch_off(self):
        self.check_finished_answers(keep_key=True)

    def test_implicit_judge_finishes_saved_jev_answers_after_key_removal(self):
        self.cfg["semantic"].pop("mode")
        self.check_finished_answers(keep_key=False)

    def check_finished_answers(self, *, keep_key):
        self.automatic()
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context(2, admit_local=True)
        self.assertEqual((self.posts, self.local_calls), (1, 0))
        self.assertFalse(self.ledger.artifacts(state.QUALITY_PASS))
        self.switch(key=keep_key)
        self.run_context(admit_local=True)
        self.assertTrue(self.ledger.artifacts(state.QUALITY_PASS))
        self.assertFalse(self.ledger.artifacts(state.QUALITY_SKIP))
        self.assertTrue(refresh.context_view_input(self.ledger.db, 1, cfg=self.cfg))
        self.assertEqual((self.posts, self.local_calls), (1, 2))
        self.assertEqual(semantic_store.jev_usage_today(self.ledger), 1)

    def test_local_admission_is_required_and_unspent_work_can_resume(self):
        self.automatic()
        self.switch()
        self.run_context(4)
        self.assertEqual((self.posts, self.local_calls), (0, 0))
        self.assertFalse(self.ledger.artifacts("semantic_usage"))
        self.assertFalse(self.ledger.artifacts(state.QUALITY_SKIP))
        self.now += 3600
        self.run_context(admit_local=True)
        self.assert_local_checks()

    def test_automatic_external_partial_keeps_its_original_questions(self):
        self.check_partial_answers(keep_key=True)

    def test_implicit_judge_never_reassigns_a_partial_request_on_key_removal(self):
        self.cfg["semantic"].pop("mode")
        self.check_partial_answers(keep_key=False)

    def check_partial_answers(self, *, keep_key):
        self.automatic()
        self.switch("MCS_JEV_ENABLED=on\n")
        self.run_context(4, admit_local=True)
        self.assertEqual((self.posts, self.local_calls), (2, 0))
        self.switch(key=keep_key)
        self.run_context(3, admit_local=True)
        self.assertEqual((self.posts, self.local_calls), (2, 0))
        self.assertFalse(self.ledger.artifacts("patient_context_source_quality_skipped_v1"))
        self.switch("MCS_JEV_ENABLED=on\n")
        self.now += 3600
        self.run_context(admit_local=True)
        self.assert_checked()

    def test_unanswered_jev_reservation_is_not_resent_to_a_local_judge(self):
        self.automatic()
        self.switch("MCS_JEV_ENABLED=on\n")

        def timeout():
            raise TimeoutError

        self.after_post = timeout
        self.run_context(2, admit_local=True)
        self.assertEqual(self.posts, 1)
        self.switch()
        self.run_context(4, admit_local=True)
        attempts = [json.loads(r["meta"]) for r in self.ledger.artifacts("semantic_usage")
                    if json.loads(r["meta"])["operation"] == "patient_summary_quality"]
        self.assertEqual(len(attempts), 1)
        self.assertNotIn("quality_result", attempts[0])
        self.assertEqual(self.posts, 1)
        self.assertFalse(self.ledger.artifacts(state.QUALITY_SKIP))
        self.assertFalse(self.ledger.artifacts(state.QUALITY_PASS))
        self.assertIsNone(refresh.context_view_input(self.ledger.db, 1, cfg=self.cfg))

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

    def seed_qc(self, pid=1, mid=None):
        self.cfg["semantic"].update(extract_qc="annotate", summary_mode="off", loop_mode="off")
        mid = pid if mid is None else mid
        digest, = self.ledger.db.execute("SELECT content_hash FROM messages WHERE message_id=?", (mid,)).fetchone()
        self.ledger.artifact_add("extract_llm", '{"urgency":"routine"}', project_id=pid, message_id=mid,
            meta={VERSION_KEY: CURRENT_VERSION, "hash": digest, "extract_version": extract_llm.EXTRACT_VERSION})

    def run_qc(self, cfg_path=None, *, max_jobs=1):
        semantic_drain.run_due(self.ledger, self.cfg, {"errors": []}, time.monotonic() + 300,
                               max_jobs=max_jobs, cfg_path=cfg_path)

    def change_while_waiting_for_reservation(self, change, run=None, *, patient=False):
        if run is None:
            self.seed_qc()
            self.switch("MCS_JEV_ENABLED=on\n")
            run = self.run_qc
        reserve = semantic_runtime.reserve_artifact
        path = self.ledger.db.execute("PRAGMA database_list").fetchone()[2]
        locked, waiting, changed = threading.Event(), threading.Event(), threading.Event()

        def writer():
            other = sqlite3.connect(path)
            try:
                other.execute("BEGIN IMMEDIATE")
                locked.set()
                if waiting.wait(5):
                    change(other)
                    other.commit()
                    changed.set()
            finally:
                other.close()

        def contend(ledger, check, write):
            if patient and not ledger.db.execute(
                    "SELECT 1 FROM fetch_jobs WHERE kind=? AND project_id=1", (state.QUALITY_CLAIM,)).fetchone():
                return reserve(ledger, check, write)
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
            run()
        self.assertTrue(changed.is_set())

    def check_boundary(self, *, patient, writer, source=False):
        changes = {
            "permission": ("UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=1", ()),
            "forbidden": ("UPDATE patients SET fetch_state='forbidden' WHERE project_id=1", ()),
            "source": ("UPDATE messages SET body_text='edited',content_hash=? WHERE message_id=1", ("f" * 64,)),
            "body": ("UPDATE messages SET body_text='edited' WHERE message_id=1", ()),
            "owner": ("UPDATE fetch_jobs SET payload='{}' WHERE kind=? AND project_id=1",
                      (state.QUALITY_CLAIM if patient else semantic_policy.QC_JOB_KIND,)),
            "circuit": ("INSERT INTO artifacts(kind,content,created_at) VALUES('semantic_circuit',?,?)",
                        (json.dumps(dict(failure_class="timeout", consecutive_failures=6,
                                         open_until=self.now + 300)), self.now)),
        }
        if not patient:
            changes["artifact"] = ("UPDATE artifacts SET content='{}' WHERE kind='extract_llm'", ())
        for name, (sql, args) in changes.items():
            with self.subTest(change=name), ExitStack() as stack:
                self.open_case(stack.enter_context)
                self.switch("MCS_JEV_ENABLED=on\n")
                if patient:
                    self.seed()
                else:
                    self.seed_qc()
                if source:
                    self.run_context(3)
                    self.assertEqual(self.posts, 1)
                before = self.posts
                changed = []

                def change(db):
                    changed.append(db.execute(sql, args).rowcount)

                def run():
                    if not patient:
                        return self.run_qc()
                    for _ in range(3):
                        self.run_context(1)
                        if changed:
                            break

                if writer:
                    self.change_while_waiting_for_reservation(change, run, patient=patient)
                else:
                    observe = semantic_jev.JevClient._observe_post

                    def stop(client, *params, **kwargs):
                        with self.ledger.db as db:
                            change(db)
                        return observe(client, *params, **kwargs)

                    with patch.object(semantic_jev.JevClient, "_observe_post", stop):
                        run()
                self.assertEqual(changed, [1])
                self.assertEqual((self.posts - before, semantic_store.jev_usage_today(self.ledger) - before),
                                 (0, int(not writer)))
                self.assertFalse(self.ledger.artifacts("extract_qc"))
                if patient and not writer:
                    meta = json.loads(self.ledger.artifacts("semantic_usage")[-1]["meta"])
                    self.assertEqual(meta["operation"], "patient_source_quality" if source else "patient_summary_quality")
                    self.assertIn("not_sent", meta["quality_result"])

    def test_qc_writer_boundary(self):
        self.check_boundary(patient=False, writer=True)

    def test_qc_transport_boundary(self):
        self.check_boundary(patient=False, writer=False)

    def test_patient_writer_boundary(self):
        self.check_boundary(patient=True, writer=True)

    def test_patient_transport_boundary(self):
        self.check_boundary(patient=True, writer=False)

    def test_patient_source_transport_boundary(self):
        self.check_boundary(patient=True, writer=False, source=True)

    def test_patient_source_writer_boundary(self):
        self.check_boundary(patient=True, writer=True, source=True)

    def test_qc_same_patient_rechecks_each_message_independently(self):
        self.switch("MCS_JEV_ENABLED=on\n")
        posted, = self.ledger.db.execute("SELECT posted_at FROM messages WHERE message_id=1").fetchone()
        self.ledger.save_messages([Message(2, 1, None, 1, "synthetic", "user", "", "", posted,
                                           "<p>synthetic second</p>", "full", False, 0)])
        self.seed_qc()
        self.seed_qc(mid=2)
        observe = semantic_jev.JevClient._observe_post
        order, sent = [], []
        self.after_post = lambda: sent.append(order[-1])

        def edit_first(client, *args, **kwargs):
            mid = self.ledger.artifacts("semantic_usage")[-1]["message_id"]
            if not order:
                with self.ledger.db as db:
                    db.execute("UPDATE messages SET body_text='edited' WHERE message_id=?", (mid,))
            order.append(mid)
            return observe(client, *args, **kwargs)

        with patch.object(semantic_jev.JevClient, "_observe_post", edit_first):
            self.run_qc(max_jobs=2)
        self.assertCountEqual(order, [1, 2])
        self.assertEqual(sent, [order[1]])
        self.assertEqual([row["message_id"] for row in self.ledger.artifacts("extract_qc")], sent)

    def test_extract_qc_rechecks_consent_inside_reservation_writer(self):
        self.change_while_waiting_for_reservation(lambda db: self.switch())
        self.assertEqual((self.posts, semantic_store.jev_usage_today(self.ledger)), (0, 0))
        self.assertFalse(self.ledger.artifacts("semantic_usage"))

    def test_pause_while_waiting_for_qc_writer_uses_no_quota(self):
        self.change_while_waiting_for_reservation(lambda db: db.execute(
            "INSERT INTO artifacts(kind,project_id,content,created_at) VALUES('semantic_control',1,'paused',?)",
            (self.now,)))
        self.assertEqual((self.posts, semantic_store.jev_usage_today(self.ledger)), (0, 0))
        self.assertFalse(self.ledger.artifacts("semantic_usage"))
        self.assertFalse(self.ledger.artifacts("extract_qc"))

    def test_pause_at_qc_transport_only_blocks_that_patient_in_same_drain(self):
        self.switch("MCS_JEV_ENABLED=on\n")
        self.cfg["semantic"]["project_ids"].append(2)
        posted, = self.ledger.db.execute("SELECT posted_at FROM messages WHERE message_id=1").fetchone()
        self.ledger.save_patient(UnreadPatient(2, "medical", "synthetic", "", "", ""))
        self.ledger.save_messages([Message(2, 2, None, 1, "synthetic", "user", "", "", posted,
                                           "<p>synthetic second</p>", "full", False, 0)])
        self.seed_qc()
        self.seed_qc(2)
        observe = semantic_jev.JevClient._observe_post
        order, sent = [], []
        self.after_post = lambda: sent.append(order[-1])

        def pause_first(client, *args, **kwargs):
            pid = self.ledger.artifacts("semantic_usage")[-1]["project_id"]
            if not order:
                self.ledger.artifact_add("semantic_control", "paused", project_id=pid)
            order.append(pid)
            return observe(client, *args, **kwargs)

        with patch.object(semantic_jev.JevClient, "_observe_post", pause_first):
            self.run_qc(max_jobs=2)
        self.assertCountEqual(order, [1, 2])
        self.assertEqual((self.posts, semantic_store.jev_usage_today(self.ledger)), (1, 2))
        self.assertEqual(sent, [order[1]])
        self.assertFalse(self.ledger.artifacts("extract_qc", order[0]))
        self.assertTrue(self.ledger.artifacts("extract_qc", order[1]))

    def test_switching_from_qc_keeps_ordinary_and_local_judge_rules(self):
        self.seed_qc()
        self.switch()
        policy, errors = semantic_policy.runtime_config(self.cfg)
        self.assertFalse(errors)
        generation = semantic_runtime.config_generation(self.cfg)
        judge = semantic_drain._DrainJudge(policy, generation, None, llm_fn=None, cloud_only=False,
                                          qc_ledger=self.ledger, read_qc_config=lambda: self.cfg)
        qc = {"kind": semantic_drain.QC_JOB_KIND, "project_id": 1}
        judge.for_job(policy, generation, ledger=self.ledger, job=qc)
        self.assertFalse(judge.qc_authorized())
        ordinary, mismatch = judge.for_job(policy, generation, ledger=self.ledger,
                                            job={"kind": semantic_drain.JOB_KIND, "project_id": 1})
        self.assertFalse(mismatch)
        self.assertIsNone(judge.qc_authorized)
        self.assertTrue(ordinary.api_key)
        ordinary._check_key_current()
        self.cfg["semantic"]["judge"] = "local"
        local, errors = semantic_policy.runtime_config(self.cfg)
        self.assertFalse(errors)
        client, mismatch = judge.for_job(local, semantic_runtime.config_generation(self.cfg),
                                         ledger=self.ledger, job=qc)
        self.assertFalse(mismatch)
        self.assertFalse(client.uses_jev_window)
        self.assertIsNone(judge.qc_authorized)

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
