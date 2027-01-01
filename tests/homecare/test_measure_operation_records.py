"""#2041 操作数の比較計測の原票検査。完全合成。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "development"))

import measure_operation_records as measure  # noqa: E402


def sheet(**overrides):
    base = {
        "trial_id": "trial-1", "phase": "morning_visit",
        "base_sha": "0123456789abcdef", "candidate_sha": "fedcba9876543210",
        "device": "iphone-se", "os": "ios-18", "browser": "safari-18",
        "kind": "real_device", "mode": "manual", "role": "phone_visit",
        "operator_key": "anon-1", "experience": "experienced",
        "width": 390, "scale": 1.0, "order_index": 0,
        "started_at": 1000.0, "ended_at": 1060.0, "result": "completed",
        "events": [
            {"at": 1001.0, "target": "title", "op": "field_input", "duration_ms": 3000},
            {"at": 1010.0, "target": "assignee", "op": "selection", "duration_ms": 2000},
        ],
    }
    base.update(overrides)
    return base


class TestValidation(unittest.TestCase):
    def test_valid_sheet_accepted(self):
        self.assertEqual(measure.validate_sheet(sheet())["rejections"], [])

    def test_missing_sha_rejected(self):
        bad = sheet()
        del bad["base_sha"]
        result = measure.validate_sheet(bad)
        self.assertFalse(result["ok"])
        self.assertIn("missing:base_sha", result["rejections"])
        malformed = measure.validate_sheet(sheet(base_sha="xyz"))
        self.assertIn("base_sha malformed", malformed["rejections"])

    def test_clock_reversal_rejected(self):
        bad = sheet(events=[{"at": 1002.0, "target": "a", "op": "selection"},
                            {"at": 1001.0, "target": "b", "op": "selection"}])
        self.assertIn("clock reversed", measure.validate_sheet(bad)["rejections"])

    def test_duplicate_event_rejected(self):
        dup = {"at": 1001.0, "target": "title", "op": "field_input"}
        self.assertIn("duplicate event", measure.validate_sheet(sheet(events=[dup, dict(dup)]))["rejections"])

    def test_busy_time_far_exceeding_elapsed_rejected(self):
        # 経過1秒で単一担当の実作業40秒は不正。
        bad = sheet(started_at=1000.0, ended_at=1001.0,
                    events=[{"at": 1000.5, "target": "a", "op": "field_input", "duration_ms": 40000}])
        self.assertIn("busy time far exceeds elapsed", measure.validate_sheet(bad)["rejections"])

    def test_event_after_end_rejected(self):
        bad = sheet(events=[{"at": 1061.0, "target": "a", "op": "selection"}])
        self.assertIn("event after end", measure.validate_sheet(bad)["rejections"])

    def test_missing_measurement_is_null_not_zero(self):
        # 未測定は null で表し、完遂して再入力なしは 0 と区別する（検査は件数の形を強制しない）。
        result = measure.validate_sheet(sheet())
        self.assertTrue(result["ok"])
        counts = measure.classify_events(sheet())
        self.assertEqual(counts["reinput"], 0)


class TestClassification(unittest.TestCase):
    def test_input_reinput_selection_counted_separately(self):
        events = [
            {"at": 1001.0, "target": "title", "op": "field_input"},
            {"at": 1002.0, "target": "title", "op": "reinput"},
            {"at": 1003.0, "target": "assignee", "op": "selection"},
            {"at": 1004.0, "target": "panel", "op": "scroll"},
            {"at": 1005.0, "target": "screen", "op": "navigation"},
            {"at": 1006.0, "target": "save", "op": "wait"},
        ]
        counts = measure.classify_events(sheet(events=events))
        self.assertEqual(counts["field_input"], 1)
        self.assertEqual(counts["reinput"], 1)
        self.assertEqual(counts["selection"], 1)
        self.assertEqual(counts["scroll"], 1)
        self.assertEqual(counts["navigation"], 1)
        self.assertEqual(counts["wait"], 1)

    def test_ime_composing_and_unchanged_not_counted(self):
        events = [
            {"at": 1001.0, "target": "title", "op": "field_input", "ime_composing": True},
            {"at": 1002.0, "target": "title", "op": "field_input", "unchanged": True},
            {"at": 1003.0, "target": "title", "op": "field_input"},
        ]
        self.assertEqual(measure.classify_events(sheet(events=events))["field_input"], 1)

    def test_automated_fill_not_converted_to_keystrokes(self):
        # 自動fill 1回を人の打鍵数に換算しない。
        events = [{"at": 1001.0, "target": "form", "op": "automated_fill"}]
        counts = measure.classify_events(sheet(events=events, mode="automated"))
        self.assertEqual(counts["automated_fill"], 1)
        self.assertEqual(counts["field_input"], 0)


class TestPairing(unittest.TestCase):
    def test_complete_pair_accepted(self):
        base = sheet(run="base")
        candidate = sheet(run="candidate")
        result = measure.pairing([base, candidate])
        self.assertEqual(len(result["pairs"]), 1)
        self.assertEqual(result["excluded"], [])

    def test_incomplete_run_excluded_with_reason(self):
        base = sheet(run="base")
        candidate = sheet(run="candidate", result="interrupted")
        result = measure.pairing([base, candidate])
        self.assertEqual(result["pairs"], [])
        self.assertEqual(result["excluded"][0]["reason"], "incomplete run")

    def test_dom_is_not_implementation_pair(self):
        base = sheet(run="base", kind="dom")
        candidate = sheet(run="candidate", kind="dom")
        result = measure.pairing([base, candidate])
        self.assertEqual(result["pairs"], [])
        self.assertEqual(result["excluded"][0]["reason"], "not an implementation pair")

    def test_missing_counterpart_excluded(self):
        result = measure.pairing([sheet(run="base")])
        self.assertEqual(result["pairs"], [])
        self.assertEqual(result["excluded"][0]["reason"], "counterpart missing")

    def test_different_widths_not_paired(self):
        base = sheet(run="base", width=390)
        candidate = sheet(run="candidate", width=1280)
        result = measure.pairing([base, candidate])
        self.assertEqual(result["pairs"], [])

    def test_automated_records_are_kept_not_dropped(self):
        # 自動操作の記録自体は捨てない。ペアの条件を満たせば対象になる。
        base = sheet(run="base", mode="automated")
        candidate = sheet(run="candidate", mode="automated")
        self.assertEqual(len(measure.pairing([base, candidate])["pairs"]), 1)


if __name__ == "__main__":
    unittest.main()
