"""用法の補足がある薬と連日・周期の追加指示を重ねた公開計算結果（#1801 #1727 #1740）。完全合成の純粋計算。

日別表示は確定した追加指示の日付を示せるが、予定回数の計算は補足を照合できない薬だけを保留する。
"""
from unittest import TestCase

from pharmacy_dose_schedule import expand_prescription_schedules
from test_pharmacy_dose_schedule import _day, _inst, _item

_SLOTS = ["morning", "evening"]
_TAPER = ({"kind": "1", "text": "漸減"}, "supplement_titration_unresolved")
_DIALYSIS = ({"kind": "5", "text": "透析日"}, "supplement_non_daily_unresolved")


def _line(position, supplement=None):
    direction = {"direction": {"form": "1", "supplements": [supplement]}} if supplement else {}
    return _item(drug_key=f"code:yj:{position}111001F1020", position=position, starts_on=_day(4), ends_on=_day(10),
                 timings=_SLOTS, **direction)


def _rule(value, scope="rp", *, timings=None):
    rule = _inst(value=value, scope=scope)
    return dict(rule, timings=timings) if timings else rule


_DAILY = {"pattern": "daily"}
# 1/4〜5と1/8〜9が服用、1/6〜7と1/10が休薬。
_CYCLE = {"pattern": "cycle", "on_days": 2, "off_days": 2, "phase": "on"}


class SupplementedScheduleDays(TestCase):
    def check(self, plan, days):
        self.assertEqual((plan["status"], plan["exclusion_reason"], plan["unresolved_reasons"]), ("resolved", None, []))
        self.assertEqual(plan["schedule"], [{"date": _day(n), "timings": _SLOTS} for n in days])
        self.assertEqual((plan["dosing_days"], plan["planned_doses"]), (len(days), 2 * len(days)))

    def test_only_the_drug_with_the_unmatched_supplement_is_held(self):
        week, on_days = range(4, 11), (4, 5, 8, 9)
        for label, (supplement, reason), rules, days in (
                ("漸減と全時点の連日指示", _TAPER, [_rule(_DAILY)], week),
                ("漸減と朝だけの連日指示", _TAPER, [_rule(_DAILY, timings=["morning"])], week),
                ("透析日と朝だけの連日指示", _DIALYSIS, [_rule(_DAILY, timings=["morning"])], week),
                ("透析日だけ", _DIALYSIS, [], week),
                ("透析日と休薬のある周期指示", _DIALYSIS, [_rule(_CYCLE)], on_days)):
            with self.subTest(label):
                # 同じ指示でも補足がなければ、2剤とも日程を確定できる。
                for plan in expand_prescription_schedules([_line(1), _line(2)], instructions=rules):
                    self.check(plan, days)
                held, other = expand_prescription_schedules([_line(1, supplement), _line(2)], instructions=rules)
                # 対象外にも0回にもせず、行に明記された期間と時点は残す。
                self.assertEqual((held["status"], held["exclusion_reason"], held["unresolved_reasons"]),
                                 ("unresolved", None, [reason]))
                self.assertEqual((held["starts_on"], held["ends_on"], sorted(held["timings"])),
                                 (_day(4), _day(10), sorted(_SLOTS)))
                self.assertEqual((held["dosing_days"], held["planned_doses"], held["first_dose"], held["last_dose"],
                                  held["schedule"]), (None, None, None, None, []))
                self.check(other, days)

    def test_an_instruction_for_the_supplemented_drug_does_not_reach_the_other_drug(self):
        for label, (supplement, reason), value in (("漸減と連日指示", _TAPER, _DAILY),
                                                   ("透析日と周期指示", _DIALYSIS, _CYCLE)):
            with self.subTest(label):
                held, other = expand_prescription_schedules([_line(1, supplement), _line(2)],
                                                            instructions=[_rule(value, "line")])
                self.assertEqual((held["unresolved_reasons"], held["planned_doses"]), ([reason], None))
                # 指示のない薬は休薬もせず、行の期間の毎日を数える。
                self.check(other, range(4, 11))
