"""U01・U12。合成画面の出力を採点し、実務の比較と混在しないことを確かめる。"""
from collections import Counter
import json
from pathlib import Path
import subprocess
import unittest

from scripts.development import score_rx_entry as scoring

ROOT = Path(__file__).resolve().parents[2]
SHEET = json.loads((ROOT / "evaluation/rx_entry_cases.json").read_text(encoding="utf-8"))


def _run(*args):
    return subprocess.run(["node", str(ROOT / "scripts/development/compare_rx_entry_ui.mjs"), *args],
                          cwd=ROOT, check=True, capture_output=True, text=True, timeout=90).stdout


class RxEntryComparison(unittest.TestCase):
    def test_both_orders_preserve_every_case_without_creating_a_timed_baseline(self):
        rows = [json.loads(line) for line in _run("--jsonl").splitlines()]
        self.assertEqual(len(rows), 56)
        expected = [(name, base) for name, case in SHEET["cases"].items() for base in case["baseline"]]
        self.assertEqual(len(expected), 14)
        for i, (name, base) in enumerate(expected):
            ab_old, ab_new, ba_new, ba_old = rows[i * 4:i * 4 + 4]
            for order, old, new in (("AB", ab_old, ab_new), ("BA", ba_old, ba_new)):
                with self.subTest(case=name, device=base["device"], order=order):
                    for row in (old, new):
                        self.assertEqual((row["case"], row["device"], row["order"]), (name, base["device"], order))
                        self.assertEqual([row["width"], row["height"]], SHEET["conditions"]["devices"][base["device"]])
                        self.assertEqual(row["role"], SHEET["cases"][name]["role"])
                        self.assertEqual(row["incidents"], [])
                    self.assertEqual((old["version"], old["source"], old["browser"]), ("before", "browser", "chrome"))
                    self.assertFalse(base.keys() & set(scoring.TIMES))
                    self.assertEqual(old["timing"], "unmeasured")
                    self.assertTrue(all(old[k] is None for k in scoring.TIMES))
                    self.assertEqual(old["outcome"], "failed" if base["result"].startswith("no_") else "correct")
                    for key in scoring.COUNTS:
                        if key in base:
                            self.assertEqual(old[key], base[key])
                    self.assertEqual((new["version"], new["source"], new["browser"]), ("after", "dom", "none"))
                    self.assertEqual(new["timing"], "measured")
                    self.assertIs(type(new["elapsed_ms"]), int)
                    self.assertGreaterEqual(new["elapsed_ms"], 0)
                    self.assertTrue(all(new[k] is None for k in ("complete_ms", "corrected_ms", "wait_ms")))
                    self.assertEqual((new["outcome"], new["reviews"]), ("correct", 1))
                    self.assertEqual(new["create_requests"], 0 if name in ("I", "J") else 2 if name == "H" else 1)
                    self.assertEqual((new["link_requests"], new["update_requests"]), (int(name == "I"), int(name == "J")))
                    self.assertEqual(new["fallback"], name == "C")
                    if name == "B":
                        self.assertEqual((new["corrected_fields"], new["safety_checks"]), (2, 1))
        report = scoring.report(rows)
        self.assertEqual(len(report["groups"]), 56)
        for group in report["groups"]:
            if group["version"] == "before":
                self.assertEqual(group["correct_ms"]["n"] + group["other_ms"]["n"], 0)
            else:
                self.assertEqual(group["correct_ms"]["n"], 1)
        self.assertEqual(Counter(c["reason"] for c in report["comparisons"]), {"unpaired": 56})
        for comparison in report["comparisons"]:
            for key in ("reduction_pct", "p90_change_ms", "speed_target_met"):
                self.assertIsNone(comparison[key])

    def test_summary_keeps_the_sixty_line_dom_measurement_separate(self):
        summary = json.loads(_run())
        self.assertEqual(summary["baseline_sha"], SHEET["baseline_sha"])
        self.assertEqual((summary["baseline_source"], summary["source"]), ("browser", "dom"))
        self.assertEqual(summary["orders"], ["AB", "BA"])
        self.assertEqual((summary["total_observations"], summary["paired_trials"]), (56, 0))
        self.assertEqual((summary["baseline_records"], summary["dom_runs"]), (14, 28))
        self.assertIsNone(summary["device_trials"])
        self.assertIsNone(summary["field_trials"])
        self.assertIsNone(summary["speed_target_met"])
        self.assertEqual(summary["safety_stop_count"], 0)
        self.assertEqual(len(summary["cases"]), 14)
        for item in summary["cases"]:
            self.assertIsNone(item["before_elapsed_ms"])
            self.assertGreaterEqual(item["after_elapsed_ms"], 0)
        sixty = summary["sixty_drug_response"]
        self.assertEqual((sixty["rows"], sixty["rps"], sixty["search_hits"]), (60, 30, 1))
        self.assertTrue(0 < sixty["review_jump_buttons"] <= 10)
        self.assertGreater(sixty["review_pages"], 1)
        for name in ("load_ms", "single_edit_ms", "search_ms", "collect_ms"):
            self.assertGreaterEqual(sixty[name], 0)

    def test_estimates_and_missing_times_preserve_outcomes_and_safety_stops(self):
        # Values supplied to the scorer are synthetic inputs, never generated by the comparison.
        row = dict(scoring.template("B"), source="field", role="clerk", device="desktop", browser="chrome",
                   width=1440, height=900, input="mouse", phase="first", order="AB", version="before",
                   outcome="correct", matched_after=0, retakes=0)
        estimate = dict(row, timing="estimated", complete_ms=100, corrected_ms=200, wait_ms=50, elapsed_ms=300)
        wrong = dict(estimate, outcome="wrong", reason="mistake", incidents=["wrong_strength", "duplicate"])
        report = scoring.report([estimate, wrong, dict(row, timing="unmeasured"), dict(row, version="after")])
        before = next(g for g in report["groups"] if g["version"] == "before")
        self.assertEqual(before["timing"], {"estimated": 2, "unmeasured": 1})
        self.assertEqual((before["started"], before["correct_rate"]), (3, 2 / 3))
        self.assertEqual(before["incidents"], {"wrong_strength": 1, "duplicate": 1})
        for stats in (before["correct_ms"], before["other_ms"], before["workload"]["wait_ms"],
                      before["workload"]["corrected_ms"], before["qr"]["complete_ms"]):
            self.assertEqual(stats["n"], 0)
            self.assertIsNone(stats["median"])
            self.assertIsNone(stats["p90"])
        for trial in before["trials"]:
            self.assertTrue(all(trial[k] is None for k in scoring.TIMES))
        comparison, = report["comparisons"]
        self.assertTrue(comparison["safety_stop"])
        self.assertEqual(comparison["reason"], "unmeasured")
        self.assertIsNone(comparison["speed_target_met"])
        self.assertEqual(estimate["elapsed_ms"], 300)
        for bad in (dict(row, timing="measured"), dict(estimate, timing="unmeasured"), dict(row, timing="free text")):
            with self.assertRaisesRegex(ValueError, "^invalid observation 1$"):
                scoring.report([bad])

    def test_only_measured_staff_attempts_can_meet_the_target_in_either_order(self):
        legacy = dict(scoring.template("D"), role="clerk", device="desktop", browser="chrome", width=1440,
                      height=900, input="keyboard", phase="first", outcome="correct")
        del legacy["timing"]
        for key in scoring.ADDED_COUNTS:
            del legacy[key]
        rows = [dict(legacy, source=source, order=order, version=version, elapsed_ms=elapsed)
                for source in ("field", "device", "browser", "prototype", "dom") for order in ("AB", "BA")
                for version, elapsed in (("before", 50000), ("after", 40000)) for _ in range(10)]
        report = scoring.report(rows)
        self.assertEqual(len(report["comparisons"]), 10)
        for comparison in report["comparisons"]:
            if comparison["source"] == "field":
                self.assertEqual(comparison["reduction_pct"], 20)
                self.assertIs(comparison["speed_target_met"], True)
            else:
                self.assertEqual(comparison["reason"], "not_field")
                self.assertIsNone(comparison["reduction_pct"])
                self.assertIsNone(comparison["speed_target_met"])
        field = [r for r in rows if r["source"] == "field" and r["order"] == "AB"]
        for problem in ("wrong_patient", "duplicate"):
            comparison, = scoring.report([*field, dict(field[-1], outcome="wrong", reason="mistake",
                                                       incidents=[problem])])["comparisons"]
            self.assertEqual(comparison["reason"], "safety_stop")
            self.assertIs(comparison["speed_target_met"], False)
        comparison, = scoring.report([*field, dict(field[-1], timing="estimated")])["comparisons"]
        self.assertEqual(comparison["reason"], "unmeasured")
        self.assertIsNone(comparison["reduction_pct"])
        self.assertIsNone(comparison["speed_target_met"])
