"""Use fake loopback replies and temporary physical locks to exercise local admission."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import extract_llm_provider
import environment_diagnostics
import llm_admission_opener as opener
import llm_slot_schedule as schedule
import llm_switch
import local_llm


def reply(slots):
    return 200, {}, slots if isinstance(slots, bytes) else json.dumps(slots).encode()


def slot(index, busy=False):
    return {"id": index, "is_processing": busy}


class LocalSlotEvidence(unittest.TestCase):
    def test_all_slots_must_be_observed_before_reopening_admission(self):
        for slots, empty, pinned in (
                ([slot(2), slot(0), slot(1)], True, True),
                ([slot(0), slot(1)], False, True),
                ([slot(0), slot(2)], False, False),
                ([slot(0, True), slot(1), slot(2)], False, True),
                ([slot(0), slot(1, True), slot(2)], False, False),
                # A server with more slots than lanes: every lane and every extra slot counts.
                ([slot(index) for index in range(4)], True, True),
                ([slot(0), slot(1), slot(2), slot(3, True)], False, True),
                ([slot(1), slot(2), slot(3)], False, True),
                ([slot(3)], False, False)):
            with self.subTest(slots=slots):
                request = Mock(return_value=reply(slots))
                self.assertIs(local_llm._slots_idle(local_llm.ENDPOINT, None, request), empty)
                self.assertIs(local_llm._slots_idle(local_llm.ENDPOINT, None, request, 1), pinned)
                self.assertFalse(local_llm._slots_idle(local_llm.ENDPOINT, None, request, True))

    def test_bad_observations_neither_release_a_slot_nor_count_as_congestion(self):
        for sample in ([slot(True)], [slot(1.0)], [slot(-1)], [slot(1, "false")],
                       [slot(1, 0)], [slot(1), slot(1, True)], [slot(1), slot(1)], [slot(1), None],
                       [{"is_processing": True}, slot(1)], [slot(1), {"id": 0}],
                       b'[{"id":1,"is_processing":true,"is_processing":false}]', [], b'invalid'):
            with self.subTest(sample=sample):
                request = Mock(return_value=reply(sample))
                self.assertFalse(local_llm._slots_idle(local_llm.ENDPOINT, None, request, 1))
                with patch.object(extract_llm_provider, "_resolved_llm", return_value=(local_llm.ENDPOINT, "")), \
                        patch.object(extract_llm_provider, "_opener_request", request):
                    self.assertIsNone(extract_llm_provider._slots_busy(None))
                confirmed, error, _ = self.wait([sample] * 4)
                self.assertFalse(confirmed)
                self.assertEqual(error["slot_wait_confirmed"], 0)
                self.assertNotIn("congested", error)

    def wait(self, samples):
        now = [0.0]
        clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0]+seconds))
        request = Mock(side_effect=[reply(sample) for sample in samples])
        error = {}
        with patch.object(local_llm, "time", clock), patch.object(local_llm, "SLOT_WAIT_MAX_S", 2):
            result = local_llm._wait_slot_idle(request, local_llm.ENDPOINT, 1, None, error)
        return result, error, request.call_count

    def test_a_partial_or_inconsistent_sample_breaks_the_consecutive_idle_run(self):
        for interruption in ([slot(0, True)], [slot(1), slot(1, True)]):
            result, error, calls = self.wait([[slot(1)], interruption, [slot(1)], [slot(1)]])
            self.assertTrue(result)
            self.assertEqual(calls, 4)
            self.assertNotIn("congested", error)
        for busy_elsewhere in (0, 3):
            confirmed, error, calls = self.wait([[slot(busy_elsewhere, True), slot(1)], [slot(1)]])
            self.assertTrue(confirmed)
            self.assertEqual((calls, error["congested"]), (2, 1))

    def test_anonymous_health_counts_cannot_prove_physical_slot_identity(self):
        anonymous = [{"is_processing": False}] * 3
        request = Mock(side_effect=[reply({"status": "ok"}), reply(anonymous), reply(anonymous)])
        self.assertEqual(local_llm.probe_status(local_llm.ENDPOINT, request=request),
                         {"health": "ok", "slots_total": 3, "slots_busy": 0})
        self.assertFalse(local_llm._slots_idle(local_llm.ENDPOINT, None, request))

    def test_unknown_health_code_keeps_only_independent_slot_counts(self):
        for status in ("synthetic_status", "OK", None, 1, ["ok"]):
            with self.subTest(status=status):
                request = Mock(side_effect=[reply({"status": status}), reply([{"is_processing": False}])])
                self.assertEqual(local_llm.probe_status(local_llm.ENDPOINT, request=request),
                                 {"slots_total": 1, "slots_busy": 0})

    def test_one_serial_slot_requires_the_active_profile_and_fresh_server(self):
        broker = SimpleNamespace(fenced_until=lambda: 10)
        models = {"data": [{"id": "synthetic-I"}]}
        idle = {"is_processing": False, "n_ctx": 16384}
        endpoint = local_llm.ENDPOINT
        with TemporaryDirectory() as temp, patch.object(llm_switch, "ROOT", Path(temp)), \
                patch.object(opener, "_listener_pids", return_value={42}), \
                patch.object(environment_diagnostics, "process_started_at", return_value=11) as started, \
                patch.object(llm_switch, "read_profile", return_value={"qwen": "synthetic-Q", "inkling": "synthetic-I"}), \
                patch.object(local_llm, "bounded_request") as request:
            active = Path(temp) / "active"
            request.return_value = reply([idle])
            self.assertEqual(opener._unproven(broker, endpoint), "server_busy")
            active.write_text("synthetic-I")
            for slots, expected in (([idle], None), ([dict(idle, id=0)], None),
                                    ([dict(idle, id=True)], "server_busy"), ([dict(idle, id=1)], "server_busy"),
                                    ([dict(idle, is_processing=True)], "server_busy"),
                                    ([dict(idle, n_ctx=8192)], "server_busy"), ([slot(0)], "server_busy"),
                                    ([idle, idle], "server_busy"), ([dict(idle, id=i) for i in range(3)], None)):
                with self.subTest(slots=slots):
                    request.reset_mock()
                    request.side_effect = [reply(models), reply(slots)]
                    self.assertEqual(opener._unproven(broker, endpoint), expected)
                    self.assertEqual([call.args[0] for call in request.call_args_list],
                                     list(local_llm.probe_urls(endpoint)))
                    self.assertEqual(len({call.args[-1] for call in request.call_args_list}), 1)
            for stale in ({"data": [{"id": "synthetic-Q"}]}, {"data": models["data"] * 2},
                          b'{"data":[{"id":"other","id":"synthetic-I"}]}'):
                request.side_effect = [reply(stale)]
                self.assertEqual(opener._unproven(broker, endpoint), "server_busy")
            request.reset_mock()
            for marker in ("pending", "restore.json"):
                path = Path(temp) / marker
                path.touch()
                self.assertEqual(opener._unproven(broker, endpoint), "server_busy")
                path.unlink()
            with llm_switch.guard(Path(temp) / "serial"):
                self.assertEqual(opener._unproven(broker, endpoint), "server_busy")
            started.return_value = 10
            self.assertEqual(opener._unproven(broker, endpoint), "server_not_restarted")
            request.assert_not_called()

    def test_probe_cannot_spend_the_next_requests_minimum_budget(self):
        request = Mock()
        clock = SimpleNamespace(monotonic=lambda: 10.0)
        with patch.dict(os.environ, {local_llm.SCHEDULE_ENV: "", local_llm.TURN_LOCK_ENV: ""}), \
                patch.object(local_llm, "time", clock), local_llm.call_turn(20, 1, slot=1):
            error = {}
            self.assertIsNone(local_llm.chat("synthetic", deadline=11, turn_min_s=2,
                                             request_fn=request, error_out=error))
            self.assertEqual(error, {"kind": "busy"})
            with local_llm._request_turn(12, 1, 2) as held:
                self.assertEqual(held, 1)
        request.assert_not_called()

    def test_slot_lock_failure_releases_both_the_current_and_earlier_descriptors(self):
        seen = []

        def attempt(fd):
            seen.append(fd)
            if len(seen) == 2:
                raise OSError("synthetic lock failure")
            return True

        with TemporaryDirectory() as directory, patch.object(schedule, "_try", side_effect=attempt):
            with self.assertRaisesRegex(OSError, "synthetic lock failure"):
                schedule._available(directory)
            self.assertEqual(len(seen), 2)
            for fd in seen:
                with self.assertRaises(OSError):
                    os.fstat(fd)
