"""1薬ごとの服用予定展開（#1800・#1801）の完全合成試験。DB書込みや保存を伴わず純粋計算のみ検証する。"""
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
    def test_every_day_and_frequency_per_dosing_day_are_distinct(self):
        alternate = _inst(value=dict(pattern="every_other_day", calendar_days=28, dose_days=14))
        for fields in (dict(usage="毎日朝食後"), dict(comment="連日"), dict(free_text="毎日1回"),
                       dict(direction=_dir(code="0X0XXXXXXXXX0000", supplements=[dict(kind="5", text="毎日")]))):
            with self.subTest(fields=fields):
                item = _item(**fields, timings=["morning"])
                result = dose_schedule.expand_drug_schedule(item, instructions=[alternate])
                self.assertEqual(result["status"], "unresolved")
                self.assertIsNone(result["planned_doses"])
                self.assertEqual(dose_schedule.expand_drug_schedule(item)["planned_doses"], 28)
        item = _item(usage="1日1回朝食後", timings=["morning"])
        self.assertEqual(dose_schedule.expand_drug_schedule(item, instructions=[alternate])["planned_doses"], 14)
        self.assertIsNone(dose_schedule.expand_drug_schedule(dict(item, comment="毎日", interval_days=2))["planned_doses"])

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
        self.assertEqual(dose_schedule.expand_drug_schedule(_item(instructions=shared_insts), instructions=shared_insts)["planned_doses"], 28)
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


def _day(n):
    return f"2027-01-{n:02}"


def _plan(*rules, limit=366, **fields):
    row = _item(**{"starts_on": _day(4), "ends_on": _day(10), "timings": ["morning"], **fields})
    return dose_schedule.expand_drug_schedule(row, instructions=list(rules), max_days=limit)


def _step(a, b, **fields):
    return {"starts_on": _day(a), "ends_on": _day(b),
            "quantity": {"amount": "1", "unit": "錠", "basis": "product", "meaning": "single"}, **fields}


