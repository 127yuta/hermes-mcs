"""#1774 適用期間のある追加指示の変更には、期間が重なる旧包の現物記録だけを結ぶ。"""
from copy import deepcopy
from unittest import TestCase

import homecare_testkit as kit
import homecare_visits
import test_pharmacy_carryover_registration as registration
import test_pharmacy_packet_evidence as fixtures


def _separate(note, starts_on, ends_on, number=1):
    return dict(kind="packing", status="confirmed", origin={"kind": "manual"}, timings=["evening"],
                targets=[dict(scope="line", number=number)], starts_on=starts_on, ends_on=ends_on,
                value=dict(method="separate", reason="other", note=note))


def _period(starts_on, ends_on):
    return dict(starts_on=starts_on, first_timing=None, ends_on=ends_on, last_timing=None)


class EntryInstructionPeriods(TestCase):
    def setUp(self):
        self.case = registration.CarryoverRegistration()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.w, self.db = self.case.w, self.case.db
        self.visit = homecare_visits.create(self.db, kit.REGISTRY, dict(
            patient_id=self.w.pid, staff_id=self.w.actor, kind="pharmacy.home_visit", visit_date="2026-12-01"),
            actor=self.w.actor)
        self.key = self.case.old["prescription_id"]

    def previous(self, keys, instructions):
        """調剤開始済みの前回版と、同じ夕の包に全薬が入った 12/1〜12/7 の現物記録。"""
        self.lines = [registration._drug(key, slots=("evening",), days=7, started_on="2026-12-01",
                                         ended_on="2026-12-07") for key in keys]
        self.w.update(self.case.old, lines=self.lines, instructions=instructions, prep_groups=[], mixes=[])
        order = self.db.execute("SELECT order_id,version FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                                (self.key,)).fetchone()
        self.w.write("dispensing.step", dict(id=order["order_id"], step="packaging", action="start",
                                             expected_version=order["version"]))
        targets = sorted(fixtures._read(self.db, self.w.pid)["targets"], key=lambda t: t["position"])
        days = dict(starts_on="2026-12-01", ends_on="2026-12-07")
        request = fixtures._obs(self.w.actor, self.w.pid, self.visit, targets, timing="evening",
                                packet=fixtures._packet(*targets, **days), **days)
        request["values"]["observed_at"] = "2026-12-01T12:30"
        return fixtures._save(self.db, request)

    def preview(self, instructions):
        """公開入口。包の参照を指定しない応答と保存確認値が変わらないことも毎回確かめる。"""
        values = self.w.values("2026-12-08", [dict(line, started_on=None, ended_on=None) for line in self.lines],
                               instructions=instructions)
        body = dict(values=values, entry_summary=True)
        original, writes = deepcopy(body), self.db.total_changes
        bare = self.w.write("prescription.preview", dict(values=values))
        plain = self.w.write("prescription.preview", body)
        result = self.w.write("prescription.preview", dict(body, packet_references=True))
        self.assertEqual((body, self.db.total_changes), (original, writes))
        self.assertNotIn("entry_summary", bare)
        self.assertEqual(result["digest"], bare["digest"])
        summary = deepcopy(result["entry_summary"])
        packets = summary.pop("packet_references")
        self.assertEqual(dict(result, entry_summary=summary), plain)
        return result["entry_summary"], packets

    def changes(self, summary):
        """今回の追加指示の番号ごとの適用期間と参照ID。"""
        groups = summary["grouped_changes"]["groups"]
        self.assertEqual({g["comparison_item"]["collection"] for g in groups}, {"instruction_comparison"})
        found = {g["comparison_item"]["number"]: (
            g["effective_period"], [r["reference_id"] for r in summary["change_references"]
                                    if r["group_key"] == g["group_key"]]) for g in groups}
        self.assertEqual(len(found), len(groups))
        return found

    def test_later_replacement_uses_the_current_period_and_leaves_the_earlier_packet_unlinked(self):
        self.previous("A", [_separate("合成甲", "2026-12-01", "2026-12-07")])
        summary, packets = self.preview([_separate("合成乙", "2026-12-10", "2026-12-14")])
        (period, references), = self.changes(summary).values()
        self.assertEqual(len(references), 1)
        with self.subTest("適用期間"):
            self.assertEqual(period, _period("2026-12-10", "2026-12-14"))
        with self.subTest("旧包"):
            self.assertEqual(packets, [])

    def test_replacement_sharing_the_last_day_still_links_the_earlier_packet(self):
        saved = self.previous("A", [_separate("合成甲", "2026-12-01", "2026-12-07")])
        summary, packets = self.preview([_separate("合成乙", "2026-12-07", "2026-12-14")])
        (_, references), = self.changes(summary).values()
        self.assertEqual([(p["observation_id"], p["reference_ids"]) for p in packets],
                         [(saved["observation_id"], references)])

    def assert_one_sided(self, instructions):
        # 前回だけ・今回だけの記載を、解除や変更の確定根拠にしない。
        summary, packets = self.preview(instructions)
        self.assertEqual(summary["grouped_changes"]["status"], "uncomparable")
        self.assertEqual(summary["change_summary"]["uncomparable_count"], 1)
        self.assertEqual(summary["grouped_changes"]["groups"], [])
        ref, = summary["change_references"]
        self.assertEqual((ref["unit_kind"], ref["group_key"]), ("uncomparable", None))
        self.assertEqual(ref["comparison_item"], {"collection": "instruction_comparison", "number": 1})
        self.assertEqual(packets, [])

    def test_missing_current_instruction_does_not_prove_removal(self):
        self.previous("A", [_separate("合成甲", "2026-12-02", "2026-12-06")])
        self.assert_one_sided([])

    def test_missing_previous_instruction_does_not_prove_addition(self):
        self.previous("A", [])
        self.assert_one_sided([_separate("合成乙", "2026-12-02", "2026-12-06")])

    def test_same_targets_and_dates_reordered_keep_their_own_periods(self):
        earlier = _separate("合成甲", "2026-12-01", "2026-12-07")
        later = _separate("合成乙", "2026-12-08", "2026-12-14")
        saved = self.previous("A", [earlier, later])
        summary, packets = self.preview([_separate("合成丙", "2026-12-08", "2026-12-14"),
                                         _separate("合成丁", "2026-12-01", "2026-12-07")])
        found = self.changes(summary)
        self.assertEqual({n: period for n, (period, _) in found.items()},
                         {1: _period("2026-12-08", "2026-12-14"), 2: _period("2026-12-01", "2026-12-07")})
        self.assertEqual([(p["observation_id"], p["reference_ids"]) for p in packets],
                         [(saved["observation_id"], found[2][1])])

    def test_two_evening_instructions_with_different_starts_link_only_the_overlapping_one(self):
        saved = self.previous("AB", [_separate("合成甲", "2026-12-01", "2026-12-07", n) for n in (1, 2)])
        summary, packets = self.preview([_separate("合成乙", "2026-12-07", "2026-12-14", 1),
                                         _separate("合成丙", "2026-12-10", "2026-12-14", 2)])
        found = self.changes(summary)
        self.assertEqual(sorted(found), [1, 2])
        with self.subTest("適用期間"):
            self.assertEqual({n: period for n, (period, _) in found.items()},
                             {1: _period("2026-12-07", "2026-12-14"), 2: _period("2026-12-10", "2026-12-14")})
        with self.subTest("旧包"):
            self.assertEqual([(p["observation_id"], p["reference_ids"]) for p in packets],
                             [(saved["observation_id"], found[1][1])])
