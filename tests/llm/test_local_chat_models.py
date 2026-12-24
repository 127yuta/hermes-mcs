"""Model management uses fake handlers and synthetic host readings only."""
import importlib.util
from contextlib import nullcontext
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import pytest

import llm_switch as sw
import local_chat_models as panel
from fake_launchd import FakeMac

ROOT = Path(__file__).resolve().parents[2]


SPEC = importlib.util.spec_from_file_location("under_test", ROOT / "scripts/evaluation/compare_local_backends.py")
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)


class PanelTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.h = Mock(user={"admin": True, "staff_id": "synthetic"})
        self.h.server.tailnet_host = "test"
        self.h.server.allowed = None
        self.h.server.homecare = "/synthetic/homecare.db"
        self.h.server.access_log_dir = self.root / "data"
        scope = patch.object(panel, "tenant", return_value=True)
        scope.start()
        self.addCleanup(scope.stop)
        self.h.server.read_only = False
        self.h._csrf_ok.return_value = True
        self.body = {"target": "inkling", "confirm": True}
        for ctx in (patch.object(sw, "ROOT", self.root), patch.object(panel.sys, "platform", "darwin"),
                    patch.object(panel, "_JOB", {"state": "idle"})):
            ctx.start()
            self.addCleanup(ctx.stop)
        (self.root / "profile.json").write_text('{"web_switch":true}')

    def test_non_admin(self):
        self.h.user["admin"] = False
        panel.status(self.h)
        panel.change(self.h, self.body)
        self.assertEqual(self.h._send.call_count, 2)
        self.h._send.assert_called_with(403)

    def test_progress_checks_viewer_and_audit_before_the_snapshot(self):
        self.h.user["admin"] = False
        panel.progress(self.h, {})
        self.h._send.assert_called_once_with(403)
        self.h.user["admin"] = True
        with patch.object(panel, "viewer", return_value=False):
            panel.progress(self.h, {})
        self.h._send.assert_called_with(403)
        self.h.server.allowed = frozenset({1})
        panel.progress(self.h, {})
        self.h._send.assert_called_with(403)
        self.h.server.allowed = None
        self.h._audit.return_value = False
        panel.progress(self.h, {})
        self.h._send.assert_called_with(503)
        self.h._audit.return_value = True
        panel.progress(self.h, {"patient": ["1"]})
        self.h._error.assert_called_once_with(400, "bad_request")
        self.h._view.assert_not_called()
        self.h._json.assert_not_called()

    def test_progress_is_read_only_and_does_not_probe_the_model(self):
        view = object()
        data = {"patients": None, "work": None, "snapshot_at": 50}
        self.h._view.return_value = nullcontext(view)
        with patch("local_ai_progress.report", return_value=data) as report, patch.object(sw, "verified_backend") as probe:
            panel.progress(self.h, {})
        self.assertIs(report.call_args.args[0], view)
        self.h._audit.assert_called_once_with("view", "system_status", outcome="ok")
        self.h._json.assert_called_once_with(200, data)
        probe.assert_not_called()
        self.h._view.side_effect = ValueError("synthetic snapshot contents")
        panel.progress(self.h, {})
        self.h._error.assert_called_once_with(503, "snapshot_unavailable")

    def test_a_patient_scoped_or_readonly_or_ledgerless_launch_never_passes(self):
        self.h.server.allowed = frozenset({101})
        self.assertFalse(panel.allowed(self.h))
        self.h.server.allowed = None
        self.h.server.read_only = True
        self.assertFalse(panel.allowed(self.h))
        self.h.server.read_only = False
        # The ledger-less viewer is a viewing credential: it must not administer the host,
        # in the local workspace either.
        self.h.server.tailnet_host = None
        self.h.server.homecare = None
        self.h.user = None
        self.assertFalse(panel.allowed(self.h))

    def test_the_local_workspace_authenticates_by_the_holding_token(self):
        # The local workspace resolves no session user at all: the holding token is the credential,
        # same as office settings, and the acting staff's administrator bar is the screen's concern.
        self.h.server.tailnet_host = None
        self.h.user = None
        self.assertTrue(panel.allowed(self.h))

    def test_a_missing_session_never_passes_in_the_resident_workspace(self):
        self.h.user = None
        self.assertFalse(panel.allowed(self.h))

    def test_readonly(self):
        self.h.server.read_only = True
        panel.change(self.h, self.body)
        self.h._send.assert_called_once_with(403)

    def test_csrf(self):
        self.h._csrf_ok.return_value = False
        panel.change(self.h, self.body)
        self.h._send.assert_called_once_with(403)

    def test_opt_in(self):
        (self.root / "profile.json").write_text('{}')
        panel.change(self.h, self.body)
        self.h._send.assert_called_once_with(403)

    def test_the_way_back_needs_no_permission_to_switch(self):
        record = self.root / "restore.json"
        for settings in ('{"web_switch":false}', '{'):
            (self.root / "profile.json").write_text(settings)
            record.write_text("{}")
            with self.subTest(settings=settings), patch.object(panel, "_JOB", {"state": "idle"}), \
                    patch.object(panel.threading, "Thread") as thread:
                self.h._json.reset_mock()
                panel.change(self.h, {"target": "recover", "confirm": True})
                self.h._json.assert_called_once_with(202, {"ok": True})
                thread.assert_called_once()
                record.unlink()
                panel.change(self.h, dict(self.body, target="qwen"))       # nothing else gets through
                self.h._send.assert_called_with(403)
                thread.assert_called_once()

    def test_the_way_back_belongs_to_the_office_in_the_record(self):
        (self.root / "restore.json").write_text(json.dumps({"tenant_home": "/synthetic/other"}))
        with patch.object(panel, "tenant", side_effect=lambda _server, settings: "tenant_home" not in settings), \
                patch.object(panel.threading, "Thread") as thread:
            panel.change(self.h, {"target": "recover", "confirm": True})
        self.h._send.assert_called_once_with(403)
        thread.assert_not_called()

    def test_unconfirmed_or_unknown(self):
        for body in ({"target": "qwen"}, dict(self.body, target="unknown"), dict(self.body, confirm=1)):
            panel.change(self.h, body)
            self.h._send.assert_called_with(400)

    def test_double_submit(self):
        with patch.object(panel.threading, "Thread") as thread:
            panel.change(self.h, self.body)
            self.h._json.assert_called_once_with(202, {"ok": True})
            panel.change(self.h, self.body)
            self.h._json.assert_called_with(409, {"error": "busy"})
            thread.assert_called_once()

    def test_confirmed_preset_survives_queue_and_rejects_changed_selection(self):
        entry = dict(model="S", config="c", weights="w", draft="d")
        (self.root / "profile.json").write_text(json.dumps(dict(web_switch=True, profiles={"strata": entry})))
        selected = self.root / "preset"
        selected.write_text("strata")
        with patch.object(panel.threading, "Thread") as thread:
            panel.change(self.h, dict(self.body, preset="strata"))
            args = thread.call_args.kwargs["args"]
            self.assertEqual(args[-1], "strata")
        selected.write_text("inkling")
        with patch.object(sw, "switch") as switch:
            panel.worker(*args)
            switch.assert_not_called()
            self.assertEqual(panel._JOB["state"], "stale")

    def test_status_keeps_monitor_for_processing_model(self):
        monitor = Mock()
        settings = dict(qwen="Q", inkling="S", preset="strata", monitor=True)
        with patch.dict(sys.modules, llm_monitor=monitor), patch.object(panel, "profile", return_value=settings), \
                patch.object(panel, "host_metrics", return_value={}), \
                patch.object(sw, "verified_backend", return_value="S") as verify:
            panel.status(self.h)
        verify.assert_called_once_with(require_idle=False)
        monitor.snapshot.assert_called_once_with("strata")
        self.assertEqual(self.h._json.call_args.args[1]["active"], "inkling")

    def test_status_names_the_configured_models_without_their_folders(self):
        settings = dict(qwen="/Users/synthetic/models/Qwen3.8-27B.gguf", inkling="Inkling-2-Mini", weights="/private/w")
        with patch.object(panel, "profile", return_value=settings), \
                patch.object(panel, "host_metrics", return_value={}), \
                patch.object(sw, "verified_backend", side_effect=sw.Refused("synthetic")):
            panel.status(self.h)
        data = self.h._json.call_args.args[1]
        self.assertEqual(data["models"], {"qwen": "Qwen3.8-27B", "inkling": "Inkling-2-Mini"})
        self.assertNotIn("/private", json.dumps(data))
        self.assertEqual(panel.model_names({"qwen": 9}), {})

    def test_audit(self):
        with patch.object(sw, "switch") as switch:
            panel.worker("qwen", "test")
            switch.assert_called_once()
        self.assertEqual(json.loads((self.root / "switch.jsonl").read_text())["state"], "ready")

    def test_metrics(self):
        with patch.object(panel, "system_value", side_effect=[
                "17179869184", "page size of 16384 bytes\nPages free: 100.", "used = 2.5M"]), \
                patch.object(panel.shutil, "disk_usage", return_value=Mock(free=8)):
            data = panel.host_metrics({})
            self.assertEqual(data, dict(ram=17179869184, free=1638400, swap=2621440, disk=8))

    def test_summary(self):
        row = dict(errors=1, forbidden=0, fields={"meds": dict(tp=8, fn=2, fp=0)},
                   latency={"p50_s": 1, "p95_s": 3}, private="secret")
        profile = dict(qwen="Q", inkling="S", preset="strata")
        results = {k: dict(n=10, qwen=dict(row, model="Q", preset="strata"),
                           inkling=dict(row, model="S", preset="strata")) for k in bench.CORPORA}
        bench.publish_summary(results, self.root, profile)
        self.assertEqual(panel.summary(dict(profile, inkling="other")), {})
        self.assertEqual(panel.summary(dict(profile, preset="other")), {})
        data = panel.summary(profile)
        self.assertEqual(data["qwen"]["recall"], 0.8)
        self.assertNotIn("secret", str(data))
        self.assertNotIn("rss", data["inkling"])


class RoundTripTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patches = pytest.MonkeyPatch()
        self.addCleanup(patches.undo)
        self.mac = FakeMac(Path(tmp.name).resolve() / "mac", patches)
        self.mac.run_original("q")
        self.root, self.settings = self.mac.root, self.mac.profile
        self.directory = Path(tmp.name) / "run"
        self.directory.mkdir()
        self.names = {"qwen": "Q", "inkling": "a"}
        self.models = {"qwen": "Q", "inkling": "Model-A"}
        self.calls = []
        self.failure = None
        self.published = []

        def measure(directory, key, progress, profile):
            self.assertEqual({name: profile[name] for name in self.models}, self.models)
            self.assertEqual(self.mac.loaded, self.names[key])
            self.assertEqual(sw.evaluation_owner.get().model, self.models[key])
            self.calls.append(key)
            if self.failure == "cancel":
                (directory / "cancel").touch()
            progress(bench.CORPORA[0], 1, 73)
            if self.failure == key:
                raise ValueError("failed measure")
            row = dict.fromkeys(bench.MATCH, 1)
            row.update(actual_model=self.models[key], errors=[], e2e_success_rate=1,
                       elapsed_s=2, performance={}, fields={}, false_assertion={"total": 0},
                       cases=[{"id": "fixture", "fields": {}}])
            (directory / (key + ".json")).write_text(json.dumps(dict.fromkeys(bench.CORPORA, row)))

        for ctx in (patch.object(sw, "preflight"), patch.object(sw, "switch"),
                    patch.object(bench, "measure", side_effect=measure),
                    patch.object(bench, "publish_summary",
                                 side_effect=lambda *_: self.published.append(self.mac.loaded))):
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_auto_rechecks_confirmed_profile_before_touching_backend(self):
        with self.assertRaises(bench.ChangedPreset):
            bench.supervised(sw, self.directory, "auto", expected_preset="strata")
        self.assertEqual(self.calls, [])
        self.assertFalse((self.root / "restore.json").exists())

    def test_either_origin(self):
        for original in ("qwen", "inkling"):
            self.mac.job, self.mac.groups = None, {}
            self.mac.run_original(self.names[original].lower())
            self.calls.clear()
            bench.supervised(sw, self.directory, "auto")
            self.assertEqual(self.calls[0], original)
            self.assertEqual(set(self.calls), {"qwen", "inkling"})
            self.assertEqual(self.published[-1], self.names[original])
            self.assertFalse((self.root / "restore.json").exists())
            self.assertFalse(sw.evaluation_owner.get())

    def test_second_failure(self):
        self.failure = "inkling"
        with self.assertRaises(ValueError):
            bench.supervised(sw, self.directory, "auto")
        self.assertEqual(self.mac.loaded, "Q")
        self.assertFalse(self.published)

    def test_cancel(self):
        self.failure = "cancel"
        with self.assertRaises(bench.Cancelled):
            bench.supervised(sw, self.directory, "auto")
        self.assertEqual(self.calls, ["qwen"])
        self.assertFalse(self.published)
        self.assertFalse((self.root / "restore.json").exists())

    def test_recover(self):
        self.mac.on_sleep = lambda: self.mac.loaded == "a" and self.mac.never_ready.add("Q")
        with self.assertRaises(sw.Refused):
            bench.supervised(sw, self.directory, "auto")
        self.assertTrue((self.root / "restore.json").exists())
        self.assertFalse(self.published)
        with self.assertRaises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, {"model": "Q"}):
            self.fail()
        self.mac.on_sleep = lambda: None
        self.mac.never_ready.clear()
        self.settings["web_switch"] = False         # taking the permission away must not close the way back
        self.mac.save()
        bench.supervised(sw, self.directory, "recover")
        self.assertEqual(self.mac.loaded, "Q")
        self.assertFalse((self.root / "restore.json").exists())

    def test_the_screen_recovers_with_the_terminal_command_and_keeps_its_reason(self):
        record = self.root / "restore.json"
        for stderr, left, state, reason in (
                (b"", False, "ready", None),
                ("llm_start_failed: 合成".encode(), True, "recovery", "llm_start_failed"),
                (b"llm_operation_busy: x", True, "recovery", "llm_operation_busy"),
                (b"Traceback /private/path: x", True, "recovery", None)):
            record.write_text("{}")

            def run(args, *, left=left, **_kwargs):
                self.assertEqual(args[1:], [str(ROOT / "mcs/llm/transport/llm_switch.py"), "recover"])
                left or record.unlink()
                return Mock(returncode=int(left), stderr=self.message)
            self.message = stderr
            with self.subTest(stderr=stderr), patch.object(panel, "_JOB", {"target": "recover"}) as job, \
                    patch.object(panel.subprocess, "run", side_effect=run):
                panel.worker("recover", "test")
                self.assertEqual((job["state"], job.get("reason")), (state, reason))

    def test_no_admission_when_disabled(self):
        self.settings["web_benchmark"] = False
        self.mac.save()
        with self.assertRaises(sw.Refused):
            bench.supervised(sw, self.directory, "auto")
        self.assertFalse(self.calls)

    def test_cancel_requires_same_running_id(self):
        h = Mock(user={"admin": True, "staff_id": "synthetic"})
        h.server.read_only = False
        h.server.tailnet_host = "test"
        h.server.allowed = None
        scope = patch.object(panel, "tenant", return_value=True)
        scope.start()
        self.addCleanup(scope.stop)
        h._csrf_ok.return_value = True
        job = dict(state="running", target="auto", id="current")
        with patch.object(panel.sys, "platform", "darwin"), patch.object(panel, "_RUN", self.root), \
                patch.object(panel, "_JOB", job):
            panel.change(h, {"cancel": "old"})
            h._json.assert_called_with(409, {"error": "stale"})
            self.assertFalse((self.root / "cancel").exists())
            panel.change(h, {"cancel": "current"})
            self.assertTrue((self.root / "cancel").exists())

    def test_history_excludes_identity(self):
        row = dict(target="auto", actor="private", state="ready", finished=100)
        (self.root / "switch.jsonl").write_text((json.dumps(row) + "\n") * 8)
        recent = panel.recent_operations()
        self.assertEqual(len(recent), 5)
        self.assertNotIn("private", str(recent))

    def test_precheck_never_switches(self):
        with patch.object(panel, "_JOB", {"target": "check"}):
            panel.worker("check", "test")
            sw.preflight.assert_called_once()
            sw.switch.assert_not_called()

    def test_a_refused_operation_is_put_off_with_its_reason(self):
        for target in ("qwen", "inkling", "check", "profile"):
            with self.subTest(target=target), patch.object(panel, "_JOB", {"target": target}) as job:
                fd = panel.llm_operation.hold(self.root)
                try:
                    panel.worker(target, "test", "inkling")
                finally:
                    panel.os.close(fd)
                self.assertEqual((job["state"], job["reason"]), ("busy", "llm_operation_busy"))
        sw.switch.assert_not_called()

    def test_an_unfinished_update_stops_leaving_qwen_but_not_returning(self):
        refused = panel.llm_operation.OperationRefused("llm_update_pending")
        with patch.object(panel.llm_operation, "require_no_update", side_effect=refused):
            for target, state in (("inkling", "busy"), ("qwen", "ready")):
                with self.subTest(target=target), patch.object(panel, "_JOB", {"target": target}) as job:
                    panel.worker(target, "test", "a")
                    self.assertEqual(job["state"], state)
        sw.switch.assert_called_once()
        self.assertEqual(sw.switch.call_args.args[0], "qwen")

    def test_a_comparison_that_did_not_start_tells_its_reason(self):
        def refuse(args, **_kwargs):
            (Path(args[3]) / "refused.json").write_text(json.dumps({"code": self.code}))
            return Mock(returncode=22)
        for self.code, shown in (("llm_ocr_running", "llm_ocr_running"),
                                 ("llm_requests_active", "llm_requests_active"),
                                 ("/private/path", "llm_operation_unverifiable")):
            with self.subTest(code=self.code), patch.object(panel, "_JOB", {"target": "auto"}) as job, \
                    patch.object(panel.subprocess, "run", side_effect=refuse):
                panel.worker("auto", "test")
                self.assertEqual((job["state"], job["reason"]), ("busy", shown))

    def test_unconfigured_diagnostics_accept_string_paths(self):
        with patch("os.path.exists", lambda path: not path.endswith(".plist")):
            self.assertEqual(sw.selected_model(sw.ENDPOINT, "Q"), "Q")

    def test_storage_limit_restores_without_publishing(self):
        with patch.object(bench.shutil, "disk_usage", return_value=Mock(free=1)), self.assertRaises(sw.Refused):
            bench.supervised(sw, self.directory, "auto")
        self.assertEqual(self.mac.loaded, "Q")
        self.assertFalse((self.root / "restore.json").exists())
        self.assertFalse(self.published)