class CourseScheduleTests(TestCase):
    def test_daily_display_dates_and_slot_scope(self):
        for value, expected in [
            ({"pattern": "weekdays", "weekdays": ["mon", "wed"], "dose_days": 2}, [4, 6]),
            ({"pattern": "every_other_day"}, [4, 6, 8, 10]),
            ({"pattern": "specific_dates", "dates": [_day(8), _day(4)]}, [4, 8]),
        ]:
            with self.subTest(value=value):
                plan = _plan(_inst(value=value))
                self.assertEqual(plan["schedule"], [{"date": _day(n), "timings": ["morning"]} for n in expected])
                self.assertEqual((plan["dosing_days"], plan["planned_doses"]), (len(expected), len(expected)))
        am = dict(_inst(value={"pattern": "weekdays", "weekdays": ["mon", "wed"]}), timings=["morning"])
        plan = _plan(am, timings=["morning", "evening"], dose_days=7)
        self.assertEqual([d["timings"] for d in plan["schedule"]],
                         [["morning", "evening"] if i in (4, 6) else ["evening"] for i in range(4, 11)])
        self.assertEqual((plan["dosing_days"], plan["planned_doses"]), (7, 9))
        alternate = dict(_inst(value={"pattern": "every_other_day"}), starts_on=_day(5))
        self.assertEqual([d["date"] for d in _plan(alternate)["schedule"]], list(map(_day, [5, 7, 9])))
        self.assertIn("spacing_conflict", _plan(alternate, interval_days=2)["unresolved_reasons"])
        self.assertEqual(_plan(interval_days=2)["planned_doses"], 4)
        self.assertEqual(_plan(interval_days=2, starts_on="2026-12-31", ends_on="2027-01-02")["last_dose"]["date"], _day(2))

    def test_cycle_phase_bounds_and_limit(self):
        cycle = {"pattern": "cycle", "on_days": 7, "off_days": 7}
        for phase, days in (("on", [*range(4, 11), 18]), ("off", list(range(11, 18)))):
            rule = _inst(value=dict(cycle, phase=phase))
            plan = _plan(rule, ends_on=_day(18))
            self.assertEqual([d["date"] for d in plan["schedule"]], list(map(_day, days)))
            self.assertEqual(plan["planned_doses"], len(days))
            self.assertEqual(plan["first_dose"]["date"], _day(days[0]))
            self.assertEqual(plan["last_dose"]["date"], _day(days[-1]))
            self.assertEqual(plan["basis"]["days"][_day(4)][0]["kind"], "dose" if phase == "on" else "rest")
            short = _plan(rule, ends_on=_day(18), limit=10)
            self.assertTrue(short["truncated"])
            self.assertEqual(len(short["basis"]["days"]), 10)
            self.assertIsNone(short["planned_doses"])
            self.assertIsNone(short["last_dose"])
        self.assertEqual(_plan(rule)["planned_doses"], 0)
        for patch, end in [({}, 18), ({"phase": "unknown"}, 18), ({"phase": "on", "cycles": 1}, 18),
                           ({"phase": "on", "cycles": 2}, None), ({"phase": "off", "off_days": True}, 18)]:
            plan = _plan(_inst(value={**cycle, **patch}), ends_on=_day(end) if end else None)
            self.assertEqual((plan["schedule"], plan["planned_doses"], plan["first_dose"]), ([], None, None))

    def test_step_evidence_rest_gap_and_overlap(self):
        def staged(*steps, **fields):
            return _plan(_inst(value={"pattern": "titration", "steps": list(steps)}), ends_on=_day(9), **fields)
        steps = [_step(4, 5), _step(8, 9)]
        gap = staged(*steps)
        self.assertEqual(gap["basis"]["days"][_day(6)][0]["kind"], "gap")
        self.assertEqual([d["date"] for d in gap["schedule"]], list(map(_day, [4, 5, 8, 9])))
        self.assertIsNone(gap["planned_doses"])
        held = staged(*steps, holds=[{"starts_on": _day(6), "ends_on": _day(7)}])
        self.assertEqual(held["planned_doses"], 4)
        self.assertEqual(held["basis"]["days"][_day(6)][-1]["kind"], "rest")
        overlap = staged(_step(4, 6), _step(6, 9))
        self.assertEqual([e["step"] for e in overlap["basis"]["days"][_day(6)]], [1, 2])
        self.assertIn("step_overlap", overlap["unresolved_reasons"])
        self.assertIsNone(overlap["planned_doses"])
        partial = staged(_step(4, 5), {"quantity": steps[1]["quantity"], "days": 2})
        self.assertEqual(len(partial["schedule"]), 2)
        self.assertIn("step_period_unknown", partial["unresolved_reasons"])
        self.assertIsNone(partial["planned_doses"])
        alt = _inst(value={"pattern": "alternating", "steps": [
            {"quantity": steps[0]["quantity"], "timings": [t]} for t in ("morning", "evening")]})
        plan = _plan(alt, timings=["morning", "evening"])
        self.assertEqual([d["timings"] for d in plan["schedule"]], [["morning"], ["evening"]] * 3 + [["morning"]])

    def test_amount_notes_preserve_matching_timings(self):
        for note in ("1回1錠", "1回1錠服用", "1回1錠ずつ", "1回1錠ずつ服用",
                     "朝食後1錠服用", "1回1錠 朝食後", "1錠 1日1回", "1日1回 1錠ずつ",
                     "朝の残薬14錠", "水分摂取 1日1500mL", "前回残薬14錠", "12/1現在残薬14錠", "牛乳と2時間あけて服用"):
            with self.subTest(note=note):
                self.assertEqual(_plan(comment=note, usage="朝食後")["planned_doses"], 7)
        for note in ("朝1錠 夕1錠", "朝1錠・夕1錠", "朝食後1錠、夕食後1錠", "朝食後1錠 夕食後1錠",
                     "朝夕1錠ずつ", "朝夕食後1錠", "朝1錠ずつ 夕1錠ずつ", "1日2回 1錠ずつ",
                     "朝食後1錠、夕食後1錠服用", "1回1錠 朝夕食後", "1錠 1日2回"):
            with self.subTest(note=note):
                self.assertEqual(_plan(comment=note, usage="朝夕食後", timings=["morning", "evening"])["planned_doses"], 14)
        for note in ("朝食前1錠、夕食後1錠", "朝1錠 昼1錠", "朝1錠、夕1錠のみ", "1回1錠、夜8時に服用"):
            with self.subTest(note=note):
                self.assertIsNone(_plan(comment=note, usage="朝夕食後", timings=["morning", "evening"])["planned_doses"])

        every = ["morning", "noon", "evening"]
        self.assertEqual(_plan(comment="毎食後1錠", usage="毎食後", timings=every)["planned_doses"], 21)

    def test_dosing_comments_and_monitoring_notes(self):
        alternate = _inst(value={"pattern": "every_other_day"})
        for note in ("毎日朝8時に体温測定", "服用中は毎日血圧を測定", "血圧測定は毎日朝8時のみ", "血圧測定は毎日朝8時"):
            with self.subTest(note=note):
                self.assertEqual(_plan(alternate, comment=note)["planned_doses"], 4)
        for note in ("夕食後に1錠服用", "朝8時・夜8時に服用", "1日2回 1錠ずつ", "朝8時・夜8時",
                     "夕食後に1錠飲む", "夕食後に1錠飲んで", "夕食後に1錠服薬", "夕食後に飲む", "朝8時・夜8時に飲む",
                     "1日2回 朝8時・夜8時", "夕食後20時に服用", "朝・夜に服用", "食前に服用", "空腹時に服用",
                     "夕食後に半錠服用", "夕食後に1回服用", "分2 1錠ずつ", "分2 1錠服用",
                     "1回1錠 夕食後", "1錠 夕食後", "1回1錠 1日2回", "1錠ずつ 夕食後に服用",
                     "1錠 1日2回 夕食後", "1回1錠 20時", "朝の残薬14錠、1回1錠 夕食後",
                     "血圧測定は毎日朝8時のみ、夕食後に1錠服用", "毎日朝8時に体温測定、1日2回 1錠ずつ"):
            with self.subTest(note=note):
                result = _plan(usage="朝食後", comment=note, per_day=1)
                self.assertIsNone(result["planned_doses"])
                self.assertIsNone(result["first_dose"])
        for note in ("朝1錠のみ", "朝1錠だけ", "朝1錠のみ服用", "朝1錠服用", "朝1錠を飲む"):
            with self.subTest(note=note):
                self.assertIsNone(_plan(comment=note, usage="朝夕食後", timings=["morning", "evening"])["planned_doses"])
        self.assertEqual(_plan(comment="朝１錠、夕１錠、一包化", timings=["morning", "evening"])["planned_doses"], 14)
        self.assertEqual(_plan(comment="朝食後に飲む", usage="朝食後")["planned_doses"], 7)
        self.assertEqual(_plan(comment="1/10まで服用")["planned_doses"], 7)
        self.assertIsNone(_plan(comment="1/11まで服用")["planned_doses"])

    def test_explicit_daily_is_checked_against_the_expanded_days(self):
        alternate = _inst(value={"pattern": "every_other_day"})
        for fields in (dict(comment="毎日服用してください"), dict(usage="【分１ 毎日朝食後服用】")):
            result = _plan(alternate, **fields)
            self.assertIn("free_text_non_daily", result["unresolved_reasons"])
            self.assertEqual(result["schedule"], [])
            self.assertIsNone(result["planned_doses"])
        self.assertEqual(_plan(alternate, comment="毎日体温測定")["planned_doses"], 4)
        pending = dict(_inst(value={"pattern": "daily"}), status="pending", starts_on=_day(6), timings=["morning"])
        partial = _plan(pending, usage="毎日朝食後")
        self.assertEqual([d["date"] for d in partial["schedule"]], [_day(4), _day(5)])
        self.assertEqual(partial["unresolved_reasons"], ["schedule_unconfirmed"])
        self.assertIsNone(partial["planned_doses"])
        amount = _step(4, 6)["quantity"]
        for value in (dict(pattern="alternating", steps=[dict(quantity=amount), dict(quantity=dict(amount, amount="2"))]),
                      dict(pattern="titration", steps=[_step(4, 6), _step(7, 10)])):
            self.assertEqual(_plan(_inst(value=value), usage="毎日朝食後")["planned_doses"], 7)

    def test_every_step_must_fit_the_instruction_slots(self):
        for pattern in ("alternating", "titration"):
            for invalid in (["noon"], ["morning", "noon"]):
                with self.subTest(pattern=pattern, invalid=invalid):
                    steps = [_step(4, 5, timings=["morning"]), _step(6, 7, timings=invalid)]
                    if pattern == "alternating":
                        steps = [dict(quantity=s["quantity"], timings=s["timings"]) for s in steps]
                    rule = dict(_inst(value={"pattern": pattern, "steps": steps, "dose_days": 4}),
                                timings=["morning"])
                    plan = _plan(rule, timings=["morning", "evening"], ends_on=_day(7))
                    self.assertIn("step_timings_unresolved", plan["unresolved_reasons"])
                    self.assertIsNone(plan["planned_doses"])
                    self.assertEqual([d["timings"] for d in plan["schedule"]], [["evening"]] * 4)

    def test_unresolved_confirmed_rule_only_blocks_its_own_period_and_slot(self):
        daily = _inst(value={"pattern": "daily"})
        for value in ({"pattern": "cycle", "on_days": 7, "off_days": 7},
                      {"pattern": "weekdays", "weekdays": ["wed", "thu"], "dose_days": 1}):
            rule = dict(_inst(value=value), starts_on=_day(6), ends_on=_day(8), timings=["morning"])
            plan = _plan(daily, rule, timings=["morning", "evening"])
            self.assertIsNone(plan["planned_doses"])
            self.assertEqual([d["timings"] for d in plan["schedule"]],
                             [["evening"] if 6 <= n <= 8 else ["morning", "evening"] for n in range(4, 11)])
            self.assertIn({"kind": "check", "timings": ["morning"]}, plan["basis"]["days"][_day(6)])

    def test_reversed_line_bound_keeps_only_explicit_instruction_side(self):
        daily = dict(_inst(value={"pattern": "daily"}), starts_on=_day(1), ends_on=_day(20))
        alt = dict(_inst(value={"pattern": "every_other_day"}), timings=["morning"])
        for field, boundary, blocked in [("starts_on", 12, range(12, 21)), ("ends_on", 2, range(1, 3))]:
            with self.subTest(field=field):
                plan = _plan(daily, dict(alt, **{field: _day(boundary)}), timings=["morning", "evening"])
                self.assertIn("end_before_start", plan["unresolved_reasons"])
                self.assertIsNone(plan["planned_doses"])
                self.assertEqual(plan["schedule"], [
                    {"date": _day(n), "timings": ["evening"] if n in blocked else ["morning", "evening"]}
                    for n in range(1, 21)])

    def test_reversed_derived_bound_preserves_explicit_start_and_unrelated_timings(self):
        daily = dict(_inst(value={"pattern": "daily"}), starts_on=_day(1), ends_on=_day(20))
        for value, reason in [
                ({"pattern": "titration", "steps": [_step(4, 6), _step(8, 10)]}, "step_outside_period"),
                ({"pattern": "specific_dates", "dates": [_day(5), _day(8)]}, "non_daily_schedule:specific_dates")]:
            with self.subTest(pattern=value["pattern"]):
                rule = dict(_inst(value=value), starts_on=_day(12), timings=["morning"])
                plan = _plan(daily, rule, ends_on=None, timings=["morning", "evening"])
                self.assertIn(reason, plan["unresolved_reasons"])
                self.assertIsNone(plan["planned_doses"])
                self.assertEqual([d["timings"] for d in plan["schedule"]],
                                 [["morning", "evening"]] * 11 + [["evening"]] * 9)

    def test_hold_prevents_only_consecutive_end_inference(self):
        holds = [{"starts_on": _day(6), "ends_on": _day(7)}]
        for fields in ({"consecutive_days": 7}, {"days_kind": "consecutive_days", "days": 7}):
            plan = _plan(ends_on=None, holds=holds, **fields)
            self.assertIn("end_missing", plan["unresolved_reasons"])
            self.assertEqual((plan["ends_on"], plan["planned_doses"], plan["schedule"]), (None, None, []))
        for fields in ({"ends_on": _day(10)}, {"ends_on": None, "calendar_days": 7}):
            plan = _plan(holds=holds, **fields)
            self.assertIn("schedule_overlap", plan["unresolved_reasons"])
            self.assertEqual(plan["basis"]["courses"][0]["ends_on"], _day(10))
            self.assertEqual([d["date"] for d in plan["schedule"]], [_day(n) for n in (4, 5, 8, 9, 10)])
        outside = [{"starts_on": _day(11), "ends_on": _day(12)}]
        self.assertEqual(_plan(ends_on=None, consecutive_days=7, holds=outside)["planned_doses"], 7)

    def test_derived_end_requires_matching_start_and_day_kind(self):
        alt = _inst(value={"pattern": "every_other_day"})
        shifted = dict(alt, starts_on=_day(5))
        for rules, fields in [((), {"interval_days": 2, "consecutive_days": 7}),
                              ((alt,), {"days_kind": "consecutive_days", "days": 7}),
                              ((shifted,), {"consecutive_days": 7}), ((shifted,), {"calendar_days": 7})]:
            plan = _plan(*rules, ends_on=None, **fields)
            self.assertIn("end_missing", plan["unresolved_reasons"])
            self.assertEqual((plan["ends_on"], plan["planned_doses"]), (None, None))
        for rule, kind, count in [(alt, "calendar_days", 4), (_inst(value={"pattern": "daily"}), "consecutive_days", 7)]:
            plan = _plan(rule, ends_on=None, **{kind: 7})
            self.assertEqual((plan["ends_on"], plan["planned_doses"]), (_day(10), count))
            self.assertEqual(plan["basis"]["end_derivation"], kind)
            self.assertEqual(plan["basis"]["courses"][0]["end_derivation"], kind)
        own = dict(shifted, value=dict(alt["value"], calendar_days=3))
        self.assertEqual(_plan(own, ends_on=None, consecutive_days=7)["planned_doses"], 2)

    def test_coincident_sources_pending_and_interruption(self):
        daily = _inst(value={"pattern": "daily"})
        off = _inst(value={"pattern": "cycle", "on_days": 1, "off_days": 1, "phase": "off"})
        for other in (off, copy.deepcopy(daily)):
            plan = _plan(daily, other)
            self.assertEqual([e["source"] for e in plan["basis"]["days"][_day(4)]], [1, 2])
            self.assertIn("schedule_overlap", plan["unresolved_reasons"])
            self.assertIsNone(plan["planned_doses"])
        pending = dict(daily, status="pending", starts_on=_day(6), timings=["morning"])
        plan = _plan(pending, timings=["morning", "evening"])
        self.assertEqual(plan["schedule"][-1]["timings"], ["evening"])
        self.assertIsNone(plan["planned_doses"])
        stopped = _plan(daily, interruptions=[{"starts_on": _day(7)}])
        self.assertEqual(len(stopped["schedule"]), 3)
        self.assertIsNone(stopped["last_dose"])
        self.assertIsNone(stopped["planned_doses"])

    def test_uncertain_counts_and_invalid_sources_do_not_fill(self):
        weekdays = {"pattern": "weekdays", "weekdays": ["mon", "wed"]}
        for value in (dict(weekdays, dose_days=1), dict(weekdays, dose_days=3), dict(weekdays, weekdays=["mon", "mon"]),
                      dict(weekdays, start_basis="unknown"), dict(weekdays, dose_days=True),
                      {"pattern": "specific_dates", "dates": [_day(4)] * 2},
                      {"pattern": "cycle", "phase": "on", "on_days": 1, "off_days": 0}):
            plan = _plan(_inst(value=value))
            self.assertEqual((plan["schedule"], plan["planned_doses"], plan["dosing_days"]), ([], None, None))
        self.assertIsNone(_plan(_inst(value=weekdays), ends_on=None, days=7)["planned_doses"])
        self.assertIsNone(_plan(_inst(value=weekdays), dose_days=1)["planned_doses"])
        self.assertIsNone(_plan(_inst(value=weekdays), unreadable_instructions=True)["planned_doses"])

    def test_targeting_is_pure_and_exclusions_stay_separate(self):
        rows = [_item(position=i, rp_no=i, line_kind=kind) for i, kind in enumerate(
            ("regular", "regular", "prn", "injection", "topical"), 1)]
        rules = [_inst(value={"pattern": "every_other_day"}, scope="rp")]
        before = copy.deepcopy((rows, rules))
        plans = dose_schedule.expand_prescription_schedules(rows, instructions=rules)
        self.assertEqual([p["planned_doses"] for p in plans], [28, 56, None, None, None])
        self.assertEqual((rows, rules), before)
        self.assertFalse(any(_FORBIDDEN.intersection(p) for p in plans))

    def test_disjoint_periods_and_explicit_hold_evidence(self):
        a = dict(_inst(value={"pattern": "daily"}), ends_on=_day(5))
        b = dict(_inst(value={"pattern": "daily"}), starts_on=_day(8))
        gap = _plan(a, b)
        self.assertIn("schedule_gap", gap["unresolved_reasons"])
        self.assertEqual(len(gap["schedule"]), 5)
        self.assertEqual(_plan(a, b, holds=[{"starts_on": _day(6), "ends_on": _day(7)}])["planned_doses"], 5)
        daily = _plan(a, b, usage="毎日朝食後", holds=[{"starts_on": _day(6), "ends_on": _day(7)}])
        self.assertIn("free_text_non_daily", daily["unresolved_reasons"])
        self.assertIsNone(daily["planned_doses"])
        self.assertEqual(daily["schedule"], [])
        conflict = _plan(a, b, holds=[{"starts_on": _day(5), "ends_on": _day(7)}])
        self.assertIn("schedule_overlap", conflict["unresolved_reasons"])
        self.assertIsNone(conflict["planned_doses"])

    def test_master_count_is_checked_even_without_stored_per_day(self):
        line = _item(direction=_dir("1022000000000000"), usage="１日２回　１２時間毎　服用",
                     per_day=None, timings=[], started_on=_day(4))
        rule = _inst(value={"pattern": "daily", "calendar_days": 7, "dose_days": 7})
        self.assertTrue(dose_schedule.fits_calendar_days(line, [rule], [], 7))
        self.assertFalse(dose_schedule.fits_calendar_days(dict(line, comment="夕食後"), [rule], [], 7))
        self.assertFalse(dose_schedule.fits_calendar_days(dict(line, usage=["朝"]), [rule], [], 7))

    def test_comments_compare_timing_phrases_without_inferring_a_schedule(self):
        fields = dict(timings=["morning", "evening"])
        for comment in ("朝のみ", "朝食後、遮光", "初日は夕から", "1/8まで", "服薬休止", "月水金",
                        "週３回", "疼痛時頓服", "薬袋に曜日を印字、月・水・金のみ服用",
                        "月のみ 食前", "月のみ　起床時", "月のみ・食前", "火だけ 食後", "朝食後 木に服用",
                        "一包化 月のみ 食前", "遮光　月のみ 食前", "食間 月のみ", "食直前 月のみ",
                        "食直後 木に服用", "空腹時 月のみ", "就寝時 月のみ", "1日1回 月のみ",
                        "1回1錠 月のみ", "※月のみ 食前", "内服　日だけ 夕食後", "確認後 月 のみ 食前"):
            with self.subTest(comment=comment):
                plan = _plan(comment=comment, **fields)
                self.assertIsNone(plan["planned_doses"])
                self.assertIsNone(plan["first_dose"])
        for comment in ("来週受診", "曜日印字", "生年月日確認", "頓服と別包", "朝１錠、夕１錠、一包化",
                        "朝、夕食後、遮光", "1/10まで", "日付・曜日を印字", "外泊は1日だけ", "受診日のみ持参",
                        "外泊は1 日だけ", "服用日のみ印字", "内服日のみ印字"):
            with self.subTest(comment=comment):
                self.assertEqual(_plan(comment=comment, **fields)["planned_doses"], 14)
        self.assertEqual(_plan(comment="朝食後、遮光")["planned_doses"], 7)
        self.assertEqual(_plan(comment="初日は夕から", first_timing="evening", **fields)["planned_doses"], 13)
        self.assertIsNone(_plan(comment="1/10まで", ends_on=None, calendar_days=7)["planned_doses"])

    def test_weekly_and_monthly_notes_cannot_be_counted_as_daily(self):
        for note in ("分1 月のみ 食前", "分１ 日のみ服用", "分３木だけ", "食直後木に服用", "朝食直前月のみ",
                     "1日1回月のみ", "寝る前月のみ", "毎食後１錠月のみ", "週に1回服用", "1週間に1回",
                     "4週に1回", "１週間で１回", "週に三日", "月1回", "月に１回", "２か月毎", "平日のみ服用",
                     "月〜金 朝食後", "月～金のみ服用", "月から金まで服用", "祝日は休み", "休日以外は内服"):
            with self.subTest(note=note):
                plan = _plan(comment=note)
                self.assertIsNone(plan["planned_doses"])
                self.assertIn("free_text_non_daily", plan["unresolved_reasons"])
        for note in ("12月1日受診", "月〜金を印字", "平日を印字", "水だけで服用", "水のみで服用"):
            with self.subTest(note=note):
                self.assertEqual(_plan(comment=note)["planned_doses"], 7)

    def test_unresolved_frequencies_and_explicit_iso_end_in_comments(self):
        for note in ("週1〜2回", "週2〜3日", "月二〜三回", "週1", "週に２", "奇数日", "偶数日", "3日ごと",
                     "毎週月 朝食後", "毎週日 夕食後", "毎週火 起床時", "週に数回", "月1、2回", "3日に1度",
                     "月 朝食後", "日 夕食後", "月1、2回服用", "月1、2回 朝食後", "金 就寝前",
                     "月 食直前", "金 食直後", "日 食事中", "水 食２時間後", "一包化 火 食直後",
                     "2日おき", "12日ごと", "三日毎", "２〜３日毎", "週末のみ", "1滴月のみ", "1枚月のみ",
                     "朝食後5mg月のみ", "2027-01-11まで", "2027-01-09まで", "2027-01-09から"):
            with self.subTest(note=note):
                plan = _plan(comment=note)
                self.assertIsNone(plan["planned_doses"])
                self.assertIn("free_text_non_daily", plan["unresolved_reasons"])
        for note in ("水のみで服用してください", "分包紙に平日を印字", "12月1回受診", "2027-01-10まで",
                     "3日に38度の発熱", "毎日 朝食後", "翌日 朝食後", "1日 朝食後"):
            with self.subTest(note=note):
                self.assertEqual(_plan(comment=note)["planned_doses"], 7)

    def test_week_count_and_exact_interval_require_the_same_recorded_schedule(self):
        mwf = _inst(value={"pattern": "weekdays", "weekdays": ["mon", "wed", "fri"]})
        self.assertEqual(_plan(mwf, comment="週3回 月水金")["planned_doses"], 3)
        for note in ("週1回 月水金", "週3回 火木土", "週3回 月水金 夕食後", "毎週月 朝食後"):
            self.assertIsNone(_plan(mwf, comment=note)["planned_doses"])
        self.assertIsNone(_plan(mwf, comment="週3回 月水金", timings=["morning", "evening"])["planned_doses"])
        self.assertEqual(_plan(interval_days=3, comment="3日ごと")["planned_doses"], 3)
        self.assertIsNone(_plan(interval_days=3, comment="3日おき")["planned_doses"])
        self.assertIsNone(_plan(interval_days=2, comment="3日ごと")["planned_doses"])

    def test_last_dose_note_requires_the_recorded_timing(self):
        fields = dict(timings=["morning", "evening"], comment="最終日は朝まで")
        self.assertEqual(_plan(**fields, last_timing="morning")["planned_doses"], 13)
        self.assertIsNone(_plan(**fields)["planned_doses"])
        self.assertIsNone(_plan(**fields, last_timing="evening")["planned_doses"])
        self.assertIsNone(_plan(comment="最終日は朝から", last_timing="morning")["planned_doses"])

    def test_labels_and_spacing_in_comments_do_not_change_the_dosing_days(self):
        fields = dict(timings=["morning", "evening"])
        for text in ("服用年月日を印字", "調剤年月日を印刷", "生年月日を確認"):
            with self.subTest(printing=text):
                self.assertEqual(_plan(comment=text, **fields)["planned_doses"], 14)
        for text in ("隔日服用", "隔日に服用", "１日おきに内服する"):
            with self.subTest(alternate=text):
                self.assertEqual(_plan(comment=text, interval_days=2, **fields)["planned_doses"], 8)
                self.assertIsNone(_plan(comment=text, **fields)["planned_doses"])
        weekend = _inst(value={"pattern": "weekdays", "weekdays": ["sat", "sun"]})
        sat = _inst(value={"pattern": "weekdays", "weekdays": ["sat"]})
        for text in ("土曜 日曜", "土曜日・日曜日", "土曜 日曜日に服用", "土日"):
            with self.subTest(weekend=text):
                self.assertIsNone(_plan(sat, comment=text, **fields)["planned_doses"])
                self.assertEqual(_plan(weekend, comment=text, **fields)["planned_doses"], 4)
        self.assertEqual(_plan(sat, comment="土曜日", **fields)["planned_doses"], 2)
        self.assertIsNone(_plan(comment="服用年月日を印字、月水金", **fields)["planned_doses"])

    def test_comment_spacing_requires_the_same_rule_for_every_timing(self):
        fields = dict(timings=["morning", "evening"])
        alt = _inst(value={"pattern": "every_other_day"})
        mwf = _inst(value={"pattern": "weekdays", "weekdays": ["mon", "wed", "fri"]})
        for comment, rule, count in (("隔日", alt, 8), ("１日おき", alt, 8), ("月、水、金", mwf, 6),
                                     ("月水金のみ服用", mwf, 6), ("毎週月曜・水曜・金曜", mwf, 6), ("月 水 金のみ", mwf, 6)):
            with self.subTest(comment=comment):
                self.assertEqual(_plan(rule, comment=comment, **fields)["planned_doses"], count)
                for mismatch in (dict(rule, timings=["morning"]), dict(rule, status="pending"),
                                 _inst(value={"pattern": "weekdays", "weekdays": ["mon", "wed"]})):
                    self.assertIsNone(_plan(mismatch, comment=comment, **fields)["planned_doses"])

    def test_calendar_note_does_not_require_doses_on_rest_days(self):
        mwf = dict(_inst(value={"pattern": "weekdays", "weekdays": ["mon", "wed", "fri"]}), ends_on=_day(8))
        # 1/4～10 の末尾は土日。金曜まであれば全服用日を照合できる。
        self.assertEqual(_plan(mwf, comment="月水金")["planned_doses"], 3)
        for rule in (dict(mwf, starts_on=_day(5)), dict(mwf, ends_on=_day(7))):
            self.assertIsNone(_plan(rule, comment="月水金")["planned_doses"])
        rule = _inst(value={"pattern": "every_other_day"})
        for period, count in ((14, 7), (28, 14), (7, None)):
            with self.subTest(period=period):
                item = dict(rule, value=dict(rule["value"], calendar_days=period))
                plan = _plan(item, ends_on=None, days=14, comment="隔日")
                self.assertEqual(plan["planned_doses"], count)

    def test_alternate_day_supplement_and_comment_reject_a_short_schedule_alike(self):
        alt = dict(_inst(value={"pattern": "every_other_day"}), ends_on=_day(6))
        item = dict(direction=_dir(supplements=[{"kind": "3", "text": "隔日"}]),
                    timings=["morning", "evening"], usage=_BID_NAME)
        self.assertIsNone(_plan(alt, **item)["planned_doses"])
        self.assertEqual(_plan(dict(alt, ends_on=_day(10)), **item)["planned_doses"], 8)
        item["direction"]["supplements"][0]["text"] = "隔日に服用"
        self.assertEqual(_plan(dict(alt, ends_on=_day(10)), **item)["planned_doses"], 8)
        self.assertIsNone(_plan(**item)["planned_doses"])

    def test_titration_shorter_than_calendar_retains_only_the_known_days(self):
        value = {"pattern": "titration", "steps": [_step(4, 5), _step(6, 8)], "calendar_days": 7}
        plan = _plan(_inst(value=value), starts_on=None, ends_on=None)
        self.assertEqual([row["date"] for row in plan["schedule"]], list(map(_day, range(4, 9))))
        self.assertIn("days_end_conflict", plan["unresolved_reasons"])
        self.assertIsNone(plan["planned_doses"])
        self.assertIsNone(plan["last_dose"])

    def test_registered_course_limits_and_explicit_spacing_are_preserved(self):
        event = {"position": 3, "confirmation": "confirmed", "starts_on": _day(4), "ends_on": _day(10),
                 "first_timing": "evening", "last_timing": "morning"}
        line = _item(position=3, starts_on=_day(4), ends_on=_day(10), interval_days=2, comment="隔日")
        result, = dose_schedule.expand_prescription_schedules([line], medication_changes=[event])
        self.assertEqual((result["planned_doses"], result["dosing_days"]), (6, 4))
        mismatched, = dose_schedule.expand_prescription_schedules([line], medication_changes=[dict(event, ends_on=_day(8))])
        self.assertIsNone(mismatched["planned_doses"])
        self.assertIn("schedule_boundary_unconfirmed", mismatched["unresolved_reasons"])

    def test_limits_and_boundary_timings(self):
        dates = [f"2028-{month:02}-{day:02}" for month in (1, 3) for day in range(1, 32)]
        for size, count in ((60, 60), (61, None)):
            plan = _plan(_inst(value={"pattern": "specific_dates", "dates": dates[:size]}), starts_on=None, ends_on=None)
            self.assertEqual(plan["planned_doses"], count)
        for size, count in ((20, 20), (21, None)):
            steps = [_step(n, n) for n in range(1, size + 1)]
            plan = _plan(_inst(value={"pattern": "titration", "steps": steps}), starts_on=None, ends_on=None)
            self.assertEqual(plan["planned_doses"], count)
        rule = _inst(value={"pattern": "every_other_day"})
        plan = _plan(rule, timings=["morning", "evening"], first_timing="evening", last_timing="morning")
        self.assertEqual((plan["planned_doses"], plan["dosing_days"]), (6, 4))
        self.assertIsNone(_plan(rule, ends_on=_day(9), last_timing="morning")["planned_doses"])
        self.assertTrue(_plan(_inst(value={"pattern": "every_other_day", "calendar_days": 5}),
                              starts_on="9999-12-30", ends_on=None)["truncated"])

    def _assert_not_daily(self, note):
        plan = _plan(comment=note)
        self.assertEqual((plan["status"], plan["planned_doses"], plan["first_dose"]), ("unresolved", None, None))

    def test_one_day_on_one_day_off_comment_is_not_counted_as_daily(self):
        self._assert_not_daily("１日服用１日休み")

    def test_seven_days_on_seven_days_off_comment_is_not_counted_as_daily(self):
        self._assert_not_daily("7日服用7日休止")
        self._assert_not_daily("服薬は７日間内服後、７日間休止")
        for note in ("７日投与７日休み", "７日間服用した後７日間休み", "７日投与７日休薬",
                     "7日間服用後は7日休止", "7日間服用、次の7日間は休み", "三日間は休薬",
                     "7日投与7日お休み", "7日服用7日休", "７日服用７日休んで"):
            self._assert_not_daily(note)

    def test_cycle_notice_must_agree_with_the_confirmed_pattern_for_all_timings(self):
        cycle = _inst(value={"pattern": "cycle", "on_days": 7, "off_days": 7, "phase": "on"})
        for text in ("7日服用7日休止", "７日服用・７日休薬", "１週間内服、１週間休み", "朝食後7日服用7日休薬"):
            with self.subTest(text=text):
                for phase, count in (("on", 8), ("off", 7)):
                    cycle["value"]["phase"] = phase
                    self.assertEqual(_plan(cycle, comment=text, ends_on=_day(18))["planned_doses"], count)
                for rule in (_inst(value={"pattern": "daily"}), _inst(value={"pattern": "every_other_day"}),
                             dict(cycle, timings=["morning"]), dict(cycle, value=dict(cycle["value"], off_days=6))):
                    plan = _plan(rule, comment=text, timings=["morning", "evening"], ends_on=_day(18))
                    self.assertIn("free_text_non_daily", plan["unresolved_reasons"])
                    self.assertIsNone(plan["planned_doses"])

    def test_repeated_cycle_needs_every_day_and_the_same_phase(self):
        on = _inst(value={"pattern": "cycle", "on_days": 3, "off_days": 2, "phase": "on"})
        first = dict(on, ends_on=_day(6))
        rest = dict(on, starts_on=_day(7), value=dict(on["value"], phase="off"))
        note = "３日内服後に２日休む"
        self.assertEqual(_plan(first, rest, comment=note)["planned_doses"], 5)
        for second in (dict(on, starts_on=_day(7)), dict(rest, starts_on=_day(8))):
            self.assertIn("free_text_non_daily", _plan(first, second, comment=note)["unresolved_reasons"])

    def test_one_day_on_one_day_off_can_confirm_an_entered_two_day_interval(self):
        note = "１日服用１日休み"
        for plan in (_plan(comment=note, interval_days=2),
                     _plan(_inst(value={"pattern": "every_other_day"}), comment=note)):
            self.assertEqual(plan["planned_doses"], 4)

    def test_end_notice_uses_the_instruction_end_and_not_the_original_row_end(self):
        daily = dict(_inst(value={"pattern": "daily"}), ends_on=_day(8))
        for note in ("1/8で終了", "１月８日まで", "2027-01-08で終了"):
            for end in (None, _day(10)):
                with self.subTest(note=note, row_end=end):
                    self.assertEqual(_plan(daily, comment=note, ends_on=end)["planned_doses"], 5)
        self.assertIsNone(_plan(daily, comment="1/10で終了")["planned_doses"])
        computed = _inst(value={"pattern": "daily", "calendar_days": 5})
        self.assertIsNone(_plan(computed, ends_on=None, comment="1/8で終了")["planned_doses"])

    def test_dated_instruction_applies_when_splitting_without_a_structured_schedule(self):
        row = dict(started_on=_day(4), ended_on=_day(10), days=7, comment="1/8で終了", timings=["morning"])
        self.assertFalse(dose_schedule.fits_calendar_days(row, [], ["morning"], 4))
        self.assertTrue(dose_schedule.fits_calendar_days(row, [], ["morning"], 5))
        self.assertFalse(dose_schedule.fits_calendar_days(dict(row, comment="7日服用7日休止"), [], ["morning"], 5))
        self.assertTrue(dose_schedule.fits_calendar_days(dict(row, comment="受付終了"), [], ["morning"], 5))

    def test_visit_and_pharmacy_closure_notices_keep_the_daily_schedule(self):
        for note in ("来週受診", "薬局は7日休み", "薬局は日曜休み", "薬局は1/3まで休み",
                     "薬局は土日休み", "薬局は1週間休み", "デイサービスは7日休み", "7日間休まず服用", "1月3日休診"):
            with self.subTest(note=note):
                plan = _plan(comment=note)
                self.assertEqual((plan["status"], plan["planned_doses"]), ("resolved", 7))

    def test_duration_in_a_note_does_not_expand_to_every_prescribed_day(self):
        for text in ("1/4から3日間", "3日間は服用", "朝食後3日間内服", "3日間のみ服用", "3日間だけ内服"):
            with self.subTest(text=text):
                self.assertIsNone(_plan(comment=text)["planned_doses"])

    def test_each_morning_is_a_timing_but_a_measurement_is_not_a_dose(self):
        for text, count in (("毎朝食後", 7), ("毎夕食後", None), ("毎夕食後に血圧測定", 7)):
            with self.subTest(text=text):
                self.assertEqual(_plan(comment=text)["planned_doses"], count)

    def test_timing_before_end_date_is_checked_with_the_same_daily_rules(self):
        for text, count in (("朝食後1/10まで", 7), ("1/10まで服用してください", 7),
                            ("夕食後1/10まで", None), ("朝食後1/9まで", None)):
            with self.subTest(text=text):
                self.assertEqual(_plan(comment=text)["planned_doses"], count)
                direction = {"form": "1", "supplements": [{"kind": "5", "text": text}]}
                self.assertEqual(_plan(direction=direction)["planned_doses"], count)

    def test_stated_finish_date_must_match_the_recorded_end(self):
        for text in ("1/8終了", "１月８日に終了", "2027-01-08で終了", "1/8で服用終了", "1月8日投与を終了"):
            with self.subTest(text=text):
                self.assertIsNone(_plan(comment=text)["planned_doses"])
                self.assertEqual(_plan(comment=text, ends_on=_day(8))["planned_doses"], 5)
        matched = _plan(comment="1/8で終了", ends_on=_day(8))
        self.assertEqual((matched["status"], matched["planned_doses"], matched["ends_on"]), ("resolved", 5, _day(8)))
        mismatched = _plan(comment="1/8で終了")
        self.assertEqual((mismatched["status"], mismatched["planned_doses"], mismatched["ends_on"]),
                         ("unresolved", None, _day(10)))

    def test_no_inferred_phase_or_end_from_issue_or_dispensing(self):
        rule = _inst(value={"pattern": "every_other_day"})
        for fields, reason in [({"starts_on": None, "issued_on": _day(4)}, "issue_day_not_start"),
                               ({"ends_on": None, "dose_days": 4}, "dose_days_without_end"),
                               ({"interval_days": True}, "invalid_interval_days"),
                               ({"interval_days": 32}, "invalid_interval_days")]:
            plan = _plan(rule, **fields)
            self.assertIsNone(plan["planned_doses"])
            self.assertIn(reason, plan["unresolved_reasons"])
        self.assertEqual(_plan(rule, direction={"form": "1", "supplements": None})["planned_doses"], 4)
        self.assertEqual(_plan(rule, direction={"form": "1", "supplements": [{"kind": "3", "text": "隔日"}]})["planned_doses"], 4)
        self.assertIsNone(_plan(rule, direction={"form": "1", "supplements": [{"kind": "3", "text": "隔日、途中中止"}]})["planned_doses"])
