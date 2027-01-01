"""紙の特殊日程を転記するまでの残薬換算・継続案。すべて合成の処方。"""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from homecare_records import InvalidFields
from homecare_store import Conflict
from pharmacy_carryover_evidence import Evidence
import pharmacy_regular_continuation as continuation
from pharmacy_residual_adjustments import conversion_courses
from pharmacy_residuals import _plan, day_reasons
from pharmacy_rp_split_plan import _amount
from pharmacy_rp_split_review import _check_shortening


HOLD = "paper_schedule_untranscribed"


def _rx(text="隔日"):
    lines = [{"rp_no": n, "position": n, "line_kind": "regular", "daily_quantity": 1, "quantity_unit": "錠",
              "days": 14, "direction": {"form": "1", "supplements": []},
              "drug_code": f"99999999{n}", "code_system": "mhlw_medicine"} for n in (1, 2)]
    original = [{"origin_position": n, "origin_key": f"synthetic-{n}", "drug_code": line["drug_code"],
                 "code_system": line["code_system"]} for n, line in enumerate(lines, 1)]
    original[0]["usage_supplements"] = [{"kind": "5", "text": text}]
    return {"lines": lines, "paper_origin": {"lines": original, "trace": {"row_ids": [1, 2], "excluded": []}},
            "instructions": [], "prescription_kind": "regular", "issued_on": "2026-12-28", "patient_id": 1,
            "version": 1, "prescription_id": 1}


def test_untranscribed_only_on_original_line():
    for text in ("隔日", "１日おき", "２日に１回", "休 薬", "漸減", "交互"):
        rx = _rx(text)
        original = deepcopy(rx)
        assert day_reasons(rx, proposed_days=21) == [HOLD, ""]
        assert rx == original
        rx["lines"].reverse()
        trace = rx["paper_origin"]["trace"]
        trace["row_ids"] = [2, 1]
        assert day_reasons(rx) == ["", HOLD]
        trace.update(row_ids=[2, None], excluded=[1])
        assert day_reasons(rx) == ["", ""]
    for text in ("１日に１回", "毎日", "一包化", "1日ごと"):
        assert day_reasons(_rx(text)) == ["", ""]
    rx = _rx()
    del rx["paper_origin"]["trace"]
    assert day_reasons(rx) == [HOLD, ""]
    rx["lines"][1].update(drug_code=rx["lines"][0]["drug_code"])
    assert day_reasons(rx) == ["", ""]
    del rx["paper_origin"]
    assert day_reasons(rx) == ["", ""]
    rx["copy_origin"] = {"kind": "previous_do"}
    assert day_reasons(rx) == ["", ""]


