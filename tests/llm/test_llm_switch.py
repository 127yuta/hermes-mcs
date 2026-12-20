"""Synthetic switch tests. Never invoke a host service or real HTTP endpoint."""
import importlib.util
import json
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location(
    "switch_under_test", Path(__file__).resolve().parents[2] / "mcs/llm/transport/llm_switch.py")
sw = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sw)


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

        def stop(label, path):
            self.assertEqual(self.job[:2], (label, path))
            self.events.append("stop")
            self.job = None

        with patch.object(sw, "preflight", return_value=["strata"]), patch.object(
                sw, "stop", stop), patch.object(sw, "start", start), sw.guard(sw.ROOT / "lock"):
            sw.switch(target, self.profile)

    def test_round_trip_and_idempotence(self):
        self.change("inkling")
        self.change("inkling")
        self.change("qwen")
        self.assertEqual(self.events, ["stop", "start Inkling", "stop", "start Qwen"])
        self.assertEqual(self.original.read_bytes(), self.before)
        self.assertFalse((sw.ROOT / "active").exists())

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

    def test_request_and_switch_lock(self):
        self.change("inkling")
        body = {"id_slot": 2, "model": "Qwen", "response_format": {"type": "json_object"}}
        with sw.wire(sw.ENDPOINT, body) as out:
            self.assertNotIn("id_slot", out)
            self.assertEqual(out["model"], "Inkling")
            self.assertEqual(out["response_format"], body["response_format"])
            with self.assertRaises(sw.SwitchBusy):
                self.change("qwen")
            with self.assertRaises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, body):
                self.fail()
        self.assertEqual(body["id_slot"], 2)

    def test_stale_login_marker(self):
        self.change("inkling")
        self.job = self.label, self.original, 46
        with sw.wire(sw.ENDPOINT, {"model": "Qwen"}) as body:
            self.assertEqual(body, {"model": "Qwen"})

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
        with patch.object(Path, "stat", return_value=Mock(st_size=11_000_000_000, st_mode=0o100644)), \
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
                patch.object(sw.time, "monotonic", side_effect=[0, 1, 46]), \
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
