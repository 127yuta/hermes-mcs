"""Synthetic switch tests. Never invoke a host service or real HTTP endpoint."""
import importlib.util
import json
import os
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import urllib.error

import bounded_http

SPEC = importlib.util.spec_from_file_location(
    "switch_under_test", Path(__file__).resolve().parents[2] / "mcs/llm/transport/llm_switch.py")
sw = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sw)


_idle = sw.idle


class RegistrationTests(unittest.TestCase):
    def test_stopped_requires_unambiguous_service_state(self):
        def registration(fields):
            body = "\tpath = /fixture.plist\n" + fields + "\tresource coalition = {\n\t\tstate = active\n\t}\n"
            replies = [Mock(returncode=0, stdout=body), Mock(returncode=113)]
            with patch.object(sw, "run", side_effect=replies):
                return sw.current()

        tag = sw.LABELS[0], Path("/fixture.plist")
        self.assertEqual(registration("\tstate = not running\n"), (*tag, None))
        self.assertEqual(registration("\tstate = running\n\tpid = 43\n"), (*tag, 43))
        for fields in ("", "\tstate = waiting\n", "\tstate = running\n",
                       "\tstate = not running\n\tpid = 58\n", "\tpid = 0\n", "\tpid = ?\n",
                       "\tstate = not running\n\tstate = running\n", "\tpid = 1\n\tpid = 2\n"):
            with self.subTest(fields=fields), self.assertRaises(sw.Refused):
                registration(fields)


class SwitchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.label = sw.LABELS[0]
        self.original = root / "Library/LaunchAgents" / (self.label + ".plist")
        self.original.parent.mkdir(parents=True)
        self.original.write_bytes(plistlib.dumps({"Label": self.label}))
        self.before = self.original.read_bytes()
        self.other = root / "inkling.plist"
        self.profile = dict(label=self.label, inkling="Inkling", qwen="Qwen", config="test")
        (root / "profile.json").write_text(json.dumps(self.profile))
        self.job = (self.label, self.original, 42)
        self.events = []
        for ctx in (patch.object(sw, "ROOT", root), patch.object(Path, "home", return_value=root),
                    patch.object(sw, "current", side_effect=lambda: self.job),
                    patch.object(sw, "owns_port", return_value=True),
                    patch.object(sw, "idle", return_value=True),
                    patch.object(sw, "run", side_effect=AssertionError("unexpected subprocess")),
                    patch.object(sw, "probe", side_effect=AssertionError("unexpected HTTP"))):
            ctx.start()
            self.addCleanup(ctx.stop)

    def change(self, target, fail=False):
        def start(label, path, model):
            self.assertIsNone(self.job)
            self.job = label, path, 45
            self.events.append("start " + model)
            if fail and model == "Inkling":
                raise sw.Refused("failed")

        def stop(label, path, *, stopped=None):
            self.assertEqual(self.job[:2], (label, path))
            self.events.append("stop")
            self.job = None

        with patch.object(sw, "preflight", return_value=["strata"]), patch.object(
                sw, "stop", stop), patch.object(sw, "start", start), sw.guard(sw.ROOT / "lock"):
            sw.switch(target, self.profile)

    def test_wire_requires_the_original_private_lock_directory(self):
        body = {"model": "Qwen"}
        for name in ("lock", "serial", "digests.lock"):
            with self.subTest(name=name):
                path = sw.ROOT / name
                path.symlink_to(sw.ROOT / "profile.json")
                with self.assertRaises(OSError), sw.guard(path):
                    self.fail("a linked lock was used")
                path.unlink()
        for missing in (True, False):
            link = sw.ROOT / "not-a-switch-folder"
            link.symlink_to(sw.ROOT / "missing" if missing else sw.ROOT)
            with patch.object(sw, "ROOT", link), self.assertRaises(ValueError), sw.wire(sw.ENDPOINT, body):
                self.fail("an unverifiable switch was bypassed")
            link.unlink()
        self.assertFalse((sw.ROOT / "lock").exists())

    def test_guard_revalidates_the_lock_after_acquisition(self):
        path = sw.ROOT / "lock"
        acquire = sw.fcntl.flock

        def replace(fd, mode):
            acquire(fd, mode)
            os.replace(path, path.with_suffix(".old"))
            path.touch()

        with patch.object(sw.fcntl, "flock", replace), self.assertRaises(ValueError), sw.guard(path, False):
            self.fail("the lock moved while we waited")
        with sw.guard(path, False):
            with self.assertRaises(sw.SwitchBusy), sw.guard(path):
                self.fail("the shared model lock was ignored")

    def test_round_trip_and_idempotence(self):
        self.change("inkling")
        self.change("inkling")
        self.change("qwen")
        self.assertEqual(self.events, ["stop", "start Inkling", "stop", "start Qwen"])
        self.assertEqual(self.original.read_bytes(), self.before)
        self.assertFalse((sw.ROOT / "active").exists())

    def test_stopped_registration_rechecked_before_bootout(self):
        stopped = self.label, self.original, None
        with self.assertRaises(sw.Refused):
            sw.stop(self.label, self.original, stopped=stopped)
        sw.run.assert_not_called()

    def test_rollback(self):
        with self.assertRaisesRegex(sw.Refused, "restored"):
            self.change("inkling", fail=True)
        self.assertEqual(self.events, ["stop", "start Inkling", "stop", "start Qwen"])
        self.assertFalse((sw.ROOT / "pending").exists())

    def test_busy(self):
        sw.idle.return_value = False
        with self.assertRaises(sw.Refused):
            self.change("inkling")
        self.assertFalse(self.events)

    def test_wrong_owner(self):
        self.job = self.label, sw.ROOT / "foreign.plist", 1
        with self.assertRaises(sw.Refused):
            self.change("inkling")
        self.assertFalse(self.events)

    def test_idle_requires_model_and_integer_context_for_every_slot(self):
        sw.idle.side_effect = _idle
        for n_ctx, ok in ((None, False), ("16384", False), (16383, False), (16384, True), (32768, True)):
            slots = [{"n_ctx": 32768, "is_processing": False}, {"is_processing": False, "n_ctx": n_ctx}]
            sw.probe.side_effect = {"/v1/models": {"data": [{"id": "Qwen"}]}, "/slots": slots}.__getitem__
            with self.subTest(n_ctx=n_ctx):
                self.assertIs(sw.idle("Qwen"), ok)

    def test_processing_model_is_identifiable_but_cannot_switch(self):
        sw.probe.side_effect = {"/v1/models": {"data": [{"id": "Qwen"}]},
                                "/slots": [{"is_processing": True, "n_ctx": 16384}]}.__getitem__
        sw.idle.side_effect = _idle
        self.assertEqual(sw.verified_backend(require_idle=False), "Qwen")
        with self.assertRaises(sw.Refused):
            sw.verified_backend()
        with self.assertRaises(sw.Refused):
            self.change("inkling")
        self.assertFalse(self.events)
        sw.owns_port.return_value = False
        with self.assertRaises(sw.Refused):
            sw.verified_backend(require_idle=False)

    def test_request_and_switch_lock(self):
        self.change("inkling")
        body = {"id_slot": 2, "model": "Inkling", "response_format": {"type": "json_object"}}
        with sw.wire(sw.ENDPOINT, body) as out:
            self.assertNotIn("id_slot", out)
            self.assertEqual(out["model"], "Inkling")
            self.assertEqual(out["response_format"], body["response_format"])
            with self.assertRaises(sw.SwitchBusy):
                self.change("qwen")
            with self.assertRaises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, body):
                self.fail()
        self.assertEqual(body["id_slot"], 2)

    def _break_off(self, error, recovering):
        """One admitted Inkling request that ends with ``error``. ``recovering()`` answers every
        idle check after the admission one. A clock that only sleeping moves replaces real time."""
        now, checks, waits = [100.0], [], []

        def idle(model):
            if not checks:
                checks.append("admission")
                return True
            checks.append(model)
            return recovering()

        def sleep(seconds):
            waits.append(seconds)
            now[0] += seconds

        sw.idle.side_effect = idle
        with patch.object(sw.time, "monotonic", lambda: now[0]), patch.object(sw.time, "sleep", sleep), \
                self.assertRaises(type(error)) as raised, sw.wire(sw.ENDPOINT, {"model": "Inkling"}):
            raise error
        self.assertIs(raised.exception, error)
        sw.idle.side_effect = None
        return checks[1:], waits

    def _assert_lock_released(self):
        with sw.wire(sw.ENDPOINT, {"model": "Inkling"}) as out:
            self.assertEqual(out["model"], "Inkling")

    def test_recovery_wait_refuses_other_requests_and_the_switch(self):
        self.change("inkling")
        # Recorded, not asserted, inside the check: the wait swallows whatever a check raises.
        refused = []

        def recovering():
            for attempt in (lambda: self.change("qwen"), self._assert_lock_released):
                try:
                    attempt()
                except sw.SwitchBusy:
                    refused.append(True)
                else:
                    refused.append(False)
            return len(refused) > 2

        checks, waits = self._break_off(TimeoutError("synthetic"), recovering)
        self.assertEqual(checks, ["Inkling"] * 2)
        self.assertEqual(refused, [True] * 4)
        self.assertEqual(len(waits), 1)
        self._assert_lock_released()
        self.change("qwen")

    def test_recovery_wait_is_bounded_and_keeps_the_original_error(self):
        self.change("inkling")

        def broken():
            raise sw.Refused("probe failed")

        for recovering in (lambda: False, broken):
            with self.subTest(recovering=recovering):
                checks, waits = self._break_off(ConnectionResetError("synthetic"), recovering)
                self.assertGreater(len(checks), 1)
                self.assertGreaterEqual(sum(waits), sw.RECOVERY_WAIT_S)
                self.assertLess(sum(waits), sw.RECOVERY_WAIT_S + 2 * sw.RECOVERY_POLL_S)
                self._assert_lock_released()

    def test_unsent_or_answered_requests_do_not_wait(self):
        self.change("inkling")
        for error in (ConnectionRefusedError("synthetic"), bounded_http.NotSentTimeout("synthetic"),
                      urllib.error.URLError(ConnectionRefusedError("synthetic")),
                      sw.SwitchBusy("synthetic"), ValueError("synthetic")):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self._break_off(error, lambda: False), ([], []))
                self._assert_lock_released()

    def test_qwen_never_checks_for_recovery(self):
        sw.idle.reset_mock()
        for root in (sw.ROOT, sw.ROOT / "absent"):
            with self.subTest(root=root), patch.object(sw, "ROOT", root), \
                    self.assertRaises(TimeoutError), sw.wire(sw.ENDPOINT, {"model": "Qwen"}):
                raise TimeoutError("synthetic")
        with self.assertRaises(TimeoutError), sw.wire("http://localhost:9090/v1", {"model": "Qwen"}):
            raise TimeoutError("synthetic")
        sw.idle.assert_not_called()

    def test_every_loopback_spelling_is_the_switched_server(self):
        path = "/v1/chat/completions"
        self.change("inkling")
        (sw.ROOT / "pending").touch()
        for host in ("127.0.0.1", "localhost", "LOCALHOST"):
            endpoint = f"http://{host}:8080{path}"
            with self.subTest(endpoint=endpoint):
                self.assertEqual(sw.selected_model(endpoint, "Qwen"), "Inkling")
                with self.assertRaises(sw.SwitchBusy), sw.wire(endpoint, {"model": "Inkling"}):
                    self.fail()
        for endpoint in (f"http://[::1]:8080{path}", f"http://localhost:9090{path}", f"http://localhost{path}", "http://localhost:8080/other",
                         f"http://example.invalid:8080{path}", f"https://localhost:8080{path}",
                         f"http://localhost:bad{path}", "synthetic", None):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(sw.selected_model(endpoint, "Qwen"), "Qwen")

    def test_same_model_reads_file_names_and_paths(self):
        for configured, served in (
                ("Qwen3.5-9B", "Qwen3.5-9B"),
                ("Qwen3.5-9B", "Qwen_Qwen3.5-9B-Q4_K_M.gguf"),
                ("Qwen3.5-9B", "Qwen3.5-9B.i1-Q4_K_M.gguf"),
                ("Qwen3.5-9B", "Qwen3.5-9B-Instruct"),
                ("Qwen3.8-27B-UD-Q4_K_M", "Qwen3.8-27B"),
                ("Qwen3.5-9B", "/Users/synthetic/models/Qwen3.5-9B-Q4_K_M.gguf"),
                ("Qwen3.5-9B", "unsloth/Qwen3.5-9B-GGUF:Q4_K_M"),
                ("Qwen3.8-27B", "Qwen3.8-27B-UD-Q4_K_M.gguf"),
                ("Qwen4-35B-A3B-UD-IQ4_XS", "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"),
                ("Qwen3.5-122B-A10B", "Qwen3.5-122B-A10B-Q4_K_M-00001-of-00003.gguf"),
                ("C:\\models\\Qwen3.5-9B.gguf", "qwen3.5-9b")):
            with self.subTest(configured=configured, served=served):
                self.assertTrue(sw.same_model(configured, served))
        for configured, served in (("Qwen3.5-9B", "Qwen3.8-27B-UD-Q4_K_M.gguf"), ("Qwen3.5-9B", "Qwen3.5-122B-A10B"),
                            ("Qwen4-35B-A3B-UD-IQ4_XS", "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf")):
            with self.subTest(configured=configured, served=served):
                self.assertFalse(sw.same_model(configured, served))
        self.assertEqual(len(sw.model_label("x" * 200)), 80)
        long = "x" * 90
        self.assertTrue(sw.same_model(long, f"prefix_{long}-Q4_K_M.gguf"))
        self.assertFalse(sw.same_model(long + "a", long + "b"))
        self.assertFalse(sw.same_model(long + "-Q4_K_M", long + "-Q8_0.gguf"))

    def test_stale_login_marker(self):
        self.change("inkling")
        self.job = self.label, self.original, 46
        with self.assertRaises(sw.Refused), sw.wire(sw.ENDPOINT, {"model": "Inkling"}):
            self.fail()
        self.change("qwen")
        self.assertEqual(sw.selected_model(sw.ENDPOINT, "Qwen"), "Qwen")

    def test_interrupted(self):
        (sw.ROOT / "lock").touch()
        (sw.ROOT / "pending").touch()
        with self.assertRaises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, {}):
            self.fail()
        self.change("qwen")
        self.assertFalse((sw.ROOT / "pending").exists())

    def test_space_check_before_stop(self):
        config = sw.ROOT / "config.json"
        config.write_text(json.dumps({"args": ["Inkling-SQ-10"]}))
        self.profile.update(strata=sw.sys.executable, config=str(config), weights=str(config))
        original_stat = Path.stat
        with patch.object(Path, "stat", autospec=True, side_effect=lambda path, **kwargs: Mock(st_size=11_000_000_000, st_mode=0o100644) if path == config else original_stat(path)), \
                patch.object(sw.shutil, "disk_usage", return_value=Mock(free=1)), \
                patch.object(sw, "stop") as stop, self.assertRaisesRegex(sw.Refused, "reserve"):
            sw.switch("inkling", self.profile)
        stop.assert_not_called()

    def test_lingering_group(self):
        sw.current.side_effect = [self.job, None]
        sw.run.side_effect = None
        sw.run.return_value = Mock(returncode=0)
        with patch.object(sw.os, "getpgid", return_value=42), \
                patch.object(sw, "vacant", return_value=True), \
                patch.object(sw, "group_alive", return_value=True), \
                patch.object(sw.time, "monotonic", side_effect=[0, 1, sw.STOP_WAIT_S + 1]), \
                patch.object(sw.time, "sleep"), self.assertRaises(sw.Refused):
            sw.stop(self.label, self.original)
        self.assertEqual(sw.run.call_count, 1)
        self.assertIn("bootout", sw.run.call_args.args)

    def test_foreign_listener(self):
        sw.owns_port.return_value = False
        with self.assertRaises(sw.Refused):
            self.change("inkling")
        self.assertFalse(self.events)

    def test_download_reserve(self):
        with patch.object(sw.shutil, "disk_usage", return_value=Mock(free=20 * 1024**3)), \
                self.assertRaises(sw.Refused):
            sw.storage_plan(sw.ROOT)

    def test_default_wire_has_no_side_effects(self):
        original = {"id_slot": 2}
        with patch.object(sw, "ROOT", sw.ROOT / "absent"), sw.wire(sw.ENDPOINT, original) as outgoing:
            self.assertIs(outgoing, original)
        self.assertFalse((sw.ROOT / "lock").exists())

    def test_stale_model_in_both_directions(self):
        self.change("inkling")
        self.assertEqual(sw.selected_model(sw.ENDPOINT, "Qwen"), "Inkling")
        with self.assertRaises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, {"model": "Qwen"}):
            self.fail()
        self.change("qwen")
        with self.assertRaises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, {"model": "Inkling"}):
            self.fail()

    def test_retry_after_interrupted_bootout(self):
        self.job = None
        (sw.ROOT / "retiring").write_text("43")
        written = (sw.ROOT / "retiring").stat().st_mtime
        with patch.object(sw, "group_alive", return_value=True):
            for started in (None, written - 60):        # unknown counts as still the old group
                with patch.object(sw, "started_at", return_value=started), self.assertRaises(sw.Refused):
                    self.change("qwen")
                self.assertFalse(self.events)
            self.job = self.label, self.original, 44
            with patch.object(sw, "started_at", return_value=written + 60):
                self.change("qwen")                     # another process got the number since
        self.assertEqual(self.events, [])
        self.assertFalse((sw.ROOT / "retiring").exists())

    def test_the_start_time_is_read_without_the_local_time_zone(self):
        sw.run.side_effect = None
        sw.run.return_value = Mock(returncode=0, stdout="Tue Dec 22 13:37:33 2026\n")
        self.assertEqual(sw.started_at(42), 1797946653)
        self.assertIn("TZ=UTC", sw.run.call_args.args)
        sw.run.return_value = Mock(returncode=1, stdout="")
        self.assertIsNone(sw.started_at(42))

    def test_a_slow_command_is_asked_again(self):
        check = Mock(side_effect=[sw.subprocess.TimeoutExpired("ps", 20), True])
        with patch.object(sw.time, "sleep"):
            sw.wait(check, 5)
        self.assertEqual(check.call_count, 2)

    def test_missing_profile_after_switch(self):
        self.change("inkling")
        (sw.ROOT / "profile.json").unlink()
        with self.assertRaises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, {"model": "Inkling"}):
            self.fail()


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "compare_test", Path(__file__).resolve().parents[2] / "scripts/evaluation/compare_local_backends.py")
        self.bench = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.bench)
        self.left = dict.fromkeys(self.bench.MATCH, 1)
        self.left.update(actual_model="q", errors=[], elapsed_s=1, e2e_success_rate=1,
                         performance={}, fields={}, false_assertion={"total": 0},
                         cases=[{"id": "fiction", "fields": {}}])
        self.right = dict(self.left, actual_model="i")

    def test_pair(self):
        self.assertFalse(self.bench.compare(self.left, self.right)["regressions"])

    def test_mismatched_runs(self):
        for delta in ({"actual_model": "q"}, {"prompt_sha256": "other"},
                      {"cases": [{"id": "different"}]}, {"cases": []}):
            with self.assertRaises(ValueError):
                self.bench.compare(self.left, dict(self.right, **delta))

    def test_case_regressions(self):
        self.right["cases"] = [{"id": "fiction", "error": True, "forbid_counts": {"meds": 1},
                                "fields": {"meds": {"fn": 1, "fp": 1}}}]
        self.assertEqual(len(self.bench.compare(self.left, self.right)["regressions"]), 4)


class RegistryTests(unittest.TestCase):
    def test_only_registered_profile_and_no_command_override(self):
        with TemporaryDirectory() as folder, patch.object(sw, "ROOT", Path(folder)):
            extra = dict(model="approved", config="/c", weights="/w", draft="/d")
            data = dict(qwen="q", inkling="i", profiles={"extra": extra})
            path = sw.ROOT / "profile.json"
            path.write_text(json.dumps(data))
            self.assertEqual(sw.read_profile("extra")["inkling"], "approved")
            with self.assertRaises(sw.Refused):
                sw.read_profile("missing")
            extra["strata"] = "/x"
            path.write_text(json.dumps(data))
            with self.assertRaises(sw.Refused):
                sw.read_profile("extra")
