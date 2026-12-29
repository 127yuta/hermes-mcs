"""1薬ごとの連日服用予定展開（#1800）の完全合成試験。DB書込みや保存を伴わず純粋計算のみ検証する。"""
from __future__ import annotations

import copy
import os
import time
from unittest import TestCase

import pharmacy_dose_schedule as dose_schedule

_BID_CODE, _BID_NAME = "1012040400000000", "１日２回朝夕食後　服用"
_FORBIDDEN = {"tablets", "total_quantity", "dispensed_days", "remaining", "residual", "actual_doses", "taken"}


def _item(**overrides):
    return {"drug_key": "code:yj:1111001F1020", "drug_name": "合成薬A", "instruction_version": 3,
            "prescription_id": 101, "prescription_version": 2, "position": 1, "rp_no": 1, "line_kind": "regular",
            "start_basis": "specified_date", "starts_on": "2026-01-10", "ends_on": "2026-02-06",
            "timings": ["evening", "morning"], **overrides}


def _dir(code=_BID_CODE, form="1", supplements=()):
    return {"form": form, "form_name": "", "code": code, "edition": "20251101", "supplements": list(supplements)}


class PharmacyDoseScheduleTests(TestCase):
    def test_boundaries_and_copacked_drugs(self):
        full = dose_schedule.expand_drug_schedule(_item())
        self.assertEqual((full["status"], full["dosing_days"], full["planned_doses"], full["timings"],
                          full["first_dose"], full["last_dose"]),
                         ("resolved", 28, 56, ["morning", "evening"],
                          {"date": "2026-01-10", "timing": "morning"}, {"date": "2026-02-06", "timing": "evening"}))
        self.assertFalse(_FORBIDDEN & full.keys())
        first_eve = dose_schedule.expand_drug_schedule(_item(first_timing="evening"))
        self.assertEqual((first_eve["dosing_days"], first_eve["planned_doses"], first_eve["schedule"][0]["timings"]),
                         (28, 55, ["evening"]))
        both = dose_schedule.expand_drug_schedule(_item(first_timing="evening", last_timing="morning"))
        self.assertEqual((both["dosing_days"], both["planned_doses"], both["last_dose"]),
                         (28, 54, {"date": "2026-02-06", "timing": "morning"}))

        drugs = [_item(drug_key="code:yj:1111001F1020", drug_name="合成薬A", position=1, one_pack=True),
                 _item(drug_key="code:yj:2222001F1020", drug_name="合成薬B", position=2, one_pack=True)]
        snap = copy.deepcopy(drugs)
        groups = [{"group_no": 1, "kind": "one_pack", "timings": ["morning", "evening"], "positions": [1, 2]}]
        plans = dose_schedule.expand_prescription_schedules(drugs, groups=groups)
        self.assertEqual([(p["drug_key"], p["planned_doses"]) for p in plans],
                         [("code:yj:1111001F1020", 56), ("code:yj:2222001F1020", 56)])
        self.assertEqual(drugs, snap)

    def test_calendar_table_and_timezone_independence(self):
        for patch_fields, days, doses, end in (
            ({"starts_on": "2026-01-10", "ends_on": "2026-01-30"}, 21, 42, "2026-01-30"),
            ({"starts_on": "2025-12-30", "ends_on": "2026-01-02"}, 4, 8, "2026-01-02"),
            ({"starts_on": "2025-02-27", "ends_on": "2025-03-02"}, 4, 8, "2025-03-02"),
            ({"starts_on": "2024-02-27", "ends_on": "2024-03-02"}, 5, 10, "2024-03-02"),
            ({"starts_on": "2026-01-31", "ends_on": None, "consecutive_days": 2}, 2, 4, "2026-02-01"),
            ({"starts_on": "2026-04-30", "ends_on": None, "calendar_days": 2}, 2, 4, "2026-05-01"),
        ):
            with self.subTest(patch_fields=patch_fields):
                res = dose_schedule.expand_drug_schedule(_item(**patch_fields))
                self.assertEqual((res["status"], res["dosing_days"], res["planned_doses"], res["ends_on"]),
                                 ("resolved", days, doses, end))

        saved_tz = os.environ.get("TZ")
        try:
            outs = []
            for tz in ("UTC", "Asia/Tokyo", "America/New_York", "Pacific/Kiritimati"):
                os.environ["TZ"] = tz
                if hasattr(time, "tzset"):
                    time.tzset()
                outs.append(dose_schedule.expand_drug_schedule(_item(starts_on="2026-03-07", ends_on="2026-03-10")))
            self.assertTrue(all(o == outs[0] for o in outs[1:]))
        finally:
            os.environ.pop("TZ", None) if saved_tz is None else os.environ.__setitem__("TZ", saved_tz)
            if hasattr(time, "tzset"):
                time.tzset()

    def test_usage_master_and_unresolved_never_fill_zero(self):
        master = dose_schedule.expand_drug_schedule(_item(timings=None, usage=_BID_NAME, direction=_dir()))
        self.assertEqual((master["status"], master["planned_doses"], master["basis"]["timing_source"]),
                         ("resolved", 56, "usage_master"))

        for label, spec, reason in (
            ("formal_vs_free", _item(usage="１日１回朝食後", direction=_dir()), "usage_direction_conflict"),
            ("free_slots", _item(usage="毎食後"), "usage_free_text_conflict"),
            ("start_missing", _item(starts_on=None, start_basis=None), "start_missing"),
            ("issue_day_only", _item(starts_on=None, start_basis=None, issued_on="2026-01-10"), "issue_day_not_start"),
            ("start_unknown", _item(start_basis="unknown"), "start_unknown"),
            ("dose_days_only", _item(ends_on=None, days=14, days_kind="dose_days"), "dose_days_without_end"),
            ("sup_alt", _item(usage=_BID_NAME, direction=_dir(supplements=[{"kind": "3", "text": "隔日"}])), "supplement_spacing_unresolved"),
            ("sup_titration", _item(usage=_BID_NAME, direction=_dir(supplements=[{"kind": "1", "text": "漸減"}])), "supplement_titration_unresolved"),
            ("first_unknown", _item(first_timing="unknown"), "first_timing_unresolved"),
            ("first_oob", _item(first_timing="noon"), "first_timing_out_of_slots"),
            ("last_oob", _item(last_timing="bedtime"), "last_timing_out_of_slots"),
            ("same_day_rev", _item(starts_on="2026-01-10", ends_on="2026-01-10", first_timing="evening", last_timing="morning"), "same_day_timing_reversed"),
            ("unreadable", _item(unreadable_direction=True), "unreadable_direction"),
            ("non_daily_eod", _item(schedule_pattern="every_other_day"), "non_daily_schedule:every_other_day"),
            ("non_daily_cycle", _item(instructions=[{"kind": "schedule", "status": "confirmed", "targets": [{"scope": "line", "number": 1}], "value": {"pattern": "cycle", "on_days": 7, "off_days": 7}}]), "non_daily_schedule:cycle"),
        ):
            with self.subTest(label=label):
                res = dose_schedule.expand_drug_schedule(spec)
                self.assertEqual((res["status"], res["planned_doses"], res["dosing_days"]), ("unresolved", None, None))
                self.assertIn(reason, res["unresolved_reasons"])
                self.assertFalse(_FORBIDDEN & res.keys())

    def test_period_limit_exceeded_and_excluded_never_counted(self):
        lim = dose_schedule.expand_drug_schedule(_item(starts_on="2026-01-01", ends_on="2027-06-01"), max_days=30)
        self.assertEqual((lim["status"], lim["truncated"], lim["planned_doses"], lim["dosing_days"], lim["last_dose"]),
                         ("unresolved", True, None, None, None))
        self.assertIn("period_limit_exceeded", lim["unresolved_reasons"])
        self.assertEqual(len(lim["schedule"]), 30)

        for label, spec in (
            ("prn", _item(line_kind="prn")), ("topical", _item(line_kind="topical")),
            ("injection", _item(line_kind="injection", route="subcutaneous")),
            ("infusion", _item(instructions=[{"kind": "continuous_infusion", "status": "confirmed", "targets": [{"scope": "line", "number": 1}], "value": {}}])),
            ("prn_cond", _item(instructions=[{"kind": "schedule", "status": "confirmed", "targets": [{"scope": "line", "number": 1}], "value": {"pattern": "prn_conditional", "condition": "発熱時"}}])),
            ("form_topical", _item(direction=_dir(code="0X0XXXXXXXXX0000", form="3"))),
        ):
            with self.subTest(label=label):
                res = dose_schedule.expand_drug_schedule(spec)
                self.assertEqual((res["status"], res["schedule"], res["planned_doses"], res["dosing_days"]),
                                 ("excluded", [], None, None))
                self.assertIsNotNone(res["exclusion_reason"])
                self.assertFalse(_FORBIDDEN & res.keys())