class PaperScheduleNoticeTests(TestCase):
    def test_written_duration_cannot_be_silently_extended_to_the_entire_course(self):
        for text in ("1/10から7日間", "１月１０日から１週間", "7日間は服用", "朝食後7日間内服"):
            with self.subTest(text=text):
                rx = _rx(text)
                self.assertEqual(day_reasons(rx), [HOLD, ""])
                del rx["paper_origin"]
                rx["lines"][0]["comment"] = text
                self.assertEqual(day_reasons(rx), ["schedule", ""])

    def test_on_off_day_source_notes_hold_only_the_untranscribed_drug(self):
        for text in ("１日服用１日休み", "7日服用7日休止"):
            with self.subTest(text=text):
                rx = _rx(text)
                original = deepcopy(rx)
                self.assertEqual(day_reasons(rx, proposed_days=21), [HOLD, ""])
                self.assertEqual(rx, original)

    def test_visit_and_pharmacy_closure_source_notes_do_not_hold(self):
        for text in ("来週受診", "薬局は7日休み", "14日間休まず服用", "1月3日休診", "1/31までに受診",
                     "次回1/31までに受診", "1/31までに再診"):
            with self.subTest(text=text):
                self.assertEqual(day_reasons(_rx(text)), ["", ""])

    def test_cycle_lengths_and_start_side_must_be_confirmed_for_the_original_drug(self):
        for note in ("7日服用7日休止", "7日服用、7日休薬", "朝食後7日服用7日休薬"):
            rx = _rx(note)
            row = rx["lines"][0]
            row.update(started_on="2027-01-01", ended_on="2027-01-14", timings=["morning"])
            row["direction"]["supplements"] = [{"kind": "5", "text": note}]
            self.assertEqual(day_reasons(rx), [HOLD, ""])
            row["direction"]["supplements"] = []
            value = {"pattern": "cycle", "on_days": 7, "off_days": 7, "phase": "on"}
            rule = {"kind": "schedule", "targets": [{"scope": "rp", "number": 1}],
                    "status": "confirmed", "value": value}
            rx["instructions"] = [rule]
            self.assertEqual(day_reasons(rx), ["schedule", ""])
            for change in ({"on_days": 1}, {"off_days": 6}, {"phase": "unknown"}):
                with self.subTest(note=note, change=change):
                    rule["value"] = dict(value, **change)
                    self.assertEqual(day_reasons(rx), [HOLD, ""])

    def test_repeating_course_checks_its_count_times_and_lengths_together(self):
        for text, matched in (("14日間服用7日間休薬を繰り返す", True), ("1日2回朝夕食後14日間服用7日間休薬", True),
                              ("1日1回朝夕食後14日間服用7日間休薬", False), ("1日2回朝昼食後14日間服用7日間休薬", False),
                              ("1日2回朝夕食後14日間服用8日間休薬", False), ("毎日朝夕食後14日間服用7日間休薬", False)):
            with self.subTest(text=text):
                rx = _rx(text)
                rx["lines"][0].update(started_on="2027-01-04", ended_on="2027-01-31", per_day=2, days=28,
                                      timings=["morning", "evening"], usage="1日2回朝夕食後")
                self.assertEqual(day_reasons(rx), [HOLD, ""])
                rx["instructions"] = [dict(kind="schedule", targets=[dict(scope="line", number=1)], status="confirmed",
                                           value=dict(pattern="cycle", on_days=14, off_days=7, phase="on"))]
                self.assertEqual(day_reasons(rx), ["schedule" if matched else HOLD, ""])

    def test_separate_non_calendar_supplements_do_not_block_shortening(self):
        rx = _rx()
        del rx["paper_origin"]
        row = rx["lines"][0]
        row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28, timings=["morning"])
        for note in ("水で服用", "1/24まで、水で服用", "1/31までに受診", "多めの水で服用", "噛まずに服用",
                     "1日1回1/24まで", "次回1/31までに受診", "1/31までに再診"):
            row["direction"]["supplements"] = [dict(kind="5", text=note)]
            _check_shortening(rx, {1: 21}, {1: {}})
        for note in ("水で服用、隔日", "水で服用、夕食後", "1/31までに受診、1/31まで服用", "合成の補足",
                     "1日2回1/24まで", "噛まずに服用、1/31までに終了", "1/31までに再診、隔日"):
            with self.subTest(note=note), self.assertRaises(InvalidFields):
                row["direction"]["supplements"] = [dict(kind="5", text=note)]
                _check_shortening(rx, {1: 21}, {1: {}})

    def test_original_finish_must_agree_with_the_recorded_and_proposed_end(self):
        rx = _rx("1/14で終了")
        rx["lines"][0].update(started_on="2027-01-01", ended_on="2027-01-14")
        for days in (5, 9, 14):
            self.assertEqual(day_reasons(rx, proposed_days=days), ["", ""])
        self.assertEqual(day_reasons(rx, proposed_days=21), [HOLD, ""])
        del rx["lines"][0]["ended_on"]
        self.assertEqual(day_reasons(rx, proposed_days=14), [HOLD, ""])

    def test_unmatched_course_in_a_longer_direction_stays_on_its_own_row(self):
        for note in ("朝食後7日服用7日休止", "服薬は７日間内服後、７日間休止", "朝食後1/8で終了",
                     "7日間服用後は7日休止", "7日間服用、次の7日間は休み",
                     "7日投与7日お休み", "7日服用7日休", "７日服用７日休んで", "1/8で服用終了",
                     "1/8服用終了", "薬局は土日休み、1/24服用終了"):
            with self.subTest(note=note):
                self.assertEqual(day_reasons(_rx(note)), [HOLD, ""])

    def test_the_original_timing_and_deadline_must_both_match(self):
        supply = dict(started_on="2027-01-11", ended_on="2027-01-31", days=21)
        for note in ("朝食後1/31まで", "1/31まで服用してください", "朝食後1月31日で服用終了", "1日1回朝食後1/31まで"):
            with self.subTest(note=note):
                rx = _rx(note)
                row = rx["lines"][0]
                row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28, timings=["morning"])
                self.assertEqual(day_reasons(rx), ["", ""])
                _check_shortening(rx, {1: 21}, {1: {"supply": supply}})
                with self.assertRaises(InvalidFields):
                    _check_shortening(rx, {1: 21}, {1: {}})
                if "朝" in note:
                    row["usage"] = "1日1回朝食前"
                    self.assertEqual(day_reasons(rx), [HOLD, ""])
                    row["usage"] = "1日1回朝食後"
                    self.assertEqual(day_reasons(rx), ["", ""])
                    for times in (["evening"], [], ["morning", "evening"]):
                        row["timings"] = times
                        self.assertEqual(day_reasons(rx), [HOLD, ""])
                        with self.assertRaises(InvalidFields):
                            _check_shortening(rx, {1: 21}, {1: {"supply": supply}})

    def test_original_daily_deadline_does_not_match_an_alternate_day_course(self):
        rx = _rx("毎日1/31まで")
        row = rx["lines"][0]
        row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28, timings=["morning"])
        self.assertEqual(day_reasons(rx), ["", ""])
        row["interval_days"] = 2
        self.assertEqual(day_reasons(rx), [HOLD, ""])
        del row["interval_days"]
        rx["instructions"] = [dict(kind="schedule", targets=[dict(scope="line", number=1)],
                                   status="confirmed", value=dict(pattern="every_other_day"))]
        self.assertEqual(day_reasons(rx), [HOLD, ""])

    def test_daily_dose_or_clock_in_the_original_is_not_a_measurement_reminder(self):
        for text, hold in (("毎日朝食後に1錠服用", True), ("毎日朝8時に服用", True), ("連日投与", True),
                           ("毎日血圧測定", False), ("毎日朝食後に体温測定", False)):
            for source in ("same_field", "separate_fields", "comment"):
                with self.subTest(text=text, source=source):
                    rx = _rx(text + "、1/24まで" if source == "same_field" else "1/24まで")
                    row = rx["lines"][0]
                    row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28, interval_days=2,
                               timings=["morning"], per_day=1, usage="1日1回朝食後")
                    if source == "separate_fields":
                        rx["paper_origin"]["lines"][0]["usage"] = text
                    if source == "comment":
                        row["comment"] = text
                    if hold:
                        with self.assertRaises(InvalidFields):
                            _check_shortening(rx, {1: 21}, {1: {}})
                    else:
                        _check_shortening(rx, {1: 21}, {1: {}})

    def test_morning_and_evening_remain_one_timing_group_before_the_end_date(self):
        for text in ("朝、夕食後、1/24まで", "朝、夕食後1/24まで", "1日2回、朝夕食後、1/24まで"):
            with self.subTest(text=text):
                rx = _rx(text)
                row = rx["lines"][0]
                row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28,
                           timings=["morning", "evening"], per_day=2, usage="1日2回朝夕食後")
                _check_shortening(rx, {1: 21}, {1: {}})
                row.update(timings=["morning"], per_day=1, usage="1日1回朝食後")
                with self.assertRaises(InvalidFields):
                    _check_shortening(rx, {1: 21}, {1: {}})

    def test_daily_instruction_and_recorded_slot_survive_a_separate_deadline(self):
        for source in ("same_field", "separate_fields", "comment", "supplement"):
            for text, daily, spaced in (("連日投与", True, False), ("毎日服用すること", True, False),
                                        ("毎日朝食後に服用すること", True, False), ("朝食後に投与", True, True),
                                        ("夕食後に服用すること", False, False), ("1日2回服用すること", False, False)):
                with self.subTest(source=source, text=text):
                    note = text + "、1/24まで"
                    rx = _rx(note if source == "same_field" else "1/24まで")
                    row = rx["lines"][0]
                    row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28,
                               timings=["morning"], per_day=1, usage="1日1回朝食後")
                    if source == "separate_fields":
                        rx["paper_origin"]["lines"][0]["usage"] = text
                    elif source == "comment":
                        row["comment"] = note
                    elif source == "supplement":
                        row["direction"]["supplements"].append(dict(kind="5", text=note))
                    for gap, allowed in ((1, daily), (2, spaced)):
                        if gap == 2:
                            row["interval_days"] = gap
                        if allowed:
                            _check_shortening(rx, {1: 21}, {1: {}})
                        else:
                            with self.assertRaises(InvalidFields):
                                _check_shortening(rx, {1: 21}, {1: {}})

    def test_daily_deadline_checks_both_spacing_fields_but_allows_changes_in_amount(self):
        note = "毎日朝食後1/24まで"
        amounts = [dict(quantity=dict(amount=n, unit="錠", basis="product", meaning="single"))
                   for n in ("2", "1")]
        taper = [dict(amounts[0], starts_on="2027-01-04", ends_on="2027-01-12"),
                 dict(amounts[1], starts_on="2027-01-13", ends_on="2027-01-24")]
        for source in ("paper", "comma", "separate_fields", "supplement", "comment"):
            with self.subTest(source=source):
                rx = _rx(note if source == "paper" else "")
                original = rx["paper_origin"]["lines"][0]
                if source == "comma":
                    original["usage_supplements"][0]["text"] = "毎日朝食後、1/24まで"
                if source == "separate_fields":
                    original["usage"] = "連日朝食後"
                    original["usage_supplements"][0]["text"] = "1/24まで"
                row = rx["lines"][0]
                row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28,
                           timings=["morning"], per_day=1, usage="1日1回朝食後")
                supplements = row["direction"]["supplements"]
                if source == "supplement":
                    supplements.append(dict(kind="5", text=note))
                if source == "comment":
                    row["comment"] = note
                _check_shortening(rx, {1: 21}, {1: {}})
                row["interval_days"] = 2
                with self.assertRaises(InvalidFields):
                    _check_shortening(rx, {1: 21}, {1: {}})
                del row["interval_days"]
                supplements.append(dict(kind="3", text="隔日"))
                with self.assertRaises(InvalidFields):
                    _check_shortening(rx, {1: 21}, {1: {}})
                supplements.pop()
                for pattern, steps in (("alternating", amounts), ("titration", taper)):
                    rx["instructions"] = [dict(kind="schedule", status="confirmed",
                                               targets=[dict(scope="line", number=1)],
                                               starts_on="2027-01-04", ends_on="2027-01-24",
                                               value=dict(pattern=pattern, steps=steps))]
                    _check_shortening(rx, {1: 21}, {1: {}})
                rx["instructions"][0]["value"]["steps"] = [taper[0], dict(taper[1], starts_on="2027-01-14")]
                with self.assertRaises(InvalidFields):
                    _check_shortening(rx, {1: 21}, {1: {}})

    def test_deadline_with_a_count_cannot_supply_unrecorded_timings(self):
        rx = _rx("1日1回1/31まで")
        row = rx["lines"][0]
        row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28)
        for slots, reason in (([], HOLD), (["morning", "evening"], HOLD), (["morning"], "")):
            row["timings"] = slots
            self.assertEqual(day_reasons(rx), [reason, ""])
        row["usage"] = "1日2回朝夕食後"
        self.assertEqual(day_reasons(rx), [HOLD, ""])

    def test_qr_timing_is_checked_for_conversion_and_shortening_even_without_a_deadline(self):
        for source in ("usage", "supplement"):
            for text, allowed in (("毎日夜8時に服用", False), ("夕食後に服用すること", False),
                                  ("1日2回", False), ("朝食前", False), ("毎日朝食後に1錠服用", True),
                                  ("毎日血圧を測定", True), ("毎日朝8時に体温測定", True)):
                with self.subTest(source=source, text=text):
                    rx = _rx(text if source == "supplement" else "")
                    if source == "usage":
                        rx["paper_origin"]["lines"][0]["usage"] = text
                    rx["lines"][0].update(started_on="2027-01-01", ended_on="2027-01-31", days=31,
                                          timings=["morning"], per_day=1, usage="1日1回朝食後")
                    self.assertEqual(day_reasons(rx), ["" if allowed else HOLD, ""])
                    if allowed:
                        _check_shortening(rx, {1: 21}, {1: {}})
                    else:
                        with self.assertRaises(InvalidFields):
                            _check_shortening(rx, {1: 21}, {1: {}})
                        _check_quantity_only(rx)

    def test_no_recorded_timings_do_not_hide_a_clock_or_an_inconsistent_original(self):
        for note, reason in (("毎日朝食後", ""), ("毎日朝8時に服用", HOLD), ("1日2回朝食後", HOLD),
                             ("毎日朝食後、1/31まで", HOLD)):
            with self.subTest(note=note):
                rx = _rx(note)
                row = rx["lines"][0]
                row.update(started_on="2027-01-01", ended_on="2027-01-31", days=31)
                self.assertEqual(day_reasons(rx), [reason, ""])
                row.update(usage="朝食前")
                self.assertEqual(day_reasons(rx), [HOLD, ""])
                with self.assertRaises(InvalidFields):
                    _check_shortening(rx, {1: 21}, {1: {}})

    def test_each_drug_has_one_meal_phase_per_timing_across_all_its_fields(self):
        for field in ("comment", "supplement", "qr_usage", "qr_same_field", "comment_only"):
            for note in ("朝食前", "朝食後", "朝食直前"):
                with self.subTest(field=field, note=note):
                    rx = _rx("朝食前")
                    line = rx["lines"][0]
                    line.update(started_on="2027-01-04", ended_on="2027-01-31", days=28,
                                timings=["morning"], per_day=1, usage="1日1回")
                    source = rx["paper_origin"]["lines"][0]
                    if field == "comment":
                        line["comment"] = note
                    elif field == "supplement":
                        line["direction"]["supplements"] = [dict(kind="5", text=note)]
                    elif field == "qr_usage":
                        source["usage"] = note
                    elif field == "qr_same_field":
                        source["usage_supplements"][0]["text"] += "、" + note
                    else:
                        del rx["paper_origin"]
                        line["comment"] = "朝食前、" + note
                    if note == "朝食前":
                        self.assertEqual(day_reasons(rx), ["unconfirmed" if field == "supplement" else "", ""])
                        _check_shortening(rx, {1: 21}, {1: {}})
                    else:
                        self.assertEqual(day_reasons(rx), ["schedule" if field == "comment_only" else HOLD, ""])
                        with self.assertRaises(InvalidFields):
                            _check_shortening(rx, {1: 21}, {1: {}})
                        _check_quantity_only(rx)
                    _check_shortening(rx, {2: 10}, {2: {}})

    def test_unresolved_meal_sequences_are_not_treated_as_contact_notes(self):
        for text in ("朝食前・朝食後", "朝食前と朝食後", "朝食前 朝食後", "朝食前／朝食後",
                     "朝食前および朝食後", "朝食前ならびに朝食後", "朝食前か朝食後", "朝食前又は朝食後",
                     "朝食前もしくは朝食後", "朝食前か朝食後のいずれか", "朝食前と朝食後の2回", "①朝食前②朝食後",
                     "1日1回朝食前・1日2回朝食後", "朝食前・朝食後1/31まで"):
            for field in ("usage", "comment", "original"):
                with self.subTest(field=field, text=text):
                    rx = _rx(text if field == "original" else "朝食前")
                    line = rx["lines"][0]
                    line.update(started_on="2027-01-04", ended_on="2027-01-31", days=28,
                                timings=["morning"], per_day=1, usage="1日1回")
                    if field != "original":
                        line[field] = text
                    self.assertEqual(day_reasons(rx), [HOLD, ""])
                    with self.assertRaises(InvalidFields):
                        _check_shortening(rx, {1: 21}, {1: {}})
                    _check_quantity_only(rx)
                    _check_shortening(rx, {2: 10}, {2: {}})

        for text in ("朝食前・朝食後に血圧測定", "朝食前および朝食後に血圧測定", "朝食前か朝食後に来局"):
            with self.subTest(contact=text):
                rx = _rx("朝食前")
                rx["lines"][0].update(timings=["morning"], per_day=1, usage="1日1回", comment=text)
                self.assertEqual(day_reasons(rx), ["", ""])
                _check_shortening(rx, {1: 21}, {1: {}})

    def test_original_meal_requires_consistent_times_and_count_in_the_registered_usage(self):
        for usage in ("1日2回", "毎日夜8時に服用", "1日1回夜8時", "1日1回朝食前、1/31まで", "朝食前に1錠服用"):
            with self.subTest(usage=usage):
                rx = _rx("朝食後")
                rx["lines"][0].update(timings=["morning"], per_day=1, usage=usage)
                self.assertEqual(day_reasons(rx), [HOLD, ""])
                with self.assertRaises(InvalidFields):
                    _check_shortening(rx, {1: 7}, {1: {}})

    def test_shortening_checks_meal_phase_without_a_structured_schedule(self):
        for source in ("comment", "supplement"):
            for note in ("朝食前", "朝食前、1/24まで", "朝食前1/24まで", "朝食後、1/24まで"):
                with self.subTest(source=source, note=note):
                    rx = _rx("")
                    del rx["paper_origin"]
                    row = rx["lines"][0]
                    row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28,
                               timings=["morning"], per_day=1, usage="1日1回朝食後")
                    if source == "comment":
                        row["comment"] = note
                    else:
                        row["direction"]["supplements"] = [dict(kind="5", text=note)]
                    if note == "朝食後、1/24まで":
                        _check_shortening(rx, {1: 21}, {1: {}})
                    else:
                        with self.assertRaises(InvalidFields):
                            _check_shortening(rx, {1: 21}, {1: {}})
                    _check_shortening(rx, {2: 10}, {2: {}})

    def test_only_a_matching_daily_note_can_be_used_to_convert_quantity_into_days(self):
        rx = _rx()
        del rx["paper_origin"]
        row = rx["lines"][0]
        row.update(started_on="2027-01-01", ended_on="2027-01-14")
        for note in ("1/14で終了", "1月14日まで服用", "薬局は7日休み", "来週受診"):
            with self.subTest(note=note):
                row["comment"] = note
                self.assertEqual(day_reasons(rx), ["", ""])
        for note in ("1/8で終了", "1/8まで", "隔日", "朝食後7日服用7日休止", "1日服用1日休み"):
            with self.subTest(note=note):
                row["comment"] = note
                self.assertEqual(day_reasons(rx), ["schedule", ""])
        row["comment"] = "1/14で終了"
        self.assertEqual(day_reasons(rx, proposed_days=21), ["schedule", ""])

    def test_separate_timing_and_deadline_preserve_quantity_only_for_the_affected_drug(self):
        for source in ("comment", "qr", "qr_fields"):
            for text, allowed in (("夕食後に服用すること", False), ("毎日夜8時に服用", False),
                                  ("毎日8:00", False), ("1日2回服用すること", False),
                                  ("毎日朝食後に1錠服用", True), ("朝食後に服用すること", True),
                                  ("毎日朝食後に体温測定", True), ("毎日服用すること", True)):
                with self.subTest(source=source, text=text):
                    note = text + "、1/31まで"
                    rx = _rx(note if source == "qr" else "1/31まで")
                    row = rx["lines"][0]
                    row.update(started_on="2027-01-01", ended_on="2027-01-31", days=31,
                               timings=["morning"], per_day=1, usage="1日1回朝食後")
                    if source == "comment":
                        del rx["paper_origin"]
                        row["comment"] = note
                    elif source == "qr_fields":
                        rx["paper_origin"]["lines"][0]["usage"] = text
                    reason = "schedule" if source == "comment" else HOLD
                    self.assertEqual(day_reasons(rx), ["" if allowed else reason, ""])
                    if not allowed:
                        _check_quantity_only(rx)

    def test_an_end_in_the_original_and_the_entered_line_does_not_override_an_instruction(self):
        rx = _rx("1/10で終了")
        rx["lines"][0].update(started_on="2027-01-04", ended_on="2027-01-10", days=7, timings=["morning"])
        rule = dict(kind="schedule", targets=[dict(scope="line", number=1)], status="confirmed",
                    ends_on="2027-01-12", value=dict(pattern="daily"))
        rx["instructions"] = [rule]
        self.assertEqual(day_reasons(rx), [HOLD, ""])
        rule["ends_on"] = "2027-01-10"
        self.assertEqual(day_reasons(rx), ["", ""])

    def test_shortening_without_a_period_keeps_the_original_or_supplement_limit(self):
        for source in ("paper", "supplement"):
            for note in ("1/31で終了", "1月31日終了", "1/31に終了", "1/31で服用終了", "7日間服用した後7日間休み"):
                with self.subTest(source=source, note=note):
                    rx = _rx(note)
                    row = rx["lines"][0]
                    row.update(started_on="2027-01-04", ended_on="2027-01-31", days=28, timings=["morning"])
                    if source == "supplement":
                        del rx["paper_origin"]
                        row["direction"]["supplements"] = [dict(kind="5", text=note)]
                    with self.assertRaises(InvalidFields):
                        _check_shortening(rx, {1: 21}, {1: {}})
                    _check_shortening(rx, {2: 10}, {2: {}})
                    if "終了" in note:
                        supply = dict(started_on="2027-01-11", ended_on="2027-01-31", days=21)
                        _check_shortening(rx, {1: 21}, {1: {"supply": supply}})

    def test_closure_notices_do_not_hide_a_separate_period_limit(self):
        for note in ("薬局は1/3まで休み", "薬局は日曜休み", "薬局は1週間休み", "デイサービスは7日休み"):
            rx = _rx(note)
            rx["lines"][0]["comment"] = note
            self.assertEqual(day_reasons(rx), ["", ""])
            rx["lines"][0]["comment"] += "、1/20終了"
            self.assertEqual(day_reasons(rx), ["schedule", ""])

    def test_stated_finish_date_source_note_holds_the_untranscribed_drug(self):
        self.assertEqual(day_reasons(_rx("1/8で終了")), [HOLD, ""])


