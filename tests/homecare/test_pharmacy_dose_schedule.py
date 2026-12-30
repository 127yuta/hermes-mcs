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
    return {"drug_key": "code:yj:1111001F1020", "drug_name": "合成薬A", "instruction_version": 3, "prescription_id": 101,
            "prescription_version": 2, "position": 1, "rp_no": 1, "line_kind": "regular", "start_basis": "specified_date",
            "starts_on": "2026-01-10", "ends_on": "2026-02-06", "timings": ["evening", "morning"], **overrides}


def _dir(code=_BID_CODE, form="1", edition="20251101", supplements=()):
    return {"form": form, "form_name": "", "code": code, "edition": edition, "supplements": list(supplements)}


def _inst(kind="schedule", value=None, scope="line", number=1):
    return {"kind": kind, "status": "confirmed", "targets": [{"scope": scope, "number": number}], "value": value or {}}


class PharmacyDoseScheduleTests(TestCase):
    def test_boundaries_and_copacked_and_calendar(self):
        full = dose_schedule.expand_drug_schedule(_item())
        self.assertEqual((full["status"], full["dosing_days"], full["planned_doses"], full["timings"], full["first_dose"], full["last_dose"]),
                         ("resolved", 28, 56, ["morning", "evening"], {"date": "2026-01-10", "timing": "morning"}, {"date": "2026-02-06", "timing": "evening"}))
        self.assertFalse(_FORBIDDEN & full.keys())
        first_eve = dose_schedule.expand_drug_schedule(_item(first_timing="evening"))
        self.assertEqual((first_eve["dosing_days"], first_eve["planned_doses"], first_eve["schedule"][0]["timings"]), (28, 55, ["evening"]))
        both = dose_schedule.expand_drug_schedule(_item(first_timing="evening", last_timing="morning"))
        self.assertEqual((both["dosing_days"], both["planned_doses"], both["last_dose"]), (28, 54, {"date": "2026-02-06", "timing": "morning"}))

        drugs = [_item(drug_key="code:yj:1111001F1020", drug_name="合成薬A", position=1, one_pack=True),
                 _item(drug_key="code:yj:2222001F1020", drug_name="合成薬B", position=2, one_pack=True)]
        snap = copy.deepcopy(drugs)
        plans = dose_schedule.expand_prescription_schedules(drugs, groups=[{"group_no": 1, "kind": "one_pack", "timings": ["morning", "evening"], "positions": [1, 2]}])
        self.assertEqual(([(p["drug_key"], p["planned_doses"]) for p in plans], drugs), ([("code:yj:1111001F1020", 56), ("code:yj:2222001F1020", 56)], snap))

        for patch_fields, days, doses, end in (({"starts_on": "2026-01-10", "ends_on": "2026-01-30"}, 21, 42, "2026-01-30"), ({"starts_on": "2025-12-30", "ends_on": "2026-01-02"}, 4, 8, "2026-01-02"),
                                               ({"starts_on": "2025-02-27", "ends_on": "2025-03-02"}, 4, 8, "2025-03-02"), ({"starts_on": "2024-02-27", "ends_on": "2024-03-02"}, 5, 10, "2024-03-02"),
                                               ({"starts_on": "2026-01-31", "ends_on": None, "consecutive_days": 2}, 2, 4, "2026-02-01"), ({"starts_on": "2026-04-30", "ends_on": None, "calendar_days": 2}, 2, 4, "2026-05-01")):
            res = dose_schedule.expand_drug_schedule(_item(**patch_fields))
            self.assertEqual((res["status"], res["dosing_days"], res["planned_doses"], res["ends_on"]), ("resolved", days, doses, end))

        saved_tz, outs = os.environ.get("TZ"), []
        try:
            for tz in ("UTC", "Asia/Tokyo", "America/New_York", "Pacific/Kiritimati"):
                os.environ["TZ"] = tz
                time.tzset() if hasattr(time, "tzset") else None
                outs.append(dose_schedule.expand_drug_schedule(_item(starts_on="2026-03-07", ends_on="2026-03-10")))
            self.assertTrue(all(o == outs[0] for o in outs[1:]))
        finally:
            os.environ.pop("TZ", None) if saved_tz is None else os.environ.__setitem__("TZ", saved_tz)
            time.tzset() if hasattr(time, "tzset") else None

    def test_other_supplements_cannot_hide_a_non_daily_schedule(self):
        for kind, text in (("2", "一包化、月水金のみ服用"), ("4", "一時中止"), ("7", "隔日")):
            with self.subTest(kind=kind):
                direction = _dir(supplements=[{"kind": kind, "text": text}])
                out = dose_schedule.expand_drug_schedule(_item(direction=direction, usage=_BID_NAME,
                                                               ends_on=None, consecutive_days=14))
                self.assertEqual((out["status"], out["planned_doses"], out["ends_on"]), ("unresolved", None, None))
                self.assertIn("supplement_non_daily_unresolved", out["unresolved_reasons"])
        for text in ("一包化", "袋に患者名を印字", "服用量を印字", "袋に曜日を印字", "一包化、袋に曜日を印字", "薬袋に曜日を印刷。粉砕"):
            direction = _dir(supplements=[{"kind": "2", "text": text}])
            self.assertEqual(dose_schedule.expand_drug_schedule(_item(direction=direction))["planned_doses"], 56)
        for text in ("袋に曜日を印字、月水金のみ服用", "一包化、袋に曜日を印字。月、水、金", "一時中止、袋に曜日を印字",
                     "火曜日を印字", "粉砕、曜日を印刷、12時間毎", "一包化、袋に曜日を印字して隔日"):
            mixed = _dir(supplements=[{"kind": "2", "text": text}])
            self.assertIsNone(dose_schedule.expand_drug_schedule(_item(direction=mixed))["planned_doses"], text)

    def test_non_usage_supplements_with_dosing_conditions(self):
        for kind, text in (("2", "一包化、月に1回"), ("2", "袋に曜日を印字、月1回"),
                           ("2", "一包化、月を服用"), ("2", "一包化、月朝のみ"), ("2", "一包化、〈月〉のみ"),
                           ("2", "一包化、月（朝）"), ("2", "一包化、朝食のみ"), ("4", "粉砕、1日1回"),
                           ("6", "右腕、毎月1回"), ("7", "1錠、朝食後"), ("7", "1錠、寝る前"),
                           ("6", "右腕、寝る前"), ("7", "1回1錠、起床時"), ("6", "右腕、就寝前")):
            with self.subTest(kind=kind, text=text):
                direction = _dir(supplements=[{"kind": kind, "text": text}])
                out = dose_schedule.expand_drug_schedule(_item(direction=direction, ends_on=None, consecutive_days=14))
                self.assertEqual((out["status"], out["planned_doses"], out["ends_on"]), ("unresolved", None, None))
        for kind, text in (("2", "一包化、朝夕食後"), ("2", "薬袋に日付を印字"), ("4", "粉砕"),
                           ("6", "右上腕"), ("7", "1回1/2錠")):
            direction = _dir(supplements=[{"kind": kind, "text": text}])
            self.assertEqual(dose_schedule.expand_drug_schedule(_item(direction=direction))["planned_doses"], 56, text)

    def test_daily_immediately_before_meals_with_known_slots(self):
        daily = _item(ends_on=None, consecutive_days=14, per_day=3, timings=["morning", "noon", "evening"])
        for text in ("1日3回 毎食直前", "１日３回朝昼夕食直後", "毎食直前に服用"):
            result = dose_schedule.expand_drug_schedule({**daily, "usage": text})
            self.assertEqual((result["planned_doses"], result["ends_on"]), (42, "2026-01-23"), text)
        for text in ("1日2回 毎食直前", "1日3回 朝夕食直前", "毎食直前、休薬", "毎食直", "毎食直前後"):
            result = dose_schedule.expand_drug_schedule({**daily, "free_text": text})
            self.assertIsNone(result["planned_doses"], text)

    def test_single_weekday_or_repeated_slots_cannot_confirm_daily_doses(self):
        for day in "月火水木金土日":
            for text in (f"袋に曜日を印字、（{day}）のみ服用", f"一包化、{day}だけ", f"({day})朝"):
                with self.subTest(text=text):
                    direction = _dir(supplements=[{"kind": "2", "text": text}])
                    out = dose_schedule.expand_drug_schedule(_item(direction=direction))
                    self.assertIn("supplement_non_daily_unresolved", out["unresolved_reasons"])
                    self.assertIsNone(out["planned_doses"])
        for text, slots in (("朝食直前と朝食直後に服用", ["morning"]), ("朝・朝食後", ["morning"]),
                            ("朝夕食前、夕食後", ["morning", "evening"]), ("就寝前と眠前", ["bedtime"]),
                            ("毎食後と朝食前", ["morning", "noon", "evening"])):
            with self.subTest(text=text):
                data = _item(ends_on=None, consecutive_days=14, per_day=len(slots), timings=slots, free_text=text)
                out = dose_schedule.expand_drug_schedule(data)
                self.assertEqual((out["status"], out["planned_doses"], out["ends_on"]), ("unresolved", None, None))
        separate = _item(free_text="朝食直前と夕食直後に服用")
        self.assertEqual(dose_schedule.expand_drug_schedule(separate)["planned_doses"], 56)

    def test_site_or_amount_only_must_be_a_complete_description(self):
        for kind, prefix in (("6", "右腕"), ("7", "1錠")):
            for condition in ("寝る直前", "就床前", "発熱時", "中断", "十二時間おき"):
                text = prefix + "、" + condition
                with self.subTest(text=text):
                    direction = _dir(supplements=[{"kind": kind, "text": text}])
                    out = dose_schedule.expand_drug_schedule(_item(direction=direction))
                    self.assertIsNone(out["planned_doses"])
        for kind, text in (("6", "左"), ("7", "0.5g"), ("7", "１回量：１／２錠。"),
                           ("2", "分包"), ("4", "粉砕して一包化"), ("4", "半錠に分割"), ("2", "一包化、服用日を印字")):
            direction = _dir(supplements=[{"kind": kind, "text": text}])
            self.assertEqual(dose_schedule.expand_drug_schedule(_item(direction=direction))["planned_doses"], 56, text)

    def test_meal_phase_must_agree_across_instruction_fields(self):
        def continuation(text):
            return {"kind": "5", "text": text}

        before, after = "朝食直前", "朝食直後"
        am = _item(timings=["morning"], per_day=1, ends_on=None, consecutive_days=14)
        single = {"form": "1", "supplements": [continuation(after)]}
        for case in ({**am, "usage": before, "free_text": after},
                     {**am, "usage": before, "direction": single},
                     {**am, "direction": {"form": "1", "supplements": [continuation(before), continuation(after)]}},
                     _item(direction=_dir(), usage=_BID_NAME, free_text="朝夕食直前"),
                     _item(direction=_dir(), free_text="朝夕食直前"),
                     _item(usage="朝食前、夕食後", free_text="朝夕食後")):
            with self.subTest(case=case):
                out = dose_schedule.expand_drug_schedule(case)
                self.assertIsNone(out["planned_doses"])
                self.assertTrue(set(out["unresolved_reasons"]) & {"usage_free_text_conflict", "supplement_conflict"})
        for a, b in (("朝", before), (after, "朝"), (before, before)):
            out = dose_schedule.expand_drug_schedule({**am, "usage": a, "free_text": b})
            self.assertEqual(out["planned_doses"], 14)

    def test_master_meal_phase_is_independent_of_administration_route(self):
        for code, slots, text in (("1112040400000000", ["morning", "evening"], "朝夕食前"),
                                  ("1311000400000000", ["morning"], "朝食前"),
                                  ("1011000500000000", ["morning"], "朝食前"),
                                  ("1011000600000000", ["morning"], "朝食直後")):
            with self.subTest(code=code):
                item = _item(direction=_dir(code=code), timings=slots, per_day=len(slots))
                self.assertEqual(dose_schedule.expand_drug_schedule(item)["planned_doses"], 28 * len(slots))
                conflict = dose_schedule.expand_drug_schedule({**item, "free_text": text})
                self.assertIsNone(conflict["planned_doses"])
                self.assertIn("usage_free_text_conflict", conflict["unresolved_reasons"])

    def test_known_amount_and_print_instructions_do_not_change_the_schedule(self):
        for kind, text in (("7", "1回3丸"), ("7", "１回につき２袋"), ("7", "1/2瓶"),
                           ("2", "薬袋に患者名と薬品名を印字"), ("2", "日付・曜日及び氏名を印刷してください"),
                           ("2", "分包紙に服用日、薬品名を印字")):
            for suffix in ("", "、隔日", "月水金のみ服用", "、起床時"):
                with self.subTest(text=text, suffix=suffix):
                    direction = _dir(supplements=[{"kind": kind, "text": text + suffix}])
                    out = dose_schedule.expand_drug_schedule(_item(direction=direction))
                    self.assertEqual(out["planned_doses"], None if suffix else 56)

    def test_special_meal_phases_require_matching_master_evidence(self):
        for code, text in (("1011000600000000", "朝食事中"), ("1011000500000000", "朝食2時間後")):
            for extra, ok in ((text, True), (text + "、1日2回", False), ("昼" + text[1:], False),
                              (text + "、休薬", False), ("朝食前", False)):
                for kind in ("2", "5"):
                    with self.subTest(code=code, text=extra, kind=kind):
                        direction = _dir(code=code, supplements=[{"kind": kind, "text": extra}])
                        row = _item(direction=direction, timings=["morning"], per_day=1, free_text=text)
                        self.assertEqual(dose_schedule.expand_drug_schedule(row)["planned_doses"], 28 if ok else None)
            row = _item(timings=["morning"], per_day=1, usage=text, free_text=text)
            self.assertIsNone(dose_schedule.expand_drug_schedule(row)["planned_doses"])

    def test_an_hour_interval_is_not_a_fixed_morning_and_evening(self):
        out = dose_schedule.expand_drug_schedule(_item(direction=_dir(code="1022000000000000"),
                                                       ends_on=None, consecutive_days=14))
        self.assertEqual((out["status"], out["planned_doses"], out["ends_on"]), ("unresolved", None, None))
        self.assertIn("usage_direction_unresolved", out["unresolved_reasons"])

    def test_daily_text_requires_positive_confirmation(self):
        base = {"starts_on": "2026-01-10", "ends_on": "2026-01-23"}
        formal = {"usage": _BID_NAME, "direction": _dir()}
        plain = dose_schedule.expand_drug_schedule(_item(**base, **formal))
        self.assertEqual((plain["status"], plain["dosing_days"], plain["planned_doses"]), ("resolved", 14, 28))

        for text in ("1月15日で中止、1月20日から再開", "1週間に1回", "月水金", "月・水・金に服用", "一時中止", "医師の指示どおり"):
            res = dose_schedule.expand_drug_schedule(_item(**base, usage=_BID_NAME, direction=_dir(supplements=[{"kind": "5", "text": text}])))
            self.assertEqual((res["status"], res["dosing_days"], res["planned_doses"]), ("unresolved", None, None), text)
            self.assertEqual((res["starts_on"], res["ends_on"], res["basis"]["end_derivation"]), ("2026-01-10", "2026-01-23", "explicit_end"), text)
            self.assertIsNone(res["first_dose"], text)
            expected = "supplement_daily_unconfirmed" if text == "医師の指示どおり" else "supplement_non_daily_unresolved"
            self.assertIn(expected, res["unresolved_reasons"], text)
        for text in ("一日おき", "透析日のみ", "疼痛時", "体調に応じて"):
            res = dose_schedule.expand_drug_schedule(_item(**base, **formal, free_text=text))
            self.assertEqual((res["status"], res["dosing_days"], res["planned_doses"]), ("unresolved", None, None), text)
            self.assertIsNone(res["first_dose"], text)
            expected = "free_text_daily_unconfirmed" if text == "体調に応じて" else "free_text_non_daily"
            self.assertIn(expected, res["unresolved_reasons"], text)
        for text in ("1日2回朝夕食後 1月15日で中止、1月20日から再開", "1日2回朝夕食後 一時中止"):
            res = dose_schedule.expand_drug_schedule(_item(**base, usage=text))
            self.assertEqual((res["status"], res["dosing_days"], res["planned_doses"]), ("unresolved", None, None), text)
            self.assertIsNone(res["first_dose"], text)
        unknown_usage = dose_schedule.expand_drug_schedule(_item(**base, usage="1日2回朝夕食後 医師の指示どおり"))
        self.assertIn("usage_daily_unconfirmed", unknown_usage["unresolved_reasons"])

        for text in ("1日2回", "朝夕食後", "1日2回朝夕食後", "朝夕食後1日2回", "一日に二回", "毎日"):
            res = dose_schedule.expand_drug_schedule(_item(**base, usage=_BID_NAME, direction=_dir(supplements=[{"kind": "5", "text": text}])))
            self.assertEqual((res["status"], res["dosing_days"], res["planned_doses"]), ("resolved", 14, 28), text)
        self.assertEqual(dose_schedule.expand_drug_schedule(_item(**base, free_text="1日に2回"))["planned_doses"], 28)

        for field in ("consecutive_days", "calendar_days"):
            res = dose_schedule.expand_drug_schedule(_item(starts_on="2026-01-10", ends_on=None, free_text="透析日のみ", **{field: 14}))
            self.assertEqual((res["status"], res["ends_on"], res["basis"]["end_derivation"]), ("unresolved", None, "none"), field)
        valid = dose_schedule.expand_drug_schedule(_item(starts_on="2026-01-10", ends_on=None, consecutive_days=14, usage=_BID_NAME,
                                                         direction=_dir(supplements=[{"kind": "5", "text": "朝夕食後"}])))
        self.assertEqual((valid["status"], valid["ends_on"], valid["planned_doses"], valid["basis"]["end_derivation"]), ("resolved", "2026-01-23", 28, "consecutive_days"))

    def test_usage_master_and_unresolved_and_excluded(self):
        master = dose_schedule.expand_drug_schedule(_item(timings=None, usage=_BID_NAME, direction=_dir()))
        self.assertEqual((master["status"], master["planned_doses"], master["basis"]["timing_source"]), ("resolved", 56, "usage_master"))
        self.assertEqual(dose_schedule.expand_drug_schedule(_item(free_text="1日に2回"))["planned_doses"], 56)
        short = dose_schedule.expand_drug_schedule(_item(starts_on="2026-01-01", ends_on=None, ended_on="2026-01-05", days=14))
        self.assertEqual((short["status"], short["dosing_days"], short["planned_doses"], short["ends_on"], short["basis"]["end_derivation"]), ("resolved", 5, 10, "2026-01-05", "explicit_end"))
        self.assertEqual(dose_schedule.expand_drug_schedule(_item(starts_on="2026-01-01", ends_on=None, ended_on="2026-01-05", days=14, consecutive_days=5))["planned_doses"], 10)
        self.assertEqual(dose_schedule.expand_drug_schedule(_item(instructions=[_inst(scope="line", number=2, value={"pattern": "every_other_day"})]))["planned_doses"], 56)
        for label, spec, reason in (
            ("formal_vs_free", _item(usage="１日１回朝食後", direction=_dir()), "usage_direction_conflict"), ("free_slots", _item(usage="毎食後"), "usage_free_text_conflict"),
            ("free_bedtime", _item(timings=["morning"], free_text="寝る前"), "usage_free_text_conflict"), ("free_count_ni", _item(free_text="1日に3回"), "usage_free_text_conflict"),
            ("free_non_daily", _item(free_text="3日ごと服用"), "free_text_non_daily"), ("odd_day_usage", _item(starts_on="2026-01-01", ends_on="2026-01-07", usage="奇数日のみ朝夕食後に服用"), "free_text_non_daily"),
            ("even_day_free", _item(starts_on="2026-01-01", ends_on="2026-01-07", free_text="偶数日のみ朝夕食後に服用"), "free_text_non_daily"),
            ("odd_day_sup5", _item(starts_on="2026-01-01", ends_on="2026-01-07", usage=_BID_NAME, direction=_dir(supplements=[{"kind": "5", "text": "偶数日のみ服用"}])), "supplement_non_daily_unresolved"), ("old_edition", _item(direction=_dir(edition="20240101")), "unknown_direction_code"),
            ("master_per_day", _item(direction=_dir(code="101514440P000000")), "per_day_direction_conflict"), ("no_form_key", _item(timings=None, usage="１日２回　１２時間毎　服用", direction={"code": "1022000000000000", "edition": "20251101"}), "timings_unresolved"),
            ("start_missing", _item(starts_on=None, start_basis=None), "start_missing"), ("start_unknown", _item(start_basis="unknown"), "start_unknown"),
            ("issue_day_only", _item(starts_on=None, start_basis=None, issued_on="2026-01-10"), "issue_day_not_start"), ("inst_unknown", _item(instructions=[_inst(value={"pattern": "daily", "start_basis": "unknown"})]), "start_unknown"),
            ("inst_days", _item(ends_on=None, calendar_days=28, instructions=[_inst(value={"pattern": "daily", "calendar_days": 14})]), "days_conflict"), ("inst_bool_pd", _item(timings=["morning"], instructions=[_inst(value={"pattern": "daily", "per_day": True})]), "invalid_per_day"),
            ("dose_days_only", _item(ends_on=None, days=14, days_kind="dose_days"), "dose_days_without_end"), ("bad_days_kind", _item(ends_on=None, days=14, days_kind="bad"), "invalid_days_kind"),
            ("sup_alt", _item(ends_on=None, days=14, usage=_BID_NAME, direction=_dir(supplements=[{"kind": "3", "text": "隔日"}])), "supplement_spacing_unresolved"), ("sup_titration", _item(usage=_BID_NAME, direction=_dir(supplements=[{"kind": "1", "text": "漸減"}])), "supplement_titration_unresolved"),
            ("malformed_sup", _item(direction={"form": "1", "supplements": [{"kind": "3"}]}), "unreadable_direction"), ("unknown_sup_kind", _item(direction=_dir(supplements=[{"kind": "8", "text": "隔日"}])), "unreadable_direction"),
            ("non_str_usage", _item(usage=["1日1回"]), "invalid_usage"), ("non_str_free", _item(free_text=["隔日"]), "invalid_free_text"),
            ("bad_inst_container", _item(instructions="隔日"), "schedule_uncertain"), ("bad_inst_elem", _item(instructions=["隔日"]), "schedule_uncertain"),
            ("bad_inst_targets", _item(instructions=[{"kind": "schedule", "status": "confirmed", "targets": "line:1", "value": {"pattern": "every_other_day"}}]), "schedule_uncertain"), ("empty_targets", _item(instructions=[{"kind": "schedule", "status": "confirmed", "targets": [], "value": {"pattern": "every_other_day"}}]), "schedule_uncertain"),
            ("bad_scope", _item(instructions=[_inst(scope="unknown", value={"pattern": "every_other_day"})]), "schedule_uncertain"), ("missing_target_no", _item(instructions=[{"kind": "schedule", "status": "confirmed", "targets": [{"scope": "line"}], "value": {"pattern": "every_other_day"}}]), "schedule_uncertain"),
            ("bool_target_no", _item(instructions=[{"kind": "schedule", "status": "confirmed", "targets": [{"scope": "line", "number": True}], "value": {"pattern": "every_other_day"}}]), "schedule_uncertain"), ("zero_target_no", _item(instructions=[{"kind": "schedule", "status": "confirmed", "targets": [{"scope": "rp", "number": 0}], "value": {"pattern": "every_other_day"}}]), "schedule_uncertain"),
            ("rx_target_no", _item(instructions=[{"kind": "schedule", "status": "confirmed", "targets": [{"scope": "prescription", "number": 1}], "value": {"pattern": "every_other_day"}}]), "schedule_uncertain"),
            ("typed_days_end", _item(starts_on="2026-01-01", ends_on="2026-01-05", days=14, days_kind="consecutive_days"), "days_end_conflict"),
            ("con_days_end", _item(starts_on="2026-01-01", ends_on="2026-01-05", consecutive_days=14), "days_end_conflict"),
            ("cal_days_end", _item(starts_on="2026-01-01", ends_on="2026-01-05", calendar_days=14), "days_end_conflict"),
            ("dose_days_end", _item(starts_on="2026-01-01", ends_on="2026-01-05", dose_days=14), "days_end_conflict"), ("unhashable_t", _item(timings=[["morning"]]), "invalid_timings"),
            ("first_unknown", _item(first_timing="unknown"), "first_timing_unresolved"), ("first_oob", _item(first_timing="noon"), "first_timing_out_of_slots"), ("last_oob", _item(last_timing="bedtime"), "last_timing_out_of_slots"),
            ("same_day_rev", _item(starts_on="2026-01-10", ends_on="2026-01-10", first_timing="evening", last_timing="morning"), "same_day_timing_reversed"), ("end_before", _item(starts_on="2026-02-01", ends_on="2026-01-10"), "end_before_start"),
            ("unreadable", _item(unreadable_direction=True), "unreadable_direction"), ("non_daily_eod", _item(schedule_pattern="every_other_day"), "non_daily_schedule:every_other_day"),
            ("non_daily_cyc", _item(instructions=[_inst(value={"pattern": "cycle", "on_days": 7, "off_days": 7})]), "non_daily_schedule:cycle"),
            ("dup_inst_t", _item(timings=["morning"], ends_on=None, instructions=[{**_inst(value={"pattern": "daily"}), "timings": ["morning", "morning"], "ends_on": "2026-01-20"}]), "schedule_uncertain"),
            ("bad_inst_t", _item(timings=["morning"], ends_on=None, instructions=[{**_inst(value={"pattern": "daily"}), "timings": ["midnight"], "ends_on": "2026-01-20"}]), "schedule_uncertain"),
        ):
            res = dose_schedule.expand_drug_schedule(spec)
            self.assertEqual((res["status"], res["planned_doses"], res["dosing_days"]), ("unresolved", None, None), label)
            self.assertIn(reason, res["unresolved_reasons"], label)
            self.assertFalse(_FORBIDDEN & res.keys(), label)
        shared_insts = [{"kind": "schedule", "status": "confirmed", "value": {"pattern": "every_other_day"}}]
        self.assertIn("non_daily_schedule:every_other_day", dose_schedule.expand_drug_schedule(_item(instructions=shared_insts), instructions=shared_insts)["unresolved_reasons"])
        self.assertEqual((dose_schedule.expand_drug_schedule(_item(ends_on=None, consecutive_days=14, free_text=["隔日"]))["ends_on"], dose_schedule.expand_drug_schedule(_item(), instructions="隔日")["status"], dose_schedule.expand_drug_schedule(_item(), instructions=shared_insts)["unresolved_reasons"]), (None, "unresolved", ["schedule_uncertain"]))
        for spec in (_item(ends_on=None, days=14, days_kind="bad"), _item(ends_on=None, days=14, usage=_BID_NAME, direction=_dir(supplements=[{"kind": "3", "text": "隔日"}])), _item(ends_on=None, days=14, usage=_BID_NAME, direction=_dir(supplements=[{"kind": "1", "text": "漸減"}])),
                     _item(ends_on=None, calendar_days=28, instructions=[_inst(value={"pattern": "daily", "calendar_days": 14})]), _item(ends_on="2026-01-20", ended_on="2026-01-25", consecutive_days=28),
                     _item(ends_on=None, days=14, unreadable_direction=True), _item(ends_on=None, days=14, direction=_dir(edition="20240101")), _item(ends_on=None, days=14, usage="奇数日のみ朝夕食後に服用"),
                     _item(ends_on=None, days=14, usage=_BID_NAME, direction=_dir(supplements=[{"kind": "5", "text": "偶数日のみ服用"}])), _item(ends_on=None, days=14, instructions=[{**_inst(value={"pattern": "daily"}), "timings": ["morning"], "ends_on": "2026-01-30"}]),
                     _item(timings=["morning"], ends_on=None, instructions=[{**_inst(value={"pattern": "daily"}), "timings": ["midnight"], "ends_on": "2026-01-20"}]), _item(ends_on=None, instructions=[{**_inst(value={"pattern": "daily"}), "timings": ["morning"], "ends_on": "2026-01-30"}, {**_inst(value={"pattern": "daily"}), "ends_on": "2026-01-20"}])):
            self.assertEqual(((r := dose_schedule.expand_drug_schedule(spec))["ends_on"], r["basis"]["end_derivation"]), (None, "none"))
        for spec in (_item(ends_on=None, consecutive_days=14, start_basis="issued_on"), _item(ends_on=None, consecutive_days=14, start_basis="bad_basis"),
                     _item(ends_on=None, consecutive_days=14, start_basis="specified_date", instructions=[_inst(value={"pattern": "daily", "start_basis": "after_current_finish"})])):
            self.assertEqual(((r := dose_schedule.expand_drug_schedule(spec))["starts_on"], r["ends_on"]), (None, None))
        self.assertIsNone(dose_schedule.expand_drug_schedule(_item(starts_on="2026-02-01", ends_on="2026-01-10"))["first_dose"])
        lim = dose_schedule.expand_drug_schedule(_item(starts_on="2026-01-01", ends_on="2027-06-01"), max_days=30)
        self.assertEqual((lim["status"], lim["truncated"], lim["planned_doses"], lim["dosing_days"], lim["last_dose"], len(lim["schedule"])), ("unresolved", True, None, None, None, 30))
        ovf = dose_schedule.expand_drug_schedule(_item(starts_on="9999-12-20", ends_on=None, consecutive_days=20, first_timing="unknown"))
        self.assertTrue(ovf["truncated"] and "period_limit_exceeded" in ovf["unresolved_reasons"])
        self.assertRaises(ValueError, dose_schedule.expand_prescription_schedules, ["not_a_dict"])
        for label, spec in (("prn", _item(line_kind="prn")), ("topical", _item(line_kind="topical")), ("injection", _item(line_kind="injection", route="subcutaneous")),
                            ("infusion", _item(instructions=[_inst("continuous_infusion")])), ("topical_mix", _item(instructions=[_inst("topical_mix")])),
                            ("mix_scope", _item(mix_no=1, instructions=[_inst("injection_mix", scope="mix", number=1)])),
                            ("prn_cond", _item(instructions=[_inst(value={"pattern": "prn_conditional", "condition": "発熱時"})])), ("form_topical", _item(direction=_dir(code="0X0XXXXXXXXX0000", form="3")))):
            res = dose_schedule.expand_drug_schedule(spec)
            self.assertEqual((res["status"], res["schedule"], res["planned_doses"], res["dosing_days"]), ("excluded", [], None, None), label)
            self.assertIsNotNone(res["exclusion_reason"], label)
        self.assertEqual(dose_schedule.expand_prescription_schedules([_item(position=None)], instructions=[_inst("continuous_infusion")])[0]["status"], "excluded")
        self.assertEqual(dose_schedule.expand_drug_schedule(_item(), instructions=[_inst("continuous_infusion", scope="group", number=1)], groups=[{"group_no": 1, "kind": "one_pack", "positions": [1]}])["status"], "excluded")
