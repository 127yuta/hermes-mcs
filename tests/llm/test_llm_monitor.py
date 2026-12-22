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

    def test_wire_calls_only_monitor_switch_endpoint(self):
        import llm_switch as sw
        import local_llm

        (self.home / "profile.json").touch()
        body = {"model": "i", "messages": []}
        other = "http://127.0.0.1:9090/v1/chat/completions"
        calls = []
        ok = (200, {}, b'{"choices":[{"finish_reason":"stop"}]}')
        with (patch.dict(os.environ, MCS_SYNTHETIC_EVALUATION="0"),
              patch.object(sw, "ROOT", self.home),
              patch.object(sw, "read_profile", return_value=dict(self.settings, monitor=True)),
              patch.object(local_llm, "_emit_call_record") as emit,
              patch.object(local_llm.bounded_http, "bounded_http_request",
                           side_effect=[ok, TimeoutError(), ok, TimeoutError()] * 2)):
            for endpoint in (other, sw.ENDPOINT, other, sw.ENDPOINT.replace("127.0.0.1", "localhost")):
                local_llm.bounded_request(endpoint, "POST", body, 1)
                with self.assertRaises(TimeoutError):
                    local_llm.bounded_request(endpoint, "POST", body, 1)
                calls.append(sum(row[2] for row in mon._read("calls")))
            self.assertEqual(calls, [0, 2, 2, 4])
            self.assertEqual(emit.call_count, 8)
            self.assertNotIn("http://", repr(emit.call_args_list))
        rows = mon._read("calls")
        self.assertEqual(sum(row[2] for row in rows), 4)
        self.assertEqual(sum(row[3] for row in rows), 2)

    def test_tenant_isolation(self):
        self.add(self.now)
        self.assertTrue(mon.owner(self.settings))
        self.assertNotIn(b"do-not-store", (self.home / "data/llm-monitor/calls.json").read_bytes())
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

    def test_eta_requires_recent_observation_and_report(self):
        now = self.now
        with mon.edit("samples", 0) as rows:
            rows.append([now, 2, 0, 0, now - 601, "qwen"])
        data = mon.snapshot("qwen", now)
        self.assertIsNone(data["eta"])
        self.assertEqual(data["flags"], ["pressure"])
        self.assertEqual(mon.eta([[now, 1, 0, 0, now - 600, "qwen"]], now), 0)
        self.assertIsNone(mon.eta([[now - 601, 1, 0, 0, now - 601, "qwen"]], now))

    def test_eta_legacy_samples_and_hour_boundary(self):
        now = self.now
        rows = [[now - age, 1, 0, n, now - age, "qwen"]
                for age, n in ((3500, 12), (300, 10), (0, 8))]
        rows[0][4] = now - 3600
        self.assertEqual(mon.eta(rows), 7200)
        rows[0][4] -= 1
        self.assertIsNone(mon.eta(rows))

    def test_eta_excludes_reports_from_before_switch(self):
        for old, source in ((-1000, -1000), (-1000, -901), (-900, -900)):
            with self.subTest(old=old, source=source):
                rows = [[self.now + age, 1, 0, n, self.now + report, model]
                        for age, n, report, model in (
                            (old, 20, old, "qwen"), (-900, 20, source, "strata"),
                            (-600, 12, -599.5, "strata"), (-300, 10, -299.5, "strata"),
                            (0, 8, .5, "strata"))]
                self.assertIsNone(mon.eta(rows[:-1]))
                self.assertEqual(mon.eta(rows), 1200)

    def test_quality_per_preset(self):
        row = dict(n=112, errors=0, forbidden=0, recall=.9, precision=.8, p95=82)
        mon.quality(dict(self.settings, preset="extra"), dict(qwen=row, inkling=row, recorded=self.now))
        self.assertEqual({r[1] for r in mon.snapshot("qwen", self.now)["scores"]}, {"qwen", "extra"})

    def test_comparisons_have_their_own_file_with_a_limit_in_number_and_days(self):
        now = int(mon.time.time())

        def add(run, recorded):
            mon.comparison(dict(run=run, recorded=recorded, models=[]))
        (self.home / "data/llm-monitor").mkdir(mode=0o700)
        with mon.edit("comparisons", 0) as rows:
            rows.append([now - 91 * mon.DAY, "expired", {"run": "expired"}])
        self.assertEqual(mon.comparisons(), [])
        for index in range(mon.COMPARISONS + 2):
            add(f"run-{index}", now - 1000 + index)
        add("run-9", now)
        add("late", now - 500)
        rows = mon._read("comparisons")
        self.assertEqual((len(rows), rows[-1][1]), (mon.COMPARISONS, "late"))
        self.assertEqual(sum(row[1] == "run-9" for row in rows), 1)
        self.assertEqual(rows, sorted(rows))
        self.assertEqual(mon.comparisons()[0]["run"], "late")
        self.assertEqual((mon._read("quality"), mon.snapshot("qwen")["scores"]), ([], []))
        path = self.home / "data/llm-monitor/comparisons.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_write_that_ends_early_keeps_the_earlier_comparisons(self):
        mon.comparison(dict(run="kept", recorded=int(mon.time.time())))
        with patch.object(Path, "replace", side_effect=OSError("full")), self.assertRaises(OSError):
            mon.comparison(dict(run="lost", recorded=int(mon.time.time())))
        self.assertEqual([row["run"] for row in mon.comparisons()], ["kept"])