def test_supplement_kinds_and_spacing():
    rx = _rx()
    line, target = rx["lines"][0], rx["paper_origin"]["lines"][0]
    target["usage_supplements"] = []
    target["supplements"] = [{"kind": "1", "text": "一包化"}, {"kind": "3", "text": "変更不可"}]
    assert day_reasons(rx) == ["", ""]
    target["usage"] = "朝食後 隔日"
    assert day_reasons(rx)[0] == HOLD
    line["interval_days"] = 2
    assert day_reasons(rx)[0] == "schedule"
    del target["usage"]
    target["supplements"].append({"kind": "5", "text": "休薬"})
    assert day_reasons(rx)[0] == HOLD
    del line["interval_days"]
    for kind, text in (("1", "漸減"), ("3", "隔日")):
        target["usage_supplements"] = [{"kind": kind}]
        line["direction"]["supplements"] = [{"kind": kind, "text": text}]
        assert day_reasons(rx)[0] == HOLD
        line["direction"]["supplements"].append({"kind": "5", "text": "休薬"})
        assert day_reasons(rx)[0] == "schedule"
        line["direction"]["supplements"] = [{"kind": "5", "text": "水で服用"}]
        assert day_reasons(rx)[0] == HOLD


def test_only_applicable_confirmed_schedule_counts():
    for text, pattern in (("隔日", "every_other_day"), ("休薬", "cycle"), ("交互", "alternating"), ("漸減", "titration")):
        rx = _rx(text)
        rx["lines"][0]["started_on"] = "2027-01-01"
        rule = {"kind": "schedule", "targets": [{"scope": "line", "number": 2}],
                "status": "confirmed", "value": {"pattern": pattern}}
        rx["instructions"] = [rule]
        assert day_reasons(rx) == [HOLD, "schedule"]
        rule["targets"] = [{"scope": "rp", "number": 1}]
        assert day_reasons(rx) == ["schedule", ""]
        rule["starts_on"] = "2027-02-01"
        assert day_reasons(rx)[0] == HOLD
        del rule["starts_on"]
        rule["status"] = "pending"
        assert day_reasons(rx)[0] == HOLD
        rule["status"] = "confirmed"
        for other in ("daily", "weekdays"):
            rule["value"] = {"pattern": other}
            assert day_reasons(rx)[0] == HOLD


