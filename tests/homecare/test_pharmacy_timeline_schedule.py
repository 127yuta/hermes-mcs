"""薬の年表が指定日と段階を原指示のまま渡し、見込み・残薬・重なる処方を変えないこと。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_testkit import connect, staff_and_patient
import pharmacy_copy
import pharmacy_drug_timeline as timeline
import pharmacy_expected as expected
import pharmacy_matching as matching
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products
import pharmacy_supply_observations as observations
from rx_testkit import line
from test_pharmacy_schedule_period import ISSUED, _schedule

LEAP, LATER = "2028-02-29", "2028-03-04"


def _step(amount, timing, **fields):
    return {"quantity": {"amount": amount, "unit": "錠", "basis": "product", "meaning": "single"},
            "timings": [timing], "per_day": 1, **fields}


def _dates(**fields):
    instruction = _schedule(None, pattern="specific_dates", **fields)
    instruction["value"].update(dates=[LEAP, LATER], dose_days=2)
    return instruction


class TimelineSchedule(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = staff_and_patient(self.db)
        self.enterContext(patch.object(pharmacy_rx_products, "_lookup", return_value={}))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", return_value=None))
        self.enterContext(patch.object(matching.homecare_visits, "site_today", return_value="2028-03-01"))

    def save(self, rules, *lines, source="合成医院"):
        values = {"patient_id": self.patient, "issued_on": ISSUED, "institution": source,
                  "lines": list(lines), "instructions": rules}
        preview = prescriptions.draft(self.db, values)
        return prescriptions.create(self.db, values, actor=self.actor, expected_digest=preview["digest"])

    def read(self):
        before = self.db.total_changes
        data = timeline.timeline(self.db, self.patient, start="2028-02-01", end="2028-03-31", today="2028-03-01")
        self.assertEqual(self.db.total_changes, before)
        return data["rows"]

    def test_dates_keep_one_course_separate_from_a_second_prescription_and_out_of_daily_supply(self):
        rx = self.save([_dates()], line(days=2))
        self.assertEqual(expected.expected_next(self.db, self.patient), "2028-03-05")
        series, = expected.series_many(self.db, [self.patient])[self.patient].values()
        counted, skipped, (bounds,) = observations._countable(series[0]["lines"], ISSUED)
        self.assertEqual((counted, skipped, [day.isoformat() for day in bounds]), ([], {"spacing": 1}, [LATER, LATER]))
        other = self.save([], line(days=2, started_on="2028-03-01"), source="合成第二医院")
        row, = self.read()
        first, second = row["items"]
        self.assertEqual([item["prescription_id"] for item in row["items"]],
                         [rx["prescription_id"], other["prescription_id"]])
        self.assertEqual((first["start"], first["end"], first["schedules"]),
                         (LEAP, LATER, [{"status": "confirmed", "pattern": "specific_dates",
                                         "dates": [LEAP, LATER], "dose_days": 2}]))
        self.assertNotIn("schedules", second)
        self.assertNotEqual(first["lane"], second["lane"])
        self.assertEqual(row["gaps"], [])
        _, matched = matching._course(self.db, self.patient)
        self.assertCountEqual([m["prescription_id"] for m in matched], [rx["prescription_id"], other["prescription_id"]])
        self.assertEqual(expected.expected_next(self.db, self.patient), "2028-03-05")

    def test_steps_keep_their_dates_quantities_and_timings_without_filling_missing_days(self):
        taper = _schedule(None, pattern="titration", target={"scope": "line", "number": 1})
        taper["value"].update(direction="decrease", steps=[
            _step("2", "morning", starts_on="2028-02-28", ends_on=LEAP, days=2),
            _step("0.5", "evening", starts_on=LATER, ends_on="2028-03-06", days=3)])
        alternating = _schedule("specified_date", pattern="alternating", starts_on=LEAP, ends_on=LATER,
                                target={"scope": "rp", "number": 2})
        alternating["value"]["steps"] = [_step("1/2", "morning"), _step("1", "evening")]
        self.save([taper, alternating], line(days=5), line("合成薬B", 2, drug_code="690000002", days=5))
        items = {i["position"]: i for row in self.read() for i in row["items"]}
        for pos, instruction in enumerate((taper, alternating), 1):
            displayed, = items[pos]["schedules"]
            self.assertEqual(displayed["steps"], instruction["value"]["steps"])
            self.assertFalse({"origin", "targets", "value"} & displayed.keys())
        self.assertEqual(items[1]["schedules"][0]["direction"], "decrease")
        self.assertEqual(items[2]["schedules"][0]["start_basis"], "specified_date")
        self.assertEqual(expected.expected_next(self.db, self.patient), "2028-03-07")

    def test_unknown_first_start_is_not_supplied_by_a_later_step(self):
        rule = _schedule("first_dose", pattern="titration")
        rule["value"]["steps"] = [_step("2", "morning", ends_on=LEAP),
                                  _step("1", "evening", starts_on=LATER, ends_on="2028-03-06")]
        self.save([rule], line(days=5))
        item, = self.read()[0]["items"]
        self.assertEqual((item["mark"], item["start_unknown"], item["start"], item["end"], item["recorded_end"]),
                         ("unknown", True, ISSUED, None, "2028-03-06"))
        self.assertNotIn("starts_on", item["schedules"][0]["steps"][0])

    def test_specific_mornings_do_not_replace_the_ordinary_evening_or_leak_into_another_line(self):
        morning = _dates(timings=["morning"])
        self.save([morning], line(days=7, started_on=LEAP, amount="2", per_day=2, timings=["morning", "evening"]),
                  line("合成薬B", 2, drug_code="690000002", days=7, started_on=LEAP, per_day=1, timings=["evening"]))
        items = {i["position"]: i for row in self.read() for i in row["items"]}
        self.assertEqual(items[1]["daily_periods"], [{"start": LEAP, "end": "2028-03-06", "timings": ["evening"]}])
        self.assertEqual(items[1]["schedules"][0]["timings"], ["morning"])
        self.assertNotIn("schedules", items[2])
        self.assertNotIn("daily_periods", items[2])
        self.assertEqual((items[2]["start"], items[2]["end"]), (LEAP, "2028-03-06"))

    def test_shared_instruction_keeps_only_each_lines_timings_and_leaves_the_prescription_intact(self):
        self.save([_dates(timings=["morning", "evening"])],
                  line(days=2, per_day=1, timings=["morning"]),
                  line("合成薬B", 2, drug_code="690000002", days=2, per_day=1, timings=["evening"]))
        data = timeline.timeline(self.db, self.patient, start=LEAP, end=LATER, today="2028-03-02")
        items = {i["position"]: i for row in data["rows"] for i in row["items"]}
        original, = data["prescriptions"][0]["instructions"]
        self.assertCountEqual(original["timings"], ["morning", "evening"])
        for pos, timing in enumerate(("morning", "evening"), 1):
            schedule, = items[pos]["schedules"]
            self.assertEqual(schedule["timings"], [timing])
            self.assertEqual(schedule["dates"], [LEAP, LATER])
            self.assertNotIn("daily_periods", items[pos])

    def test_shared_steps_use_their_own_timings_preserve_stage_numbers_and_leave_the_original_intact(self):
        taper = _schedule(None, pattern="titration", timings=["morning", "evening"])
        taper["value"].update(direction="decrease", steps=[
            _step("2", "morning", starts_on="2028-02-28", ends_on=LEAP),
            _step("0.5", "evening", starts_on=LATER, ends_on="2028-03-06")])
        self.save([taper], line(days=2, per_day=1, timings=["morning"]),
                  line("合成薬B", 2, drug_code="690000002", days=3, per_day=1, timings=["evening"]))
        data = timeline.timeline(self.db, self.patient, start=LEAP, end=LATER, today="2028-03-02")
        items = {i["position"]: i for row in data["rows"] for i in row["items"]}
        original, = data["prescriptions"][0]["instructions"]
        steps = taper["value"]["steps"]
        self.assertEqual(original["value"]["steps"], steps)
        self.assertCountEqual(original["timings"], ["morning", "evening"])
        excluded = {"not_applicable": True}
        self.assertEqual(items[1]["schedules"][0]["steps"], [steps[0], excluded])
        self.assertEqual(items[2]["schedules"][0]["steps"], [excluded, steps[1]])
        self.assertEqual(expected.expected_next(self.db, self.patient), "2028-03-07")

    def test_multi_rp_date_does_not_assign_the_combined_frequency_to_either_line(self):
        dates = _dates(timings=["morning", "evening"])
        dates["targets"] = [{"scope": "rp", "number": i} for i in (1, 2)]
        quantity = _step("1", "morning")["quantity"]
        dates["value"].update(quantity=quantity, per_day=2)
        self.save([dates], line(days=2, per_day=1, timings=["morning"]),
                  line("合成薬B", 2, drug_code="690000002", days=2, per_day=1, timings=["evening"]))
        data = timeline.timeline(self.db, self.patient, start=LEAP, end=LATER, today="2028-03-02")
        original, = data["prescriptions"][0]["instructions"]
        self.assertEqual(original["value"]["per_day"], 2)
        for row in data["rows"]:
            item, = row["items"]
            schedule, = item["schedules"]
            self.assertEqual(schedule["timings"], [["morning"], ["evening"]][item["position"] - 1])
            self.assertEqual(schedule["quantity"], quantity)
            self.assertNotIn("per_day", schedule)
            self.assertTrue(schedule["per_day_unknown"])

    def test_untimed_shared_totals_are_not_per_drug_but_a_single_target_keeps_its_own_dose(self):
        dates = _dates()
        dates["value"].update(per_day=2, quantity={"amount": "3", "unit": "錠", "basis": "product", "meaning": "day"})
        a = line(days=2, per_day=1, timings=["morning"])
        b = line("合成薬B", 2, drug_code="690000002", days=2, per_day=1, timings=["evening"])
        both = self.save([dates], a, b)
        multi = self.save([{**dates, "targets": [{"scope": "rp", "number": n} for n in (1, 2)]}],
                          a, b, source="合成第二医院")
        only = self.save([dates], line(days=2, per_day=2, amount="3", timings=["morning", "evening"]),
                         source="合成第三医院")
        data = timeline.timeline(self.db, self.patient, start=LEAP, end=LATER, today="2028-03-02")
        shared = {both["prescription_id"], multi["prescription_id"]}
        items = [item for row in data["rows"] for item in row["items"]]
        self.assertEqual(len(items), 5)
        for item in items:
            schedule, = item["schedules"]
            if item["prescription_id"] in shared:
                self.assertEqual(schedule, {"status": "confirmed", "pattern": "specific_dates", "dates": [LEAP, LATER],
                                            "dose_days": 2, "quantity_unknown": True, "per_day_unknown": True})
            else:
                self.assertEqual(item["prescription_id"], only["prescription_id"])
                self.assertEqual(schedule, {"status": "confirmed", **dates["value"]})
        for rx in data["prescriptions"]:
            self.assertEqual(rx["instructions"][0]["value"], dates["value"])
        self.assertEqual(expected.expected_next(self.db, self.patient), "2028-03-05")

    def test_untimed_steps_keep_only_the_single_dose_of_a_shared_instruction(self):
        taper = _schedule(None, pattern="titration")
        single = _step("1/2", "morning")["quantity"]
        taper["value"]["steps"] = [
            {"starts_on": "2028-02-28", "ends_on": LEAP, "per_day": 2, "quantity": single},
            {"starts_on": LATER, "ends_on": "2028-03-06", "quantity": {**single, "amount": "6", "meaning": "total"}}]
        self.save([taper], line(days=2, per_day=1, timings=["morning"]),
                  line("合成薬B", 2, drug_code="690000002", days=3, per_day=1, timings=["evening"]))
        self.save([taper], line(days=2), line("合成薬B", 2, drug_code="690000002", days=3), source="合成第二医院")
        for row in self.read():
            self.assertEqual(len(row["items"]), 2)
            for item in row["items"]:
                first, second = item["schedules"][0]["steps"]
                self.assertEqual(first, {"starts_on": "2028-02-28", "ends_on": LEAP, "quantity": single,
                                         "per_day_unknown": True})
                self.assertEqual(second, {"starts_on": LATER, "ends_on": "2028-03-06", "quantity_unknown": True})

    def test_a_partial_step_ends_before_the_other_timing_without_inventing_a_start(self):
        taper = _schedule("specified_date", pattern="titration", starts_on="2028-02-28", timings=["morning", "evening"])
        taper["value"]["steps"] = [_step("2", "morning", ends_on=LEAP),
                                    _step("0.5", "evening", starts_on=LATER, ends_on="2028-03-06")]
        self.save([taper], line(days=2, per_day=1, timings=["morning"]),
                  line("合成薬B", 2, drug_code="690000002", days=3, per_day=1, timings=["evening"]))
        morning, evening = [row["items"][0] for row in self.read()]
        rule, = morning["schedules"]
        self.assertEqual(rule["bounds"], {"start": "2028-02-28", "end": LEAP})
        self.assertNotIn("starts_on", rule["steps"][0])
        self.assertEqual(rule["steps"][1], {"not_applicable": True})
        self.assertEqual(evening["schedules"][0]["bounds"], {"start": LATER, "end": "2028-03-06"})
        self.assertEqual([(i["start"], i["end"]) for i in (morning, evening)], [("2028-02-28", "2028-03-06")] * 2)
        self.assertEqual(expected.expected_next(self.db, self.patient), "2028-03-07")

    def test_calendar_days_belong_to_the_original_instruction_even_if_another_timing_runs_longer(self):
        taper = _schedule(None, pattern="titration", timings=["morning", "evening"])
        early = _step("2", "morning", starts_on="2028-02-28", ends_on=LEAP)
        late = _step("0.5", "evening", starts_on=LATER)
        taper["value"].update(direction="decrease", calendar_days=8, steps=[early, late])
        daily = _schedule("specified_date", starts_on="2028-03-01", ends_on="2028-03-12", timings=["noon"],
                          target={"scope": "line", "number": 3})
        daily["value"].update(per_day=1, quantity=_step("1.25", "noon")["quantity"])
        self.save([taper, daily], line(days=2, per_day=1, timings=["morning"]),
                  line("合成薬B", 2, drug_code="690000002", days=3, per_day=1, timings=["evening"]),
                  line("合成薬C", 3, drug_code="690000003", days=12, amount="2", per_day=2, timings=["noon", "evening"]))
        data = timeline.timeline(self.db, self.patient, start="2028-02-01", end="2028-03-31", today="2028-03-07")
        items = {i["position"]: i for row in data["rows"] for i in row["items"]}
        original = next(inst for inst in data["prescriptions"][0]["instructions"] if inst["value"]["pattern"] == "titration")
        self.assertEqual(original["value"], taper["value"])
        self.assertEqual([items[n]["end"] for n in (1, 2, 3)], ["2028-03-06", "2028-03-06", "2028-03-12"])
        first, = items[1]["schedules"]
        self.assertEqual(first["bounds"], {"start": "2028-02-28", "end": LEAP})
        self.assertEqual(first["steps"], [early, {"not_applicable": True}])
        for pos in (2, 3):
            rule = next(s for s in items[pos]["schedules"] if s["pattern"] == "titration")
            self.assertEqual(rule["bounds"], {"start": LATER, "end": "2028-03-06"})
            self.assertEqual(rule["steps"], [{"not_applicable": True}, late])
            self.assertNotIn("ends_on", rule)
            self.assertEqual(rule["calendar_days"], 8)
        self.assertEqual(items[2]["display_start"], LATER)
        self.assertEqual(items[3]["display_start"], "2028-03-01")
        period, = items[3]["daily_periods"]
        self.assertEqual(period, {"start": "2028-03-01", "end": "2028-03-12", "timings": ["noon"],
                                  "quantity": daily["value"]["quantity"], "per_day": 1})
        self.assertEqual(expected.expected_next(self.db, self.patient), "2028-03-13")

    def test_a_step_outside_its_parent_cannot_borrow_a_sibling_end(self):
        taper = _schedule(None, pattern="titration", timings=["morning", "evening"])
        taper["value"].update(calendar_days=8, steps=[
            _step("2", "morning", starts_on="2028-02-28", ends_on=LEAP),
            _step("0.5", "evening", starts_on="2028-03-09")])
        daily = _schedule("specified_date", starts_on=LEAP, ends_on="2028-03-12", timings=["noon"])
        self.save([daily, taper], line(days=12, amount="2", per_day=2, timings=["noon", "evening"]))
        item, = self.read()[0]["items"]
        rule = next(s for s in item["schedules"] if s["pattern"] == "titration")
        self.assertEqual(item["end"], "2028-03-12")
        self.assertEqual(rule["bounds"]["end"], "2028-03-06")
        self.assertEqual(rule["steps"], [{"not_applicable": True}, taper["value"]["steps"][1]])
        self.assertNotIn("ends_on", rule["steps"][1])

    def test_a_future_step_uses_the_issue_day_lane_even_when_a_sibling_step_is_in_view(self):
        taper = _schedule(None, pattern="titration", timings=["morning", "evening"])
        taper["value"]["steps"] = [_step("2", "morning", starts_on="2028-02-28", ends_on=LEAP),
                                    _step("0.5", "evening", starts_on=LATER, ends_on="2028-03-06")]
        med = line("合成薬B", 2, drug_code="690000002", days=3, per_day=1, timings=["evening"])
        self.save([taper], line(days=2, per_day=1, timings=["morning"]), med)
        self.save([], line("合成薬B", drug_code="690000002", days=1, started_on=ISSUED), source="合成第二医院")
        data = timeline.timeline(self.db, self.patient, start="2028-02-01", end=LEAP, today=LEAP)
        morning, evening = data["rows"]
        self.assertNotIn("display_start", morning["items"][0])
        one_day, later = evening["items"]
        self.assertEqual((later["display_start"], later["start"], later["end"]), (LATER, "2028-02-28", "2028-03-06"))
        self.assertNotEqual(one_day["lane"], later["lane"])
        self.assertEqual(evening["lanes"], 2)
        self.assertEqual(evening["gaps"][0]["from"], "2028-02-27")
        self.assertEqual(evening["gaps"][0]["to"], "2028-02-27")
        on_gap, = timeline.lanes([later.copy()], "2028-02-01", LEAP, [{"from": ISSUED, "to": "2028-02-27"}])
        self.assertEqual(on_gap["lane"], 1)
        self.assertEqual(expected.expected_next(self.db, self.patient), "2028-03-07")

    def test_steps_without_an_outer_timing_are_filtered_and_shared_totals_are_not_divided(self):
        alternating = _schedule("specified_date", pattern="alternating", starts_on=LEAP, ends_on=LATER)
        shared = _step("3", "morning")
        shared.update(timings=["morning", "evening"], per_day=2)
        shared["quantity"]["meaning"] = "day"
        alternating["value"]["steps"] = [shared, _step("0.5", "evening")]
        self.save([alternating], line(days=5, per_day=1, timings=["morning"]))
        schedule, = self.read()[0]["items"][0]["schedules"]
        self.assertEqual(schedule["steps"], [
            {"timings": ["morning"], "per_day_unknown": True, "quantity_unknown": True},
            {"not_applicable": True}])

    def test_multi_rp_steps_inherit_the_parent_scope_without_splitting_doses_or_rewriting_other_lines(self):
        taper = _schedule(None, pattern="titration", timings=["morning", "evening"])
        taper["targets"] = [{"scope": "rp", "number": i} for i in (1, 2)]
        day = {"amount": "3", "unit": "錠", "basis": "product", "meaning": "day"}
        single = {**day, "amount": "1/2", "meaning": "single"}
        taper["value"]["steps"] = [
            {"starts_on": "2028-02-28", "ends_on": LEAP, "quantity": day, "per_day": 2},
            {"starts_on": LATER, "ends_on": "2028-03-06", "quantity": single, "per_day": 2}]
        self.save([taper], line(days=5, per_day=1, timings=["morning"]),
                  line("合成薬B", 2, drug_code="690000002", days=5, amount="2", per_day=2,
                       timings=["morning", "evening"]))
        steps = {i["position"]: i["schedules"][0]["steps"] for row in self.read() for i in row["items"]}
        self.assertEqual(steps[1], [
            {"starts_on": "2028-02-28", "ends_on": LEAP, "quantity_unknown": True, "per_day_unknown": True},
            {"starts_on": LATER, "ends_on": "2028-03-06", "quantity": single, "per_day_unknown": True}])
        self.assertEqual(steps[2], taper["value"]["steps"])

    def test_daily_period_does_not_copy_a_shared_total_or_count_but_keeps_its_dates(self):
        daily = _schedule("first_dose", timings=["noon", "evening"])
        daily["value"].update(per_day=2, quantity={"amount": "6", "unit": "錠", "basis": "product", "meaning": "total"})
        self.save([_dates(timings=["morning"]), daily],
                  line(days=3, started_on=LEAP, per_day=2, amount="2", timings=["morning", "evening"]))
        item, = self.read()[0]["items"]
        period, = item["daily_periods"]
        self.assertEqual(period, {"start": LEAP, "end": "2028-03-02", "timings": ["evening"],
                                  "quantity_unknown": True, "per_day_unknown": True})
        self.assertEqual((item["start"], item["end"]), (LEAP, LATER))


    def test_mixed_daily_and_unresolved_periods_keep_their_own_calculated_end(self):
        alternate = _schedule("first_dose", pattern="every_other_day", timings=["evening"],
                              target={"scope": "line", "number": 1})
        alternate["value"]["calendar_days"] = 3
        daily = _schedule("first_dose", timings=["noon", "evening"], target={"scope": "line", "number": 2})
        self.save([_dates(timings=["morning"]), alternate, daily],
                  line(days=3, started_on=LEAP, per_day=2, amount="2", timings=["morning", "evening"]),
                  line("合成薬B", 2, drug_code="690000002", days=3, started_on=LEAP,
                       per_day=2, amount="2", timings=["morning", "evening"]))
        items = {i["position"]: i for row in self.read() for i in row["items"]}
        intervals = {s["pattern"]: s for i in items.values() for s in i["schedules"]}
        self.assertEqual(intervals["every_other_day"]["bounds"], {"start": LEAP, "end": "2028-03-02"})
        self.assertNotIn("ends_on", intervals["every_other_day"])
        self.assertNotIn("daily_periods", items[1])
        self.assertEqual(intervals["daily"]["timings"], ["evening"])
        self.assertEqual(items[2]["daily_periods"], [{"start": LEAP, "end": "2028-03-02", "timings": ["evening"]}])
        self.assertEqual([items[pos]["end"] for pos in (1, 2)], [LATER, LATER])
        self.assertEqual(expected.expected_next(self.db, self.patient), "2028-03-05")


    def test_an_entered_end_does_not_make_an_interval_a_daily_evening(self):
        self.save([_dates(timings=["morning"])],
                  line(days=4, started_on=LEAP, ended_on="2028-03-06", interval_days=2,
                       amount="2", per_day=2, timings=["morning", "evening"]))
        item, = self.read()[0]["items"]
        self.assertNotIn("daily_periods", item)
        self.assertEqual(item["schedules"][0]["dates"], [LEAP, LATER])

    def test_a_separate_daily_order_keeps_only_its_own_dates(self):
        evening = _schedule("specified_date", starts_on="2028-03-01", ends_on="2028-03-02", timings=["evening"])
        self.save([evening, _dates(timings=["morning"])], line(days=7, amount="2", per_day=2,
                                                              timings=["morning", "evening"]))
        item, = self.read()[0]["items"]
        self.assertEqual(item["daily_periods"], [{"start": "2028-03-01", "end": "2028-03-02", "timings": ["evening"]}])
        self.assertEqual((item["start"], item["end"]), (LEAP, LATER))
