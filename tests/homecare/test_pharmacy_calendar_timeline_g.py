"""#1735 G01〜G06。非連日の指示を、処方の試算と一括日数変更で連日にしないこと。

保存後の薬の年表を読むのはG01・G05・G06だけで、G02〜G04の年表は検査しない。

期待値は `rx_timeline_cases` の正解表を手掛かりにここへ直接書く。製品の展開結果からは作らない。
奇数日の規則と透析日・非透析日の区別は構造化できないため、人が日付を列挙した指示か未解決のままで検査する。
G02の残薬日数換算は `test_pharmacy_residual_uses.py` の `test_weekly_quantity_only_and_cancel` が検査する。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_links
import homecare_testkit as kit
from test_pharmacy_medication_changes import _drug, _world

NEW_YEAR, MONDAY = "2026-12-31", "2027-01-04"
USAGE = {(): "原本で時点を確認", ("morning",): "1日1回朝食後", ("evening",): "1日1回夕食後"}
UNKNOWN = ("unresolved", None, None, None)


def _line(position, key, days, start, *, slots=("morning",), **fields):
    fields.setdefault("usage", USAGE[slots])
    row = _drug(key, position, days=days, slots=slots, started_on=start, **fields)
    if not slots:
        del row["per_day"]
    return row


def _rule(position, value, first=None, last=None):
    period = {"starts_on": first, "ends_on": last} if first else {}
    return {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [{"scope": "line", "number": position}], "value": value, **period}


def _quantity(amount):
    return {"amount": amount, "unit": "錠", "basis": "product", "meaning": "single"}


def _summary(part):
    first, last = part["first_dose"], part["last_dose"]
    return part["status"], first and first["date"], last and last["date"], part["planned_doses"]


class CalendarTimelineG(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "calendar_g.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        homecare_links.link(self.db, self.w.pid, 11, actor=self.w.actor)

    def preview(self, day, lines, rules, changes, *, kind="days"):
        """職員の常駐セッションで試算する。閲覧範囲外は拒否し、試算は保存しない。"""
        body = {"values": self.w.values(day, lines, instructions=rules), "schedule_preview": {
            "operation": {"kind": kind, "days_input": "prescription_days", "targets": {"positions": list(changes)}},
            "changes": [{"position": position, **change} for position, change in changes.items()]}}
        before = self.db.total_changes
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.w.write("prescription.preview", body, allowed={12})
        shown = self.w.write("prescription.preview", body, allowed={11})["schedule_preview"]
        self.assertEqual(self.db.total_changes, before)
        return shown

    def batch(self, day, lines, rules, positions, *, days=14):
        shown = self.preview(day, lines, rules, {position: {"days": days} for position in positions})
        return shown, {row["position"]: row for row in shown["lines"]}

    def dates(self, day, lines, rules):
        """全行を初日だけに縮める試算の差分から、縮める前の服用日を読む。"""
        changes = {n: {"days": 1, "ended_on": row["started_on"]} for n, row in enumerate(lines, 1)}
        rows = self.preview(day, lines, rules, changes, kind="line")["lines"]
        return [[row["before"]["first_dose"]["date"], *(dose["date"] for dose in row["diff"]["removed_doses"])]
                for row in rows]

    def assert_unmoved(self, row, expected):
        self.assertEqual((_summary(row["before"]), _summary(row["after"])), (expected, expected))
        self.assertEqual((row["diff"]["added_doses"], row["diff"]["removed_doses"]), ([], []))

    def assert_held(self, row, expected):
        """一括変更の対象にしても保留となり、服用日も回数も増えない。"""
        self.assertEqual((row["targeted"], row["decision"]), (True, "hold"))
        self.assert_unmoved(row, expected)

    def assert_outside(self, row, expected):
        self.assertEqual((row["targeted"], row["decision"]), (False, "outside_scope"))
        self.assert_unmoved(row, expected)

    def timeline(self, day, lines, rules):
        saved = self.w.create(day, lines, instructions=rules)

        def read(allowed):
            return homecare_api.read(self.db, "pharmacy/drug-timeline",
                                     {"patient": self.w.pid, "from": "2026-12-01", "to": "2027-02-28"},
                                     registry=kit.REGISTRY, allowed=allowed)

        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            read({12})
        items = {item["position"]: item for row in read({11})["timeline"]["rows"] for item in row["items"]
                 if item["prescription_id"] == saved["prescription_id"]}
        return self.w.saved_course(saved), items

    def test_g01_alternate_days_and_odd_days_stay_distinct_across_the_year(self):
        lines = [_line(1, "A", 5, NEW_YEAR, ended_on="2027-01-04"), _line(2, "Z", 5, NEW_YEAR, ended_on="2027-01-04")]
        alternate, daily = self.dates(NEW_YEAR, lines, [_rule(1, {"pattern": "every_other_day"})])
        self.assertEqual(alternate, ["2026-12-31", "2027-01-02", "2027-01-04"])
        self.assertEqual(daily, ["2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03", "2027-01-04"])

        odd_dates = ["2026-12-31", "2027-01-01", "2027-01-03"]
        rules = [_rule(1, {"pattern": "every_other_day"}, NEW_YEAR, "2027-01-04"),
                 _rule(2, {"pattern": "specific_dates", "dates": odd_dates}, NEW_YEAR, "2027-01-03")]
        lines = [_line(1, "A", 5, NEW_YEAR), _line(2, "B", 4, NEW_YEAR), _line(3, "Z", 5, NEW_YEAR)]
        _, rows = self.batch(NEW_YEAR, lines, rules, (1, 2))
        self.assert_held(rows[1], ("resolved", NEW_YEAR, "2027-01-04", 3))
        self.assert_held(rows[2], ("resolved", NEW_YEAR, "2027-01-03", 3))
        self.assert_outside(rows[3], ("resolved", NEW_YEAR, "2027-01-04", 5))
        _, items = self.timeline(NEW_YEAR, lines, rules)
        self.assertEqual(items[2]["schedules"][0]["dates"], odd_dates)

        # 「奇数日」という本文だけでは日付を組み立てない。隔日にも毎日にも置き換えない。
        lines[1] = _line(2, "B", 4, NEW_YEAR, usage="奇数日の朝")
        _, rows = self.batch(NEW_YEAR, lines, rules[:1], (1, 2))
        self.assert_held(rows[2], UNKNOWN)
        self.assert_outside(rows[3], ("resolved", NEW_YEAR, "2027-01-04", 5))

    def test_g02_weekly_monday_is_not_extended_to_every_day(self):
        weekly = {"pattern": "weekdays", "weekdays": ["mon"]}
        lines = [_line(n, key, 15, MONDAY, ended_on="2027-01-18") for n, key in enumerate("AZ", 1)]
        mondays, daily = self.dates(MONDAY, lines, [_rule(1, weekly)])
        self.assertEqual(mondays, ["2027-01-04", "2027-01-11", "2027-01-18"])
        self.assertEqual(len(daily), 15)

        lines = [_line(1, "A", 15, MONDAY), _line(2, "Z", 15, MONDAY)]
        _, rows = self.batch(MONDAY, lines, [_rule(1, weekly, MONDAY, "2027-01-18")], (1,), days=28)
        self.assert_held(rows[1], ("resolved", MONDAY, "2027-01-18", 3))
        self.assert_outside(rows[2], ("resolved", MONDAY, "2027-01-18", 15))

    def test_g03_dialysis_dependent_lines_are_not_distributed_daily(self):
        lines = [_line(1, "A", 4, MONDAY, comment="透析日に服用"), _line(2, "B", 4, MONDAY, comment="非透析日に服用"),
                 _line(3, "Z", 4, MONDAY)]
        z = ("resolved", MONDAY, "2027-01-07", 4)
        shown, rows = self.batch(MONDAY, lines, [], (1, 2))
        self.assert_held(rows[1], UNKNOWN)
        self.assert_held(rows[2], UNKNOWN)
        self.assert_outside(rows[3], z)
        self.assertFalse(shown["validation"]["applicable"])
        shown, _ = self.batch(MONDAY, lines, [], (1, 2, 3))
        self.assertEqual((shown["validation"]["applicable"], shown["validation"]["partial_allowed"]), (False, False))
        shown, rows = self.batch(MONDAY, lines, [], (3,))
        self.assertTrue(shown["validation"]["applicable"])
        self.assertEqual(_summary(rows[3]["after"]), ("resolved", MONDAY, "2027-01-17", 14))

        # 日付を人が記録した場合も、列挙した日だけを保持する（透析予定そのものは保存しない）。
        dated = [_rule(1, {"pattern": "specific_dates", "dates": ["2027-01-04", "2027-01-06"]}),
                 _rule(2, {"pattern": "specific_dates", "dates": ["2027-01-05", "2027-01-07"]})]
        lines = [_line(n, key, 4, MONDAY) for n, key in enumerate("ABZ", 1)]
        _, rows = self.batch(MONDAY, lines, dated, (1, 2))
        self.assert_held(rows[1], ("resolved", "2027-01-04", "2027-01-06", 2))
        self.assert_held(rows[2], ("resolved", "2027-01-05", "2027-01-07", 2))
        self.assert_outside(rows[3], z)

    def test_g04_a_rest_period_is_not_filled_by_a_batch_change(self):
        cycle = {"pattern": "cycle", "on_days": 3, "off_days": 4, "phase": "on", "cycles": 1}
        lines = [_line(n, key, 7, MONDAY, ended_on="2027-01-10") for n, key in enumerate("AZ", 1)]
        dosing, daily = self.dates(MONDAY, lines, [_rule(1, cycle)])
        self.assertEqual(dosing, ["2027-01-04", "2027-01-05", "2027-01-06"])
        self.assertEqual(len(daily), 7)

        lines = [_line(1, "A", 7, MONDAY), _line(2, "Z", 7, MONDAY)]
        _, rows = self.batch(MONDAY, lines, [_rule(1, cycle, MONDAY, "2027-01-10")], (1,))
        self.assert_held(rows[1], ("resolved", MONDAY, "2027-01-06", 3))
        self.assert_outside(rows[2], ("resolved", MONDAY, "2027-01-10", 7))

    def test_g05_titration_keeps_each_stage_and_does_not_repeat_the_largest_dose(self):
        stages = [("2027-01-04", "1"), ("2027-01-05", "2"), ("2027-01-06", "1")]
        rules = [_rule(1, {"pattern": "titration", "steps": [
            {"quantity": _quantity(amount), "starts_on": day, "ends_on": day} for day, amount in stages]})]
        lines = [_line(1, "A", 3, MONDAY), _line(2, "Z", 3, MONDAY)]
        three_days = ("resolved", MONDAY, "2027-01-06", 3)
        _, rows = self.batch(MONDAY, lines, rules, (1,))
        self.assert_held(rows[1], three_days)
        self.assert_outside(rows[2], three_days)

        _, items = self.timeline(MONDAY, lines, rules)
        shown, = items[1]["schedules"]
        self.assertEqual([(s["starts_on"], s["ends_on"], s["quantity"]["amount"]) for s in shown["steps"]],
                         [(day, day, amount) for day, amount in stages])
        self.assertEqual((items[1]["start"], items[1]["end"]), (MONDAY, "2027-01-06"))
        self.assertNotIn("schedules", items[2])

    def test_g06_missing_times_in_alternating_and_unequal_doses_stay_missing(self):
        rules = [_rule(1, {"pattern": "alternating", "steps": [
            {"quantity": _quantity("1"), "timings": ["morning"]}, {"quantity": _quantity("2")}]},
            MONDAY, "2027-01-07")]
        unequal = _line(2, "B", 4, MONDAY, slots=("evening",), usage="1日2回")
        unequal.update(per_day=2, dosage=dict(unequal["dosage"], amount="3", portions=["1", "2"]))
        # Aの用法は回数まで読める文にし、欠けるのを薬の時点だけにする。
        untimed = _line(1, "A", 4, MONDAY, slots=(), usage="1日1回")
        untimed["per_day"] = 1
        lines = [untimed, unequal, _line(3, "Z", 4, MONDAY)]
        z = ("resolved", MONDAY, "2027-01-07", 4)
        _, rows = self.batch(MONDAY, lines, rules, (1, 2))
        self.assert_held(rows[1], UNKNOWN)
        self.assert_held(rows[2], UNKNOWN)
        self.assertEqual([rows[n]["input"]["before"]["unresolved_reasons"] for n in (1, 2)],
                         [["timings_unresolved"], ["per_day_timings_conflict"]])
        self.assert_outside(rows[3], z)

        # 対照: Aに朝の時点を足すだけで、同じ交互指示は解決する。
        _, rows = self.batch(MONDAY, [dict(untimed, timings=["morning"]), *lines[1:]], rules, (1, 2))
        self.assert_held(rows[1], z)
        self.assertEqual(rows[1]["input"]["before"]["unresolved_reasons"], [])

        saved, items = self.timeline(MONDAY, lines, rules)
        self.assertEqual([(row["timings"], row["per_day"], row["dosage"]["portions"]) for row in saved["lines"]],
                         [([], 1, []), (["evening"], 2, ["1", "2"]), (["morning"], 1, [])])
        shown, = items[1]["schedules"]
        self.assertEqual([(s["quantity"]["amount"], s.get("timings")) for s in shown["steps"]],
                         [("1", ["morning"]), ("2", None)])