def test_days_of_the_week_must_match_each_timing_of_the_source_drug():
    for label in ("服用年月日を印字", "交付月日を印字", "曜日印字", "外泊は1 日だけ", "受診日のみ持参", "服用日のみ印字"):
        assert day_reasons(_rx(label)) == ["", ""]
    for text in ("毎週月曜に服用する", "月曜のみ、食前", "月曜、一包化", "月曜日、一包化", "月のみ、食前", "月のみ服用、一包化"):
        assert day_reasons(_rx(text)) == [HOLD, ""]
    for text in ("月のみ 食前", "月のみ　起床時", "月のみ・食前", "火だけ 食後", "朝食後 木に服用",
                "一包化 月のみ 食前", "遮光　月のみ 食前", "食間 月のみ", "食直前 月のみ",
                "食直後 木に服用", "空腹時 月のみ", "就寝時 月のみ", "1日1回 月のみ",
                "1回1錠 月のみ", "※月のみ 食前", "内服　日だけ 夕食後", "確認後 月 のみ 食前"):
        assert day_reasons(_rx(text)) == [HOLD, ""]
    assert day_reasons(_rx("服用年月日を印字、月水金")) == [HOLD, ""]
    rx = _rx("月・水・金")
    rx["lines"][0].update(started_on="2027-01-01", timings=["morning", "evening"], per_day=2)
    rule = {"kind": "schedule", "status": "confirmed", "targets": [{"scope": "line", "number": 1}],
            "value": {"pattern": "weekdays", "weekdays": ["mon", "wed"]}}
    rx["instructions"] = [rule]
    assert day_reasons(rx) == [HOLD, ""]
    rule["value"]["weekdays"].append("fri")
    rule["timings"] = ["morning"]
    assert day_reasons(rx) == [HOLD, ""]
    del rule["timings"]
    assert day_reasons(rx) == ["schedule", ""]
    original = rx["paper_origin"]["lines"][0]["usage_supplements"][0]
    original["text"] = "土曜 日曜"
    rule["value"]["weekdays"] = ["sat"]
    assert day_reasons(rx) == [HOLD, ""]
    rule["value"]["weekdays"].append("sun")
    assert day_reasons(rx) == ["schedule", ""]
    original["text"] = "毎週月曜に服用する"
    rule["value"]["weekdays"] = ["mon"]
    assert day_reasons(rx) == ["schedule", ""]
    for text in ("月のみ、食前", "月のみ服用、一包化", "食前、月曜のみ", "月曜のみ、食前", "一包化、 月のみ", "毎週 月のみ"):
        original["text"] = text
        assert day_reasons(rx) == ["schedule", ""]
    original["text"] = "月、水、金、食前"
    assert day_reasons(rx) == [HOLD, ""]
    rule["value"]["weekdays"] = ["mon", "wed", "fri"]
    assert day_reasons(rx) == ["schedule", ""]
    original["text"] = "月 水 金のみ"
    assert day_reasons(rx) == ["schedule", ""]
    original["text"] = "1/20で中止"
    assert day_reasons(rx) == [HOLD, ""]


