"""用法の補足がある薬と連日・周期の追加指示を重ねた公開計算結果（#1801 #1727 #1740）。データは完全合成。

日別表示は確定した追加指示の日付を示せるが、予定回数の計算は補足を照合できない薬だけを保留する。
前半はDBを使わない計算、後半は一時DBで公開APIの登録・読み直し・試算を通し、元の記載が残ることを確かめる。
"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_testkit as kit
from pharmacy_dose_schedule import expand_prescription_schedules
from test_pharmacy_dose_schedule import _day, _inst, _item
from test_pharmacy_medication_changes import _drug, _world

_SLOTS = ["morning", "evening"]
_TAPER = ({"kind": "1", "text": "漸減"}, "supplement_titration_unresolved")
_DIALYSIS = ({"kind": "5", "text": "透析日"}, "supplement_non_daily_unresolved")


def _line(position, supplement=None):
    direction = {"direction": {"form": "1", "supplements": [supplement]}} if supplement else {}
    return _item(drug_key=f"code:yj:{position}111001F1020", position=position, rp_no=position, starts_on=_day(4),
                 ends_on=_day(10), timings=_SLOTS, **direction)


def _rule(value, *, line=None, timings=None):
    """行を指定しなければ処方全体への指示。"""
    targets = [{"scope": "line", "number": line}] if line else [{"scope": "prescription"}]
    rule = dict(_inst(value=value), targets=targets)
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
                                                            instructions=[_rule(value, line=1)])
                self.assertEqual((held["unresolved_reasons"], held["planned_doses"]), ([reason], None))
                # 指示のない薬は休薬もせず、行の期間の毎日を数える。
                self.check(other, range(4, 11))


def _bid(key, rp_no, supplement=None, **fields):
    row = _drug(key, rp_no, amount="2", slots=tuple(_SLOTS), days=14, started_on=_day(4),
                code="1012040400000000", usage="１日２回朝夕食後　服用", **fields)
    row["direction"]["supplements"] = [supplement] if supplement else []
    return row


def _saved_rule(kind, value, slot, first=4):
    return {"kind": kind, "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [{"scope": "line", "number": 1}], "timings": [slot],
            "starts_on": _day(first), "ends_on": _day(17), "value": value}


class SupplementedPrescriptionApi(TestCase):
    def test_saved_originals_survive_while_only_the_supplemented_rp_has_no_doses(self):
        quantity = {"amount": "1/2", "unit": "錠", "basis": "product", "meaning": "single"}
        crush = {"method": "crush"}
        for supplement, reason in (_TAPER, _DIALYSIS):
            for schedule in (_DAILY, _CYCLE):
                with (self.subTest(supplement=supplement["text"], pattern=schedule["pattern"]),
                      patch("mcs_util.load_config", return_value={}), TemporaryDirectory() as folder):
                    db = kit.connect(Path(folder) / "synthetic.db")
                    try:
                        with _world(db) as world:
                            self.check(world, supplement, reason,
                                       [_saved_rule("schedule", dict(schedule, quantity=quantity), "morning"),
                                        _saved_rule("processing", crush, "evening")])
                    finally:
                        db.close()

    def check(self, w, supplement, reason, rules):
        # 補足は剤の用法に付くので同じ剤の2薬に及ぶ。追加指示は1行目だけを指す。
        lines = [_bid("A", 1, supplement), _bid("C", 1, supplement), _bid("B", 2)]
        sent = deepcopy((lines, rules))
        saved = w.create(_day(4), lines, instructions=rules)

        def read():
            return w.read(id=saved["prescription_id"])["items"][0]

        stored = read()
        self.assertEqual(stored["instructions"], rules)
        history = [row["line"] for row in w.regular(day="2027-02-01")[0]["rows"]]
        for shown in (stored["lines"], history):
            self.assertEqual([(line["direction"]["supplements"], sorted(line["timings"]), line["dosage"]["amount"],
                               line["days"]) for line in shown],
                             [(line["direction"]["supplements"], sorted(_SLOTS), "2", 14) for line in lines])

        values = w.values(_day(4), lines, instructions=rules)
        del values["patient_id"]
        editing = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        total = w.db.total_changes
        shown = w.write("prescription.preview", {**editing, "values": values, "schedule_preview": {
            "operation": {"kind": "days", "targets": {"positions": [1, 2, 3]}},
            "changes": [{"position": n, "days": 7} for n in (1, 2, 3)]}})["schedule_preview"]
        for row in shown["lines"][:2]:
            self.assertEqual((row["decision"], row["reasons"]), ("hold", ["comparison_unresolved"]))
            for side in ("before", "after"):
                self.assertEqual(row["input"][side]["unresolved_reasons"], [reason])
                # 朝の指示があっても、未確定の薬に日別の朝1回は割り当てない。
                self.assertEqual([row[side][key] for key in ("status", "first_dose", "dosing_days", "planned_doses")],
                                 ["unresolved", None, None, None])
            self.assertEqual((row["diff"]["added_doses"], row["diff"]["removed_doses"]), ([], []))
        other = shown["lines"][2]
        self.assertEqual((other["decision"], other["reasons"], other["before"]["planned_doses"],
                          other["after"]["planned_doses"]), ("eligible", [], 28, 14))
        self.assertEqual([(group["positions"], group["status"]) for group in shown["target_groups"]],
                         [([1, 2], "hold"), ([3], "eligible")])

        self.assertEqual(w.db.total_changes, total)

        # 夕の加工指示は時点と期間で照合できる。朝の同じ加工は重ならず、夕の2件目は試算でも保存でも拒否する。
        def added(slot, base):
            second = _saved_rule("processing", dict(rules[1]["value"]), slot, first=11)
            return dict(base, instructions=[*rules, second])

        def refused(op, body):
            with self.assertRaises(InvalidFields) as error:
                w.write(op, body)
            self.assertEqual(error.exception.fields, ["instructions.3.conflict"])

        morning = {**editing, "values": added("morning", values)}
        update = dict(morning, expected_digest=w.write("prescription.preview", morning)["digest"])
        create = w.request(added("morning", w.values(_day(4), lines)))
        total = w.db.total_changes
        for op, body in (("prescription.preview", morning), ("prescription.update", update),
                         ("prescription.create", create)):
            refused(op, dict(body, values=added("evening", body["values"])))
        self.assertEqual((w.db.total_changes, read(), (lines, rules)), (total, stored, sent))
        # 同じ要求は指示が朝なら保存できるので、拒否の理由は夕の重複だけ。
        for op, body in (("prescription.create", create), ("prescription.update", update)):
            self.assertEqual(len(w.write(op, body)["record"]["instructions"]), 3)
