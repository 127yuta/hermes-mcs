"""Exercise cloud write contention and refusal handling without sending or reserving."""
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cloud_inference
import cloud_request_guard


def database_error(code):
    error = sqlite3.OperationalError("synthetic")
    error.sqlite_errorcode = code
    return error


class CloudSettlement(unittest.TestCase):
    def test_immediate_lock_failures_back_off_and_only_retry_saving(self):
        for code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY_SNAPSHOT):
            save = Mock(side_effect=[database_error(code) for _ in range(7)] + ["settled"])
            clock = SimpleNamespace(monotonic=lambda: 0.0, sleep=Mock())
            with patch.object(cloud_inference, "time", clock):
                self.assertEqual(cloud_inference._save_result(save), "settled")
            self.assertEqual(save.call_count, 8)
            self.assertEqual([call.args[0] for call in clock.sleep.call_args_list],
                             [0.01, 0.02, 0.04, 0.08, 0.16, 0.25, 0.25])

    def test_sqlite_wait_counts_toward_backoff_and_other_errors_propagate(self):
        clock = SimpleNamespace(monotonic=Mock(side_effect=[0, 5, 5]), sleep=Mock())
        save = Mock(side_effect=[database_error(sqlite3.SQLITE_BUSY), database_error(sqlite3.SQLITE_FULL)])
        with patch.object(cloud_inference, "time", clock), self.assertRaises(sqlite3.OperationalError) as caught:
            cloud_inference._save_result(save)
        self.assertEqual(caught.exception.sqlite_errorcode, sqlite3.SQLITE_FULL)
        self.assertEqual(save.call_count, 2)
        clock.sleep.assert_not_called()

    def test_unrecognizable_refusal_cannot_authorize_replacement_or_resend(self):
        for bad in (None, ("other", "timeout"), ([], "transport"), ("history", {}), ("after_send", [])):
            self.assertEqual(cloud_request_guard.classify_unit_stop(bad, progress=True, history=True),
                             ("hold", "unknown", False))
        unit = SimpleNamespace(refusal=None)
        cloud_inference.CloudInferenceUnit._refuse(unit, "after_send", [])
        self.assertEqual(unit.refusal, ("after_send", "unknown"))
        cloud_inference.CloudInferenceUnit._refuse(unit, "pre_send", "missing_key")
        self.assertEqual(unit.refusal, ("after_send", "unknown"))
        self.assertEqual(cloud_request_guard.classify_unit_stop(("after_send", "http_429"),
                         progress=True, history=True), ("defer", "http_429", False))