def test_weekly_and_monthly_source_notes_only_hold_the_unverified_drug():
    for text in ("分1 月のみ 食前", "分１ 日のみ服用", "分３木だけ", "食直後木に服用", "朝食直前月のみ",
                 "1日1回月のみ", "寝る前月のみ", "毎食後１錠月のみ", "週に1回服用", "1週間に1回",
                 "4週に1回", "１週間で１回", "週に三日", "月1回", "月に１回", "２か月毎", "平日のみ服用",
                 "月〜金 朝食後", "月～金のみ服用", "月から金まで服用", "祝日は休み", "休日以外は内服"):
        assert day_reasons(_rx(text)) == [HOLD, ""], text
    for label in ("12月1日受診", "月〜金を印字", "平日を印字", "水だけで服用", "水のみで服用"):
        assert day_reasons(_rx(label)) == ["", ""], label
    rx = _rx("週に1回服用")
    extra = {"kind": "5", "text": "月に1回服用"}
    rx["lines"][0]["direction"]["supplements"] = [extra]
    assert day_reasons(rx) == [HOLD, ""]
    extra["text"] = "週に1回服用"
    assert day_reasons(rx) == ["unconfirmed", ""]


def test_frequency_ranges_and_non_daily_intervals_must_not_default_to_daily():
    for note in ("週1〜2回", "週2〜3日", "月1〜2回", "週１", "週に2", "月２・３回", "月二～三回", "週2-3回",
                 "奇数日", "偶数日", "3日ごと", "三日ごと", "2日おき", "12日ごと", "２〜３日毎", "３日に１回",
                 "毎週月 朝食後", "毎週日 夕食後", "毎週火 起床時", "週に数回", "月1、2回", "3日に1度",
                 "月 朝食後", "日 夕食後", "月1、2回服用", "月1、2回 朝食後", "金 就寝前",
                 "月 食直前", "金 食直後", "日 食事中", "水 食２時間後", "一包化 火 食直後",
                 "週末のみ", "透析日のみ", "毎週", "5mg月のみ", "1滴月のみ", "1枚月のみ", "水のみで服用、週1"):
        rx = _rx(note)
        assert day_reasons(rx) == [HOLD, ""], note
        # 12日ごと等を「2日ごと」の転記済みとして扱わない。
        rx["lines"][0]["interval_days"] = 2
        assert day_reasons(rx) == [HOLD, ""], note
    for note in ("1日に1回", "1日毎", "1週間分", "分包紙に平日を印字", "水のみで服用してください", "12月1回受診",
                 "3日に38度の発熱", "毎日 朝食後", "翌日 朝食後", "1日 朝食後"):
        assert day_reasons(_rx(note)) == ["", ""], note
    for note in ("1日おき", "2日に1回", "2日ごと", "二日毎"):
        rx = _rx(note)
        rx["lines"][0]["interval_days"] = 2
        assert day_reasons(rx)[0] != HOLD, note


