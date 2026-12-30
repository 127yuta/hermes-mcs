"""日別表示（#1727）と同じ合成例で、各薬の対象時点と予定日を照合する。"""
from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase

from pharmacy_dose_schedule import expand_prescription_schedules
from test_pharmacy_dose_schedule import _BID_NAME, _day, _dir, _inst, _item, _plan, _step


class ScheduleScope(TestCase):
    def test_shared_dates(self):
        fixture = Path(__file__).resolve().parents[1] / "fixtures/rx_timeline_cases_e_h.json"
        data = json.loads(fixture.read_text(encoding="utf-8"))
        self.assertTrue(data["synthetic"])
        examples = {case["id"]: case for case in data["cases"]}

        def event(number):
            return examples[number]["events"][0]["detail"]

        def check(value, start, end, dates):
            rule = dict(_inst(value=value), starts_on=start, ends_on=end)
            original = deepcopy(rule)
            result = _plan(rule, starts_on=start, ends_on=end)
            self.assertEqual(rule, original)
            self.assertEqual(result["schedule"], [{"date": d, "timings": ["morning"]} for d in dates])
            self.assertEqual((result["dosing_days"], result["planned_doses"]), (len(dates), len(dates)))

        # rx_schedule_view.js の checkRxMixedSchedule と同じ年越し・指定日・曜日・周期・段階。
        first = event("G01")["first"]
        end = examples["G01"]["entry"]["through"]
        dates = examples["G01"]["expected"]["facts"]["dates"]
        check({"pattern": event("G01")["A"]}, first, end, dates["A"])
        check({"pattern": "specific_dates", "dates": ["2026-12-31", _day(1), _day(3)]}, first, end, dates["B"])
        weekly = event("G02")
        check({"pattern": "weekdays", "weekdays": weekly["weekdays"], "dose_days": weekly["dose_days"]},
              weekly["from"], weekly["through"], [_day(4), _day(11), _day(18)])
        check({"pattern": "specific_dates", "dates": event("G03")["dates"]}, _day(4), event("G03")["through"],
              [_day(4), _day(6)])
        cycle = event("G04")
        check({"pattern": "cycle", "on_days": cycle["on"], "off_days": cycle["off"], "phase": cycle["phase"],
               "cycles": cycle["cycles"], "calendar_days": 7}, _day(4), _day(10), [_day(4), _day(5), _day(6)])
        steps = [_step(i, i) for i in range(4, 7)]
        for step, quantity in zip(steps, event("G05")["steps"], strict=True):
            step["quantity"]["amount"] = str(quantity)
        check({"pattern": "titration", "direction": "custom", "steps": steps}, event("G05")["start"], _day(6),
              [_day(4), _day(5), _day(6)])

    def test_other_slots_in_a_shared_schedule_do_not_cancel_this_drug(self):
        evening = _plan(timings=["evening"])
        self.assertEqual(evening["planned_doses"], 7)
        for scope, number in (("prescription", None), ("rp", 1)):
            with self.subTest(scope=scope):
                am = dict(_inst(scope=scope, number=number, value={"pattern": "every_other_day"}), timings=["morning"])
                before = deepcopy(am)
                self.assertEqual(_plan(am, timings=["evening"]), evening)
                self.assertEqual(_plan(am)["planned_doses"], 4)
                self.assertEqual(_plan(am, timings=["morning", "evening"])["planned_doses"], 11)
                pm = dict(_inst(value={"pattern": "weekdays", "weekdays": ["fri"]}), timings=["evening"])
                result = _plan(am, pm, timings=["evening"])
                self.assertEqual(result["schedule"], [{"date": _day(8), "timings": ["evening"]}])
                self.assertEqual(result["basis"]["days"][_day(8)][0]["source"], 2)
                self.assertEqual(am, before)

    def test_shared_as_needed_rule_only_excludes_drugs_at_that_time(self):
        evening = _plan(timings=["evening"])
        for scope, number in (("prescription", None), ("rp", 1)):
            with self.subTest(scope=scope):
                rule = _inst(scope=scope, number=number, value={"pattern": "prn_conditional", "condition": "痛むとき"})
                am = dict(rule, timings=["morning"])
                self.assertEqual(_plan(am, timings=["evening"]), evening)
                for times in (["morning"], ["morning", "evening"], []):
                    self.assertEqual(_plan(am, timings=times)["exclusion_reason"], "prn_conditional")
                for other in (rule, dict(am, status="pending"), dict(am, _needsReconfirm=True),
                              dict(am, targets=[{"scope": "line", "number": 1}])):
                    self.assertIsNone(_plan(other, timings=["evening"])["planned_doses"])

    def test_shared_instruction_never_lends_its_dates_to_other_drugs(self):
        am = dict(_inst(value={"pattern": "every_other_day"}, scope="prescription", number=None),
                  starts_on=_day(4), ends_on=_day(10), timings=["morning"])
        lines = [_item(position=3, starts_on=_day(4), ends_on=_day(10), timings=["morning"]),
                 _item(position=8, rp_no=2, drug_key="other", starts_on=_day(5), ends_on=_day(6), timings=["evening"]),
                 _item(position=11, rp_no=3, drug_key="unknown", starts_on=None, ends_on=None, timings=["evening"])]
        before = deepcopy((am, lines))
        first, second, unknown = expand_prescription_schedules(lines, instructions=[am])
        self.assertEqual(first["planned_doses"], 4)
        self.assertEqual(second["schedule"], [{"date": _day(i), "timings": ["evening"]} for i in (5, 6)])
        self.assertIsNone(unknown["planned_doses"])
        self.assertIn("start_missing", unknown["unresolved_reasons"])
        self.assertEqual((am, lines), before)

    def test_bad_slots_and_line_targets_still_require_review(self):
        rule = dict(_inst(value={"pattern": "every_other_day"}), timings=["morning"])
        shared = dict(rule, targets=[{"scope": "prescription"}])
        invalid = ([], "morning", ["other"], ["morning", "morning"], [None], [["morning"]])
        for bad in (rule, dict(rule, targets=None), dict(shared, _needsReconfirm=True),
                    dict(shared, timings=["morning", "evening"]), *(dict(shared, timings=times) for times in invalid)):
            with self.subTest(rule=bad):
                self.assertIsNone(_plan(bad, timings=["evening"])["planned_doses"])
        self.assertIsNone(_plan(shared, timings=[])["planned_doses"])
        self.assertIsNone(_plan(timings=["evening"], instructions=[dict(rule, targets=None)])["planned_doses"])

    def test_continued_usage_needs_the_same_rule_for_all_slots_and_dates(self):
        def combined(text, *rules):
            direction = _dir(supplements=[{"kind": "5", "text": text}])
            return _plan(*rules, timings=["morning", "evening"], usage=_BID_NAME, direction=direction)

        weekly = _inst(value={"pattern": "weekdays", "weekdays": ["mon", "wed", "fri"]})
        for note in ("月水金", "月、水、金", "毎週月曜・水曜・金曜", "月水金、朝夕食後"):
            with self.subTest(note=note):
                result = combined(note, weekly)
                self.assertEqual(result["schedule"], [{"date": _day(i), "timings": ["morning", "evening"]} for i in (4, 6, 8)])
                self.assertEqual(result["planned_doses"], 6)
        for note in ("月火金", "月水金、昼食後", "月水金、休薬", "月水金、透析日", "週3回月水金", "月水金、1日1回"):
            with self.subTest(note=note):
                self.assertIsNone(combined(note, weekly)["planned_doses"])
        for rules in ([], [dict(weekly, status="pending")], [dict(weekly, ends_on=_day(7))],
                      [dict(weekly, timings=["morning"])], [dict(weekly, starts_on=_day(5))]):
            with self.subTest(rules=rules):
                self.assertIsNone(combined("月水金", *rules)["planned_doses"])
        dialysis = _inst(value={"pattern": "specific_dates", "dates": [_day(4), _day(6)]})
        self.assertIsNone(combined("透析日", dialysis)["planned_doses"])
        self.assertIsNone(combined("月水金", dialysis)["planned_doses"])

    def test_taper_label_requires_a_complete_decreasing_schedule(self):
        def taper(a="2", b="1", end=10, start=7, **fields):
            first, last = _step(4, 6), _step(start, end)
            first["quantity"]["amount"], last["quantity"]["amount"] = a, b
            return _inst(value={"pattern": "titration", "steps": [first, last], **fields})

        def check(*rules, note="漸減"):
            direction = _dir(supplements=[{"kind": "1", "text": note}])
            return _plan(*rules, timings=["morning", "evening"], usage=_BID_NAME, direction=direction)

        for rule in (taper(direction="decrease"), taper(direction="custom"), taper("1", "1/2")):
            with self.subTest(rule=rule):
                result = check(rule)
                self.assertEqual(result["schedule"], [
                    {"date": _day(i), "timings": ["morning", "evening"]} for i in range(4, 11)])
                self.assertEqual(result["planned_doses"], 14)
        unit, times = taper(), taper()
        unit["value"]["steps"][1]["quantity"]["unit"] = "包"
        times["value"]["steps"][1]["timings"] = ["morning"]
        for bad in (unit, times, taper("1", "2"), taper("1", "2", direction="custom"), taper("2", "2"), taper(direction="increase"),
                    taper(end=9), taper(start=6), taper(start=8), dict(taper(), status="pending"),
                    dict(taper(), timings=["morning"]), dict(taper(), _needsReconfirm=True)):
            with self.subTest(bad=bad):
                self.assertIsNone(check(bad)["planned_doses"])
        self.assertIsNone(check(taper(), note="漸減、明日から休薬")["planned_doses"])
        self.assertIsNone(check(taper(), taper())["planned_doses"])

    def test_unknown_start_does_not_turn_listed_dates_into_a_dose_count(self):
        rule = _inst(value={"pattern": "specific_dates", "dates": [_day(4), _day(8)], "start_basis": "unknown"})
        result = _plan(rule)
        self.assertIsNone(result["planned_doses"])
        self.assertIn("start_unknown", result["unresolved_reasons"])
