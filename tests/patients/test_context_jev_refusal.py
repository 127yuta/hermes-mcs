"""Follow a TypeSafe payment refusal of patient context checks with synthetic sources and no network."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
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
import patient_context_quality_identity as quality_identity
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import semantic_jev
import semantic_store
import semantic_transport
import semantic_usage_receipts
import test_cloud_switch_settlement as settlement

SOURCE_PASS = "patient_context_source_quality_pass_v1"
SOURCE_SKIP = "patient_context_source_quality_skipped_v1"


class ContextJevRefusal(unittest.TestCase):
    def setUp(self):
        self.open_case(self.enterContext)

    def open_case(self, enter):
        self.fixture = f = settlement.CloudSwitchSettlement()
        enter(f.callers("patient_context"))
        self.ledger, self.cfg = f.ledger, f.cfg
        self.cfg["semantic"] = {"mode": "assist", "project_ids": [1], "daily_request_budget": 3000}
        f.env.write_text(f.env.read_text() + "TYPESAFE_API_KEY=synthetic\nMCS_JEV_ENABLED=on\n")
        self.now = time.time()
        enter(patch.object(time, "time", lambda: self.now))
        enter(patch.object(state, "acquire_run_lock", lambda *a, **kw: os.open(os.devnull, os.O_RDONLY)))
        enter(patch.object(readiness, "_extraction_qc_ready", return_value=True))
        self.posts = self.local_calls = 0
        # What TypeSafe does with each request, by its ordinal: a status, or an exception to raise.
        self.jev = lambda ordinal: 402
        enter(patch.object(bounded_http, "bounded_http_request", self.post))
        enter(patch.object(semantic_transport, "llm_chat", self.local))
        f.seed_summary()
        f.on_post = lambda: None

    def post(self, url, method, body, timeout, **kwargs):
        self.assertEqual((url, method), (semantic_jev.JEV_ENDPOINT, "POST"))
        self.posts += 1
        outcome = self.jev(self.posts)
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome != 200:
            return outcome, {}, b""
        return 200, {}, json.dumps(dict(model=body["model"], answers=self.answers(body["questions"]),
                                        usage=dict(input_tokens=1, output_tokens=1))).encode()

    def local(self, prompt, timeout=None, max_tokens=None):
        self.local_calls += 1
        return json.dumps({"answers": self.answers(json.loads(prompt.rsplit("\nquestions:\n", 1)[1]))})

    @staticmethod
    def answers(questions):
        answers = {}
        for name, question in questions.items():
            options = question["criteria"]
            choice = next(o for o in ("supports", "omission_ok", "complete", "routine") if o in options)
            answers[name] = dict(type="choice", choice=choice, confidence=1.0,
                                 probabilities={o: float(o == choice) for o in options})
        return answers

    def run_context(self, ticks=12, *, seconds=61, admit_local=True):
        for _ in range(ticks):
            result = refresh.run_due(self.ledger, self.cfg, deadline=time.monotonic() + 600, admit=lambda: True,
                                     local_admit=lambda: admit_local, role="any", record_status_enabled=False)
            self.now += seconds
            if result.get("reason") == refresh.NOTHING_DUE_REASON:
                break
        return result

    def usage(self, *, local, operation=None):
        rows = [json.loads(row["meta"]) for row in self.ledger.artifacts("semantic_usage")]
        return [meta for meta in rows if (meta.get("judge_provider") == "local") is local
                and operation in (None, meta["operation"])]

    def shown(self):
        return refresh.context_view_input(self.ledger.db, 1, cfg=self.cfg)

    def test_refused_overview_and_source_finish_on_the_local_judge_while_jev_keeps_refusing(self):
        for explicit_mode in (True, False):
            with self.subTest(explicit_mode=explicit_mode), ExitStack() as stack:
                self.open_case(stack.enter_context)
                if not explicit_mode:
                    self.cfg["semantic"].pop("mode")
                self.run_context()
                # Each check was offered to Jev at most once, and its send stays on record.
                refused = self.usage(local=False)
                self.assertIn(self.posts, (1, 2))
                self.assertEqual(len(refused), self.posts)
                self.assertEqual(semantic_store.jev_usage_today(self.ledger), self.posts)
                for meta in refused:
                    self.assertEqual(meta["quality_result"], {"answers": {}, "invalid": [], "refused": "http_402"})
                self.assertEqual(refused[0]["operation"], "patient_summary_quality")
                # Both checks then finish locally, with no Jev answer and no skip.
                self.assertTrue(self.usage(local=True, operation="patient_summary_quality"))
                self.assertTrue(self.usage(local=True, operation="patient_source_quality"))
                self.assertEqual(len(self.ledger.artifacts(state.QUALITY_PASS)), 1)
                self.assertEqual(len(self.ledger.artifacts(SOURCE_PASS)), 1)
                self.assertFalse(self.ledger.artifacts(state.QUALITY_SKIP))
                self.assertFalse(self.ledger.artifacts(SOURCE_SKIP))
                self.assertTrue(self.shown())
                calls = self.posts, self.local_calls
                self.jev = lambda ordinal: 200
                self.assertEqual(self.run_context()["done"], 0)
                self.assertEqual((self.posts, self.local_calls), calls)

    def test_refused_checks_wait_for_local_capacity_without_more_external_sends(self):
        self.run_context(admit_local=False)
        self.assertEqual((self.posts, self.local_calls), (2, 0))
        self.assertFalse(self.usage(local=True))
        self.assertFalse(self.ledger.artifacts(state.QUALITY_PASS))
        self.assertIsNone(self.shown())
        self.jev = lambda ordinal: 200
        self.now += 4 * 3600
        self.run_context()
        self.assertEqual((self.posts, self.local_calls), (2, 3))
        self.assertEqual(len(self.ledger.artifacts(state.QUALITY_PASS)), 1)
        self.assertEqual(len(self.ledger.artifacts(SOURCE_PASS)), 1)
        self.assertTrue(self.shown())

    def test_refusal_after_a_valid_jev_answer_keeps_that_source_with_jev(self):
        self.jev = lambda ordinal: 200 if ordinal < 3 else 402
        self.run_context()
        self.assertGreaterEqual(self.posts, 3)
        self.assertTrue(self.ledger.artifacts(state.QUALITY_PASS))
        self.assertEqual((self.local_calls, self.usage(local=True)), (0, []))
        self.assertFalse(self.ledger.artifacts(SOURCE_PASS))
        self.assertFalse(self.ledger.artifacts(SOURCE_SKIP))
        self.assertIsNone(self.shown())
        # Jev answers again: the same source finishes with Jev, past every wait of a refused or unanswered request.
        self.jev = lambda ordinal: 200
        for _ in range(3):
            self.now += 6 * 3600
            self.run_context()
        self.assertEqual((self.local_calls, self.usage(local=True)), (0, []))
        self.assertEqual(len(self.ledger.artifacts(SOURCE_PASS)), 1)
        self.assertTrue(self.shown())

    def test_unanswered_overview_request_stays_with_jev_while_later_requests_are_refused(self):
        self.jev = lambda ordinal: TimeoutError() if ordinal == 1 else 402
        self.run_context()
        sent = self.usage(local=False, operation="patient_summary_quality")
        self.assertEqual(len(sent), 1)
        self.assertNotIn("quality_result", sent[0])
        self.assertFalse(self.usage(local=True, operation="patient_summary_quality"))
        self.assertFalse(self.ledger.artifacts(state.QUALITY_PASS))
        self.assertFalse(self.ledger.artifacts(state.QUALITY_SKIP))
        self.assertIsNone(self.shown())

    def test_local_call_ending_without_an_answer_can_resume_after_backoff(self):
        for fail_at, reply in ((1, None), (1, "not json"), (1, '{"answers": {}}'), (3, None)):
            with self.subTest(fail_at=fail_at, reply=reply), ExitStack() as stack:
                self.open_case(stack.enter_context)
                attempted = []

                def local(prompt, timeout=None, max_tokens=None):
                    attempted.append(self.now)
                    if len(attempted) == fail_at:
                        return reply
                    return self.local(prompt, timeout, max_tokens)

                stack.enter_context(patch.object(semantic_transport, "llm_chat", local))
                for _ in range(15):
                    self.run_context(1)
                    if len(attempted) == fail_at:
                        break
                self.assertEqual(len(attempted), fail_at)
                failed = self.usage(local=True)[-1]
                self.assertEqual(failed["quality_result"], {
                    "answers": {}, "invalid": [], "local_failure": "call_ended"})
                self.assertTrue(semantic_usage_receipts.patient_summary_usage_resolved(self.ledger.db, 1, failed))
                fake = {**self.usage(local=False)[0], "quality_result": failed["quality_result"]}
                self.assertFalse(semantic_usage_receipts.patient_summary_usage_resolved(self.ledger.db, 1, fake))
                operation = failed["operation"]
                if fail_at == 1:
                    self.assertEqual(operation, "patient_summary_quality")
                    self.assertIsNone(self.shown())
                else:
                    self.assertEqual(operation, "patient_source_quality")
                    self.assertTrue(self.ledger.artifacts(state.QUALITY_PASS))
                    self.assertFalse(self.ledger.artifacts(SOURCE_PASS))
                count = len(self.usage(local=True, operation=operation))
                self.now = attempted[-1] + 299
                self.run_context(3, seconds=0)
                self.assertEqual(len(self.usage(local=True, operation=operation)), count)
                self.jev = lambda ordinal: 200
                for _ in range(16):
                    self.now += 300
                    self.run_context(1)
                    if self.shown() and self.ledger.artifacts(SOURCE_PASS):
                        break
                self.assertTrue(self.shown())
                self.assertEqual(len(self.ledger.artifacts(state.QUALITY_PASS)), 1)
                self.assertEqual(len(self.ledger.artifacts(SOURCE_PASS)), 1)
                self.assertFalse(self.ledger.artifacts(state.QUALITY_SKIP))
                self.assertFalse(self.ledger.artifacts(SOURCE_SKIP))
                self.assertEqual(len(self.usage(local=True, operation=operation)), count + 1)
                self.assertFalse([r for r in self.usage(local=False, operation=operation)
                                  if "refused" not in r["quality_result"]])
                self.assertEqual(semantic_store.jev_usage_today(self.ledger), self.posts)

    def test_a_failed_retry_write_does_not_release_an_unresolved_reservation(self):
        self.ledger.db.execute(f"""CREATE TEMP TRIGGER retry_write_error BEFORE INSERT ON artifacts
            WHEN NEW.kind='{state.QUALITY_RETRY}'
            BEGIN SELECT RAISE(ABORT, 'synthetic write error'); END""")
        with patch.object(semantic_transport, "llm_chat", return_value=None) as local:
            for _ in range(8):
                self.run_context(1)
                if local.called:
                    break
        self.assertEqual(local.call_count, 1)
        operation = "patient_summary_quality"
        failed, = self.usage(local=True, operation=operation)
        self.assertNotIn("quality_result", failed)
        self.assertFalse(self.ledger.artifacts(state.QUALITY_RETRY))
        self.ledger.db.execute("DROP TRIGGER retry_write_error")
        self.now += 7 * 3600
        self.run_context()
        self.assertEqual(self.usage(local=True, operation=operation), [failed])
        self.assertFalse(self.ledger.artifacts(state.QUALITY_PASS))
        self.assertIsNone(self.shown())

    def test_repeated_local_call_failure_holds_each_page_without_a_pass(self):
        with patch.object(semantic_transport, "llm_chat", return_value=None) as local:
            for _ in range(52):
                self.run_context(1, seconds=3601)
                if local.call_count >= 12:
                    break
            self.assertEqual(local.call_count, 12)
            for operation in ("patient_source_quality", "patient_summary_quality"):
                self.assertEqual(len(self.usage(local=True, operation=operation)), 6)
            self.assertIsNone(self.shown())
            self.assertFalse(self.ledger.artifacts(state.QUALITY_PASS))
            self.assertFalse(self.ledger.artifacts(SOURCE_PASS))
            self.assertFalse(self.ledger.artifacts(state.QUALITY_SKIP))
            self.assertFalse(self.ledger.artifacts(SOURCE_SKIP))
            self.now += 86400
            self.run_context()
            self.assertEqual(local.call_count, 12)

    def jev_send_off(self):
        self.fixture.env.write_text(self.fixture.env.read_text().replace("MCS_JEV_ENABLED=on", "MCS_JEV_ENABLED=off"))
        self.jev = lambda ordinal: AssertionError("Jev is not asked while its sending is off")

    def test_checks_passed_under_an_earlier_assessment_do_not_keep_new_checks_with_jev(self):
        for refusal in ("sending_off", "payment"):
            with self.subTest(refusal=refusal), ExitStack() as stack:
                self.open_case(stack.enter_context)
                self.jev = lambda ordinal: 200
                self.run_context()
                self.assertEqual((len(self.ledger.artifacts(state.QUALITY_PASS)),
                                  len(self.ledger.artifacts(SOURCE_PASS)), self.local_calls), (1, 1, 0))
                stack.enter_context(patch.object(quality_identity, "QA_VERSION", quality_identity.QA_VERSION + 1))
                posts = self.posts
                if refusal == "sending_off":
                    self.jev_send_off()
                else:
                    self.jev = lambda ordinal: 402
                self.run_context()
                # Nothing of the new checks had started: each goes to the local judge, after at most one refused send.
                self.assertEqual(self.posts - posts, 0 if refusal == "sending_off" else 2)
                self.assertTrue(self.usage(local=True, operation="patient_summary_quality"))
                self.assertTrue(self.usage(local=True, operation="patient_source_quality"))
                self.assertEqual((len(self.ledger.artifacts(state.QUALITY_PASS)),
                                  len(self.ledger.artifacts(SOURCE_PASS))), (2, 2))
                self.assertTrue(self.shown())

    def test_an_unverifiable_previous_pass_cannot_release_the_judge(self):
        for kind, operation in ((state.QUALITY_PASS, "patient_summary_quality"), (SOURCE_PASS, "patient_source_quality")):
            with self.subTest(kind=kind), ExitStack() as stack:
                self.open_case(stack.enter_context)
                self.jev = lambda ordinal: 200
                self.run_context()
                with self.ledger.db:
                    self.assertEqual(self.ledger.db.execute(
                        "UPDATE artifacts SET content='{}' WHERE kind=?", (kind,)).rowcount, 1)
                stack.enter_context(patch.object(quality_identity, "QA_VERSION", quality_identity.QA_VERSION + 1))
                self.jev_send_off()
                self.run_context()
                self.assertFalse(self.usage(local=True, operation=operation))

    def test_an_earlier_assessment_without_its_pass_still_keeps_the_source_with_jev(self):
        for earlier in ("answered_in_part", "unanswered", "failed"):
            with self.subTest(earlier=earlier), ExitStack() as stack:
                self.open_case(stack.enter_context)
                good = self.answers
                if earlier == "failed":
                    self.answers = lambda questions: (good(questions) if self.posts == 1 else {
                        name: dict(type="choice", choice=choice, confidence=1.0,
                                   probabilities={o: float(o == choice) for o in question["criteria"]})
                        for name, question in questions.items()
                        for choice in [next(o for o in ("not_supported", "missing") if o in question["criteria"])]})
                self.jev = lambda ordinal: TimeoutError() if earlier == "unanswered" and ordinal == 3 else 200
                for _ in range(12):
                    if earlier == "answered_in_part" and self.posts == 2:
                        break
                    self.run_context(ticks=1)
                self.answers = good
                self.assertFalse(self.ledger.artifacts(SOURCE_PASS))
                stack.enter_context(patch.object(quality_identity, "QA_VERSION", quality_identity.QA_VERSION + 1))
                self.jev_send_off()
                for _ in range(2):
                    self.run_context()
                    self.now += 6 * 3600
                self.assertFalse(self.usage(local=True, operation="patient_source_quality"))
                self.assertFalse(self.ledger.artifacts(SOURCE_PASS))
                self.assertFalse(self.ledger.artifacts(SOURCE_SKIP))

    def test_fixed_jev_judge_never_uses_the_local_judge_after_a_refusal(self):
        self.cfg["semantic"]["judge"] = "jev"
        self.run_context()
        self.assertGreaterEqual(self.posts, 1)
        self.assertEqual((self.local_calls, self.usage(local=True)), (0, []))


if __name__ == "__main__":
    unittest.main()