def test_source_counts_must_match_the_recorded_days_and_slots():
    for text, days in (("週1回 月曜日に服用", ["mon"]), ("週３回 月水金", ["mon", "wed", "fri"])):
        rx = _rx(text)
        row = rx["lines"][0]
        row.update(timings=["morning"], per_day=1, started_on="2027-01-04")
        rule = {"kind": "schedule", "status": "confirmed", "targets": [{"scope": "line", "number": 1}],
                "value": {"pattern": "weekdays", "weekdays": days}}
        rx["instructions"] = [rule]
        assert day_reasons(rx) == ["schedule", ""]
        row.update(timings=["morning", "evening"], per_day=2)
        assert day_reasons(rx) == [HOLD, ""]
        row.update(timings=["morning"], per_day=1)
        rule["value"]["weekdays"] = ["tue"]
        assert day_reasons(rx) == [HOLD, ""]
    rx = _rx("3日ごと")
    rx["lines"][0]["interval_days"] = 3
    assert day_reasons(rx) == ["schedule", ""]
    for text, reason in (("１日１～２回　塗布", "quantity"), ("1日3〜4回点眼", "quantity"),
                         ("週１〜２回塗布", HOLD), ("１日１～２回　塗布、月のみ", HOLD)):
        rx = _rx(text)
        rx["lines"][0]["line_kind"] = "topical"
        assert day_reasons(rx) == [reason, ""]


