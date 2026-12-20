"""Synthetic tenant isolation, bounded aggregates, alerts and net-drain estimates."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "monitor_under_test", Path(__file__).resolve().parents[2] / "mcs/llm/transport/llm_monitor.py")
mon = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mon)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / "data").mkdir()
        ctx = patch.dict(os.environ, MCS_ROOT=temp.name)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.settings = dict(tenant_home=temp.name, qwen="q", inkling="i")
        self.now = 1800000000

    def add(self, at, model="i", tokens=100, status=200):
        mon.record(self.settings, model, dict(ts=at, predicted_n=tokens, predicted_ms=1000,
                   seconds=1, status=status, finish_reason="stop", prompt="do-not-store"))

    def test_tenant_isolation(self):
        self.add(self.now)
        self.assertTrue(mon.owner(self.settings))
        self.assertNotIn(b"do-not-store", (self.home / "data/llm-monitor/metrics.sqlite3").read_bytes())
        other = self.home / "other"
        (other / "data").mkdir(parents=True)
        with patch.dict(os.environ, MCS_ROOT=str(other)):
            self.assertFalse(mon.owner(self.settings))
            self.assertFalse(mon.snapshot("inkling", self.now)["series"])

    def test_thresholds_and_baseline(self):
        for _ in range(30):
            self.add(self.now - 7200)
        for _ in range(9):
            self.add(self.now, tokens=50)
        self.assertFalse(mon.snapshot("inkling", self.now)["suggest"])
        self.add(self.now, status=503)
        data = mon.snapshot("inkling", self.now)
        self.assertEqual(data["flags"], ["errors", "speed"])
        self.assertTrue(data["suggest"])
        self.assertFalse(mon.snapshot("qwen", self.now)["suggest"])

    def test_eta_pressure_and_swap(self):
        for i in range(3):
            at = self.now - 1200 + i * 600
            mon.sample(at, 2, i * 1024**3, dict(status="ok", recorded_at=at, queues={
                "semantic_jobs": {"pending": 12 - 2 * i}, "extract_qc_jobs": {"pending": 2}}), "inkling")
        data = mon.snapshot("inkling", self.now)
        self.assertEqual(data["eta"], 3000)
        self.assertEqual(data["flags"], ["pressure", "swap"])
        self.assertIsNone(mon.snapshot("qwen", self.now)["eta"])
        self.assertIsNone(mon.snapshot("inkling", self.now + 601)["eta"])

    def test_no_estimate_when_queue_grows_or_repeats(self):
        for counts in ((1, 2, 3), (5, 5, 5)):
            self.assertIsNone(mon.eta([(i, None, None, n, i*600, "qwen") for i, n in enumerate(counts, 1)]))

    def test_quality_per_preset(self):
        row = dict(n=112, errors=0, forbidden=0, recall=.9, precision=.8, p95=82)
        mon.quality(dict(self.settings, preset="extra"), dict(qwen=row, inkling=row, recorded=self.now))
        self.assertEqual({r[1] for r in mon.snapshot("qwen", self.now)["scores"]}, {"qwen", "extra"})
