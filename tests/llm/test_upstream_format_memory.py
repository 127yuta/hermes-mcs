"""Synthetic format-only checks for extraction and semantic upstream sources."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, local
import unittest
from unittest.mock import patch

import extract_llm_provider as extract
import local_llm as llm
import semantic_transport as semantic


class UpstreamFormatMemory(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.target = ("synthetic", "0")
        for module in (extract, semantic):
            self.enterContext(patch.object(module, "_FMT_CACHE", type(module._FMT_CACHE)()))
            self.enterContext(patch.object(module, "_FMT_MODE", None))
            self.enterContext(patch.object(module, "_FMT_TS", 0.0))
        self.enterContext(patch.object(semantic, "_SUMMARY_FMT_CACHE", type(semantic._SUMMARY_FMT_CACHE)()))
        self.enterContext(patch.object(semantic, "_FMT_MIRROR", None))
        self.enterContext(patch.object(extract, "_FMT_TARGET", None))
        self.enterContext(patch.object(llm, "_probe_defer_since", {}))
        self.enterContext(patch.object(llm.time, "monotonic", lambda: self.now))
        self.enterContext(patch.object(llm, "slot_activity", return_value=None))
        self.enterContext(patch.object(llm, "admission_enabled", return_value=False))
        self.enterContext(patch.object(llm, "request_slot", return_value=1))
        self.enterContext(patch.object(llm, "bounded_request", side_effect=AssertionError("unexpected transport")))
        self.enterContext(patch.object(llm, "format_rejection_marks", return_value={}))
        self.enterContext(patch.object(extract, "_resolved_llm", lambda: self.target))
        self.enterContext(patch.object(extract, "_choose_slot", return_value=1))
        self.enterContext(patch.object(extract, "_opener_request", side_effect=AssertionError("unexpected send")))
        self.send = self.enterContext(patch.object(llm, "probe_format", side_effect=self.strongest))

    @staticmethod
    def strongest(endpoint, model, schema, **kwargs):
        return "schema" if schema is not None else "object"

    def test_rotation_and_expiry_keep_ladders_separate(self):
        for n in range(257):
            self.target = ("synthetic", str(n))
            self.assertEqual(extract._probe_format(), "schema")
            self.assertEqual(semantic._probe_format(*self.target), "object")
            self.assertIsNone(semantic._cached_format(*self.target, semantic._SUMMARY_FMT_CACHE))
            semantic._SUMMARY_FMT_CACHE[self.target] = ("plain", self.now)
            self.assertEqual(semantic._cached_format(*self.target, semantic._SUMMARY_FMT_CACHE), "plain")
            self.assertEqual(semantic._cached_format(*self.target), "object")
        for cache in (extract._FMT_CACHE, semantic._FMT_CACHE, semantic._SUMMARY_FMT_CACHE):
            self.assertLessEqual(len(cache), 64)
        self.now += 86400
        self.assertIsNone(extract._cached_format(self.target))
        self.assertIsNone(extract._cached_format(self.target))  # The legacy mirror cannot revive it.
        self.assertIsNone(semantic._cached_format(*self.target))
        self.assertIsNone(semantic._cached_format(*self.target, semantic._SUMMARY_FMT_CACHE))
        self.assertFalse(extract._FMT_CACHE or semantic._FMT_CACHE or semantic._SUMMARY_FMT_CACHE)

    def test_extraction_verdict_evicted_before_mirror_is_not_resurrected(self):
        entered, release = Event(), Event()
        original = llm.probe_format_cached

        def paused(*args, **kwargs):
            mode = original(*args, **kwargs)
            entered.set()
            self.assertTrue(release.wait(5))
            return mode

        with patch.object(llm, "probe_format_cached", paused), ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(extract._probe_format)
            try:
                self.assertTrue(entered.wait(5))
                extract._FMT_CACHE.clear()
            finally:
                release.set()
            self.assertEqual(result.result(), "schema")
        self.assertIsNone(extract._cached_format(self.target))
        self.assertEqual(extract._probe_format(), "schema")
        self.assertEqual(self.send.call_count, 2)

    def test_competing_verdict_is_not_overwritten_by_an_older_probe_result(self):
        original = llm.probe_format_cached

        def replaced(*args, **kwargs):
            mode = original(*args, **kwargs)
            extract._FMT_CACHE[self.target] = ("object", self.now)
            return mode

        with patch.object(llm, "probe_format_cached", replaced):
            self.assertEqual(extract._probe_format(), "schema")
        self.assertEqual(extract._cached_format(self.target), "object")
        self.assertEqual(extract._FMT_MODE, "object")

    def test_hit_does_not_rebase_later_extraction_downgrade(self):
        stamp = self.now
        self.assertEqual(extract._probe_format(), "schema")
        self.now += llm.FORMAT_PROBE_RETRY_S - 1
        self.assertEqual(extract._cached_format(self.target), "schema")
        self.assertEqual(extract._FMT_CACHE[self.target][1], stamp)
        self.enterContext(patch.object(extract, "_CALL_NOTES", local()))
        with patch.object(llm, "chat", side_effect=[
                {"status": 422, "rejection": "http_rejection"},
                {"status": 200, "text": "{}", "finish_reason": "stop"}]) as chat:
            self.assertEqual(extract._llm_call("synthetic"), {})
            self.assertEqual([c.kwargs["response_format"]["type"] for c in chat.call_args_list],
                             ["json_schema", "json_object"])
        self.assertEqual(extract._probe_format(), "object")
        self.now += 1
        self.assertEqual(extract._probe_format(), "schema")
        self.assertEqual(self.send.call_count, 2)

    def test_semantic_body_downgrade_and_durable_plain_do_not_cross_ladders(self):
        self.enterContext(patch.object(semantic, "llm_conf", return_value=self.target))
        self.enterContext(patch.object(semantic, "_long_marks", return_value={}))
        self.enterContext(patch.object(semantic, "_summary_target", return_value=True))
        self.enterContext(patch.object(semantic, "_failed", return_value=None))
        self.enterContext(patch.object(semantic, "_record_inference"))
        self.assertEqual(semantic._probe_format(*self.target), "object")
        with patch.object(llm, "chat", side_effect=[
                {"status": 422, "rejection": "http_rejection"},
                {"status": 200, "text": "{}", "finish_reason": "stop"}]) as chat:
            self.assertEqual(semantic.llm_chat("synthetic"), "{}")
            self.assertEqual([c.kwargs["response_format"]["type"] for c in chat.call_args_list],
                             ["json_schema", "json_object"])
        self.assertEqual(semantic._cached_format(*self.target, semantic._SUMMARY_FMT_CACHE), "object")
        self.now += llm.FORMAT_PROBE_RETRY_S
        self.assertIsNone(semantic._cached_format(*self.target, semantic._SUMMARY_FMT_CACHE))
        self.assertEqual(semantic._cached_format(*self.target), "object")
        with patch.object(llm, "format_rejection_marks", return_value={llm.format_key(*self.target): 1}):
            self.assertEqual(semantic._probe_format(*self.target), "plain")
        self.send.assert_called_once()

    def test_legacy_seed_and_busy_retry_keep_existing_verdict(self):
        extract._FMT_MODE, extract._FMT_TS = "schema", 0.0
        semantic._FMT_MODE, semantic._FMT_TS = "object", 0.0
        self.now += 86400
        self.assertEqual(extract._probe_format(), "schema")
        self.assertEqual(semantic._cached_format(*self.target), "object")
        self.send.assert_not_called()
        stale = self.now - llm.FORMAT_PROBE_RETRY_S - 1
        extract._FMT_MODE, extract._FMT_TS = "object", stale
        self.send.side_effect = None
        self.send.return_value = None
        self.assertIsNone(extract._probe_format())
        self.assertEqual((extract._FMT_MODE, extract._FMT_TS), ("object", stale))