def test_alternate_day_direction_does_not_cover_a_partial_schedule():
    rx = _rx()
    line = rx["lines"][0]
    line.update(started_on="2027-01-01", timings=["morning", "evening"], per_day=2, days=28)
    rule = {"kind": "schedule", "status": "confirmed", "targets": [{"scope": "line", "number": 1}],
            "starts_on": "2027-01-01", "ends_on": "2027-01-07", "value": {"pattern": "every_other_day"}}
    rx["instructions"] = [rule]
    assert day_reasons(rx) == [HOLD, ""]
    line["direction"]["supplements"] = [{"kind": "3", "text": "隔日"}]
    assert day_reasons(rx) == [HOLD, ""]
    rule["ends_on"] = "2027-01-28"
    assert day_reasons(rx) == ["schedule", ""]


def test_current_or_previous_paper_holds_period_only():
    for side in ("previous", "current", None):
        previous, current = _rx(), _rx()
        previous.update(period_confirmed_by=1, period_confirmed_at=1.0)
        for line in previous["lines"]:
            line.update(started_on="2026-12-18", ended_on="2026-12-31")
        if side != "previous":
            del previous["paper_origin"]
        if side != "current":
            del current["paper_origin"]
        before, now = day_reasons(previous), day_reasons(current)
        evidence = Evidence(previous, current, {1: 1, 2: 2}, [None, None])
        evidence._schedules()
        if side:
            fact, = evidence.items[1]
            assert fact["reference"]["scope"] == side and fact["reasons"] == [HOLD]
            assert fact["period"] and not fact["packing"]
        assert not evidence.items[2]
        for n in (1, 2):
            entry = {"current_line": continuation._judged_line(current, n, {}, now),
                     "previous_line": continuation._judged_line(previous, n, {}, before),
                     "previous_prescription": previous}
            result = continuation.evaluate_line(current, entry)
            if n == 1 and side:
                assert result["decision"] == continuation.REFERENCE_ONLY and HOLD in result["reasons"]
                assert result["auto_started_on"] is result["auto_ended_on"] is None
            else:
                assert result["auto_started_on"] == "2027-01-01"


