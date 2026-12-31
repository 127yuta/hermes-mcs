"""処方せんQR原本の逆順行と採否対応に従って、同包薬の日程を照合する合成試験。"""
from datetime import date, timedelta
from unittest import TestCase

import pharmacy_packet_impact

PM = "evening"
DAYS = [(date(2026, 1, 10) + timedelta(days=n)).isoformat() for n in range(14)]
START, END = DAYS[0], DAYS[-1]
A = dict(prescription_id=11, prescription_version=3, position=2, instruction_version=2)
B = dict(prescription_id=11, prescription_version=3, position=4, instruction_version=2)


def _line(number, position, name):
    return dict(position=position, drug_name=name, line_kind="regular", timings=[PM], per_day=1,
                rp_no=number, started_on=START, ended_on=END, days=14, one_pack=True)


def _old(note):
    original = [
        dict(origin_position=1, origin_key="1:1", drug_name="合成薬B",
             usage_supplements=[dict(kind="5", text=note)]),
        dict(origin_position=2, origin_key="1:2", drug_name="合成薬A", usage_supplements=[]),
    ]
    return dict(patient_id=7, prescription_id=11, version=3, instruction_version=2,
                issued_on=START, prescription_kind="regular", institution="合成医院",
                lines=[_line(1, 2, "合成薬A"), _line(2, 4, "合成薬B")],
                prep_groups=[dict(group_no=1, kind="one_pack", positions=[1, 2], timings=[])],
                mixes=[], instructions=[],
                paper_origin=dict(lines=original, trace=dict(row_ids=[2, 1], excluded=[])))


def _change():
    stop = dict(previous=dict(prescription_id=11, version=3, position=1), relation="stop",
                starts_on=START, first_timing=PM, timings=[PM],
                evidence="prescription", confirmation="confirmed")
    return dict(patient_id=7, prescription_id=20, version=1, medication_changes=[stop])


def _observation():
    targets = [dict(A), dict(B)]
    packet = dict(members=[dict(A), dict(B)], packets_per_dose=1, starts_on=START, ends_on=END,
                  packet_id="source-schedule")
    return dict(patient_id=7, observation_id=1, version=1, place="自宅", place_kind="calendar",
                source="direct", result="set", witnessed=True, current=True, stale=False,
                timing=PM, starts_on=START, ends_on=END, targets=targets, packet=packet,
                visit_id=1, observed_at=START + "T10:00")


class PacketSourceScheduleTest(TestCase):
    def project(self, note):
        return pharmacy_packet_impact.project(7, [(_old(note), [_change()])], [_observation()])

    def test_mismatched_qr_timing_on_b_holds_only_that_companion_out_of_the_plan(self):
        for note in ("毎日朝食後に1錠服用", "毎朝食後", "7日間のみ服用", "7日間だけ服用"):
            with self.subTest(note=note):
                self.assert_held(self.project(note))

    def assert_held(self, result):
        self.assertEqual([(slot["day"], slot["timing"]) for slot in result["slots"]],
                         [(day, PM) for day in DAYS])
        self.assertTrue(all(slot["target_lines"] == [A] for slot in result["slots"]))
        self.assertTrue(all(slot["changes"][0]["planned_companions"] == [] for slot in result["slots"]))
        self.assertEqual([(item["day"], item["timing"], item["target"], item["reason"])
                          for item in result["pending"]],
                         [(day, PM, A, "schedule_unknown") for day in DAYS])
        self.assertTrue(all(item["observations"] for item in result["pending"]))
        self.assertIsNone(result["scheduled_dose_count"])

    def test_matching_qr_timing_on_the_same_reversed_original_row_keeps_b_planned(self):
        result = self.project("毎日夕食後に1錠服用")
        self.assertEqual([(slot["day"], slot["timing"]) for slot in result["slots"]],
                         [(day, PM) for day in DAYS])
        self.assertTrue(all(slot["target_lines"] == [A] for slot in result["slots"]))
        self.assertTrue(all(slot["changes"][0]["planned_companions"] == [B] for slot in result["slots"]))
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["scheduled_dose_count"], len(DAYS))
