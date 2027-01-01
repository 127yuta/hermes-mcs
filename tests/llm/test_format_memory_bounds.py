"""Synthetic response-format retention and busy-probe boundaries. All transports are stubs."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
from unittest.mock import patch

import local_llm as llm
import patient_context_quality_controller as controller


class FormatMemoryBounds(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.memory = type(controller._FORMAT_MODES)()
        self.enterContext(patch.object(controller, "_FORMAT_MODES", self.memory))
        self.waits = {}
        self.enterContext(patch.object(llm, "_probe_defer_since", self.waits))
        self.enterContext(patch.object(llm.time, "monotonic", self.clock))
        self.admission = self.enterContext(patch.object(llm, "admission_enabled", return_value=False))
        self.activity = self.enterContext(patch.object(llm, "slot_activity", return_value=None))
        self.send = self.enterContext(patch.object(llm, "probe_format", return_value="schema"))
        self.admitted = self.enterContext(patch.object(llm, "admitted_probe_format", return_value="schema"))
        self.enterContext(patch.object(llm, "bounded_request", side_effect=AssertionError("unexpected transport")))

    def clock(self):
        return self.now

    def probe(self, n, *, busy=False, memory=None, error=None):
        self.activity.return_value = {0: True, 1: busy}
        return llm.probe_format_cached("synthetic", str(n), {}, memory=self.memory if memory is None else memory,
                                       client_route="mcs.patient_context", clock=self.clock, error_out=error)

    def test_rotation_is_bounded_and_inactive_settings_expire(self):
        for n in range(257):
            self.assertEqual(self.probe(n), "schema")
            self.assertIsNone(self.probe(-1 - n, busy=True))
        self.assertLessEqual(len(self.memory), 64)
        self.assertLessEqual(len(self.waits), 64)
        self.now += 86400
        self.assertEqual(self.probe(300), "schema")
        self.assertEqual((len(self.memory), len(self.waits)), (1, 0))

    def test_regular_hits_keep_the_active_pair_and_sweep_old_waits(self):
        self.assertIsNone(self.probe(0, busy=True))
        self.assertEqual(self.probe(1), "schema")
        self.assertEqual(self.probe(2), "schema")
        for _ in range(4):
            self.now += 1800
            self.assertEqual(self.probe(2), "schema")
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual((len(self.memory), len(self.waits)), (1, 0))

    def test_active_verdict_and_wait_keep_their_place_and_original_deadline(self):
        for n in range(256):
            self.assertEqual(self.probe(0), "schema")
            self.assertIsNone(self.probe(-1, busy=True))
            self.assertEqual(self.probe(n + 1), "schema")
            self.assertIsNone(self.probe(-2 - n, busy=True))
        self.assertEqual(self.send.call_count, 257)
        self.now += llm.PROBE_DEFER_STARVATION_S - 1
        error = {}
        self.assertIsNone(self.probe(-1, busy=True, error=error))
        self.assertEqual(error, {"probe_deferred": 1})
        self.now += 1
        self.assertEqual(self.probe(-1, busy=True), "schema")
        self.assertEqual(self.send.call_count, 258)
        self.assertIsNone(self.probe(-1, busy=True, memory={}))
        self.assertIsNone(self.probe(-2, busy=True))  # Eviction never earns a probe.
        self.assertEqual(self.send.call_count, 258)

    def test_expired_wait_does_not_grant_a_probe_and_admission_bypasses_slots(self):
        self.assertIsNone(self.probe(1, busy=True))
        self.now += 86400
        self.assertIsNone(self.probe(1, busy=True))
        self.send.assert_not_called()
        self.admission.return_value = True
        self.activity.reset_mock()
        self.assertEqual(self.probe(1, busy=True), "schema")
        self.activity.assert_not_called()
        self.admitted.assert_called_once()
        self.assertFalse(self.waits)

    def test_admission_refused_before_a_send_preserves_an_existing_wait(self):
        self.assertIsNone(self.probe(0, busy=True))
        self.now += llm.PROBE_DEFER_STARVATION_S - 1
        self.admission.return_value = True
        self.admitted.return_value = None
        self.assertIsNone(self.probe(0, busy=True))
        self.admission.return_value = False
        self.now += 1
        self.assertEqual(self.probe(0, busy=True), "schema")
        self.send.assert_called_once()

    def test_concurrent_busy_probes_consume_the_wait_only_once(self):
        self.assertIsNone(self.probe(0, busy=True))
        self.now += llm.PROBE_DEFER_STARVATION_S
        barrier = Barrier(2, timeout=5)

        def activity(*args):
            barrier.wait()
            return {0: True}

        self.activity.side_effect = activity
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(self.probe, 0, busy=True, memory={}) for _ in range(2)]
            self.assertCountEqual([attempt.result() for attempt in attempts], [None, "schema"])
        self.send.assert_called_once()
        self.assertEqual(len(self.waits), 1)

    def test_downgrade_only_remembers_a_proven_verdict_until_the_retry_boundary(self):
        self.enterContext(patch.object(llm, "resolve", lambda cfg: ("synthetic", str(cfg["n"]))))
        rejected = {"status": 422, "rejection": "http_rejection"}
        accepted = {"status": 200, "text": "{}", "finish_reason": "stop"}
        def chat(_prompt, **kwargs):
            return rejected if kwargs["response_format"] else accepted
        self.enterContext(patch.object(llm, "chat", chat))
        for n in range(80):
            # With no schema, downgrade is the only cache insertion.
            self.assertEqual(controller._ask({"n": n}, {}, self.now + 600, lambda: True), {})
        self.assertLessEqual(len(self.memory), 64)
        self.assertEqual(self.probe(79), "plain")
        self.now += llm.FORMAT_PROBE_RETRY_S - 1
        self.assertEqual(self.probe(79), "plain")
        self.now += 1
        self.assertEqual(self.probe(79), "schema")
        self.send.assert_called_once()

    def test_unknown_activity_and_inconclusive_fallback_do_not_pin_a_mode(self):
        self.activity.side_effect = lambda *args: None
        def incomplete(*args, error_out, **kwargs):
            error_out["incomplete"] = True
            return "object"
        self.send.side_effect = incomplete
        self.assertEqual(self.probe(0), "object")
        self.send.side_effect = None
        self.assertEqual(self.probe(0), "schema")
        self.assertEqual(self.send.call_count, 2)
        self.assertFalse(self.waits)