def test_missing_draft_instructions_without_previous_match():
    rx = _rx()
    for key in ("instructions", "version", "prescription_id"):
        del rx[key]
    rx["lines"][0]["direction"]["supplements"] = [{"kind": "5", "text": "水で服用"}]
    original = deepcopy(rx)
    matches = [{"source": None, "reasons": ["ambiguous_line"]} for _ in rx["lines"]]
    rows = [{"position": pos, "source": None, "packing": [], "period": {"reasons": []}, "evidence": []}
            for pos in (1, 2)]
    carried = {"revision": "r", "history": {"source": "ok"}, "rows": rows}
    with (patch.object(continuation.homecare_links, "require_patient_scope"),
          patch.object(continuation.review, "preview_references", return_value={"matches": matches}),
          patch.object(continuation.carryover, "read", return_value=carried),
          patch.object(continuation, "_previous_products", return_value=frozenset())):
        a, b = continuation.read(Mock(in_transaction=True), rx, Mock())["lines"]
    assert rx == original
    assert a["decision"] == continuation.REFERENCE_ONLY and HOLD in a["reasons"], a
    assert a["auto_started_on"] is a["auto_ended_on"] is None and HOLD not in b["reasons"]
    assert day_reasons(dict(rx, version=1)) == ["unconfirmed", "unconfirmed"]


def test_residual_quantity_preserved_without_days_or_end():
    for note in ("休薬", "７日服用７日休止", "1/8で終了"):
        _check_quantity_only(_rx(note))
        manual = _rx("")
        del manual["paper_origin"]
        manual["lines"][0]["comment"] = note
        _check_quantity_only(manual)


def _check_quantity_only(rx):
    rx.update(institution="", department="", prescriber="", prep_groups=[], mixes=[])
    line = rx["lines"][0]
    line.update(started_on="2027-01-01", drug_name="合成薬A")
    count = dict(item_key=1, reuse=True, removed=False, taken_at=None, taken_quantity=None, visit_id=None,
                 quantity=7, remaining=7, available_quantity=7, count_reasons=[], uses=[], unit="錠",
                 drug_code=line["drug_code"], code_system=line["code_system"])
    rx["inquiry_count"] = 0
    rx["lines"][1]["started_on"] = None
    db = MagicMock()
    courses = conversion_courses(db, rx)
    db.execute.return_value.fetchone.return_value = None  # 実測順は読取時に照合済み。重複使用なし。
    try:
        _plan(db, count, rx, {"days": 7}, [], courses=courses)
    except Conflict as error:
        assert str(error) == "residual_days_unavailable"
    else:
        raise AssertionError("未転記の薬で日数を受け付けた")
    plan = _plan(db, count, rx, {"used_quantity": 7}, [], courses=courses)
    assert plan["used_quantity"] == 7 and plan["suggested_days"] is plan["suggested_end"] is None
    assert _amount(count, rx, 1, True) == {"quantity": 7, "unit": "錠", "days": None}
    assert _amount(count, rx, 2, True)["days"] == 7
