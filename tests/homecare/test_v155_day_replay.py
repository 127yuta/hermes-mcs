"""#2040 再生手順の検証: 仕様の健全性・試行記録・突合の振る舞い。完全合成。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "development"))

import replay_v155_day as replay  # noqa: E402

SPEC = {
    "synthetic": True, "case_version": "v155-baseline-1",
    "phases": [
        {"id": "intake_ready", "business_time": "2027-01-15T08:45", "expect": {"afternoon_info_visible": 0}},
        {"id": "morning_visit", "business_time": "2027-01-15T09:30"},
        {"id": "noon_interrupt", "business_time": "2027-01-15T12:10"},
        {"id": "afternoon_revisit", "business_time": "2027-01-15T15:00"},
        {"id": "return_office", "business_time": "2027-01-15T18:00"},
        {"id": "next_morning", "business_time": "2027-01-16T08:30", "expect": {"unreplied": 1}},
        {"id": "next_day_1100", "business_time": "2027-01-16T11:00"},
    ],
}


def spec(**overrides):
    import copy
    base = copy.deepcopy(SPEC)
    base.update(overrides)
    return base


class TestReplaySpec(unittest.TestCase):
    def test_valid_spec_passes(self):
        self.assertTrue(replay.validate_spec(spec()))

    def test_real_spec_file_is_valid(self):
        import json
        real = json.loads((ROOT / "evaluation" / "v155_day_replay_spec.json").read_text())
        self.assertTrue(replay.validate_spec(real))

    def test_non_synthetic_rejected(self):
        with self.assertRaises(ValueError):
            replay.validate_spec(spec(synthetic=False))

    def test_missing_phase_rejected(self):
        broken = spec()
        broken["phases"] = broken["phases"][:-1]
        with self.assertRaises(ValueError):
            replay.validate_spec(broken)

    def test_clock_must_advance(self):
        broken = spec()
        broken["phases"][2]["business_time"] = broken["phases"][1]["business_time"]
        with self.assertRaises(ValueError):
            replay.validate_spec(broken)

    def test_next_morning_must_be_next_day(self):
        # 日付フィルターの変更だけで翌朝へ進めない: 翌始業は翌暦日を要求する。
        broken = spec()
        for phase in broken["phases"]:
            if phase["id"] in ("next_morning", "next_day_1100"):
                phase["business_time"] = "2027-01-15T" + phase["business_time"][11:]
        with self.assertRaises(ValueError):
            replay.validate_spec(broken)


def record(spec_data, observations):
    return replay.trial_record(base_sha="0123456789abcdef", candidate_sha="fedcba9876543210",
                               spec=spec_data, business_date="2027-01-15", trial_id="trial-1",
                               role="desk_clerk", observations=observations)


class TestTrialRecord(unittest.TestCase):
    def test_record_keeps_metadata_as_one_set(self):
        rec = record(spec(), [])
        self.assertEqual(rec["base_sha"], "0123456789abcdef")
        self.assertEqual(rec["candidate_sha"], "fedcba9876543210")
        self.assertEqual(rec["case_version"], "v155-baseline-1")
        self.assertEqual(rec["business_date"], "2027-01-15")
        self.assertEqual(rec["trial_id"], "trial-1")
        self.assertEqual(rec["role"], "desk_clerk")

    def test_record_rejects_missing_sha(self):
        with self.assertRaises(ValueError):
            replay.trial_record(base_sha="", candidate_sha="fedcba9876543210", spec=spec(),
                                business_date="2027-01-15", trial_id="t", role="auditor", observations=[])

    def test_record_rejects_unknown_role(self):
        with self.assertRaises(ValueError):
            replay.trial_record(base_sha="0123456789abcdef", candidate_sha="fedcba9876543210", spec=spec(),
                                business_date="2027-01-15", trial_id="t", role="intruder", observations=[])


class TestCompare(unittest.TestCase):
    def test_matching_observations_pass(self):
        rec = record(spec(), [
            {"phase": "intake_ready", "counts": {"afternoon_info_visible": 0}},
            {"phase": "next_morning", "counts": {"unreplied": 1}},
        ])
        result = replay.compare(rec, spec())
        self.assertTrue(result["complete"])
        self.assertEqual(result["mismatched"], [])

    def test_mismatch_is_not_passed(self):
        # 訪問前に午後の情報が見えたら不合格。前日完了後だけ消えるものを検出する。
        rec = record(spec(), [
            {"phase": "intake_ready", "counts": {"afternoon_info_visible": 1}},
            {"phase": "next_morning", "counts": {"unreplied": 1}},
        ])
        result = replay.compare(rec, spec())
        self.assertFalse(result["complete"])
        self.assertEqual(result["mismatched"][0]["phase"], "intake_ready")

    def test_missing_observation_is_unfinished_not_passed(self):
        # 観測のない段階を完了と数えない（常駐不可・権限なしは未完遂）。
        rec = record(spec(), [{"phase": "intake_ready", "counts": {"afternoon_info_visible": 0}}])
        result = replay.compare(rec, spec())
        self.assertFalse(result["complete"])
        self.assertEqual(result["unfinished"], ["next_morning"])


if __name__ == "__main__":
    unittest.main()
