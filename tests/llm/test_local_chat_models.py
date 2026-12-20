"""Model management uses fake handlers and synthetic host readings only."""
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]


def module(path):
    spec = importlib.util.spec_from_file_location("under_test", ROOT / path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


sw = module("mcs/llm/transport/llm_switch.py")
with patch.dict(sys.modules, llm_switch=sw):
    panel = module("mcs/ops/local_chat/local_chat_models.py")
bench = module("scripts/evaluation/compare_local_backends.py")


class PanelTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.h = Mock(user={"admin": True, "staff_id": "synthetic"})
        self.h.server.tailnet_host = "test"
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
        bench.publish_summary({k: dict(n=10, qwen=row, inkling=row) for k in bench.CORPORA}, self.root)
        data = panel.summary()
        self.assertEqual(data["qwen"]["recall"], 0.8)
        self.assertNotIn("secret", str(data))
        self.assertNotIn("rss", data["inkling"])
