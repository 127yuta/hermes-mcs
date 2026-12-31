"""追加指示の開始根拠と日付を、下書き・保存後の見込み・年表・残薬・照合で突き合わせる。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_testkit import REGISTRY, connect, patient, staff_and_patient
import pharmacy_api
import pharmacy_copy
import pharmacy_drug_timeline as timeline
import pharmacy_expected as expected
import pharmacy_matching as matching
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products
import pharmacy_supply
import pharmacy_supply_observations as observations
import pharmacy_visit_candidates as candidates
from rx_testkit import line

ISSUED = "2028-02-26"


def _schedule(basis, *, target=None, pattern="daily", **period):
    value = {"pattern": pattern}
    if basis:
        value["start_basis"] = basis
    return {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [target or {"scope": "prescription"}], "value": value, **period}


def _course(*instructions, **fields):
    return {"line_kind": "regular", "days": 7, "started_on": None, "ended_on": None,
            "schedule_instructions": instructions, **fields}


class SchedulePeriod(TestCase):
    def test_a_duration_does_not_supply_the_start_even_among_other_instructions(self):
        known = _schedule("specified_date", starts_on="2028-02-28", ends_on="2028-03-02", timings=["morning"])
        for basis in ("after_current_finish", "first_dose", "unknown", None):
            missing = _schedule(basis, timings=["evening"])
            missing["value"].update(calendar_days=7, dose_days=7)
            for schedules in ((missing,), (known, missing), (missing, known)):
                with self.subTest(basis=basis, schedules=schedules):
                    course = _course(*schedules)
                    self.assertEqual(expected.line_period(course, ISSUED),
                                     {"mark": "unknown", "reason": "schedule_uncertain"})
                    self.assertIsNone(expected.expected_after([course], ISSUED))

    def test_inactive_instructions_leave_the_ordinary_issue_day_estimate_intact(self):
        for course in (_course(), _course({"status": "none"}), _course({"status": "not_applicable"})):
            self.assertEqual(expected.line_period(course, ISSUED)["derivation"], "issue_day_substituted")
            self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-04")

    def test_explicit_dates_and_non_daily_end_only_schedules(self):
        dates = _schedule(None, pattern="specific_dates", ends_on="2028-03-04")
        dates["value"]["dates"] = ["2028-02-29", "2028-03-04"]
        self.assertEqual(expected.line_period(_course(dates), ISSUED)["start"], "2028-02-29")
        steps = [{"quantity": {"amount": amount, "unit": "錠", "basis": "product", "meaning": "single"}}
                 for amount in ("2", "1")]
        for pattern, fields in (("every_other_day", {}), ("weekdays", {"weekdays": ["mon", "wed", "fri"]}),
                                ("cycle", {"on_days": 3, "off_days": 2}), ("alternating", {"steps": steps}),
                                ("titration", {"steps": steps})):
            with self.subTest(pattern=pattern):
                instruction = _schedule("first_dose", pattern=pattern, ends_on="2028-03-04")
                instruction["value"].update(fields)
                course = _course(instruction)
                self.assertEqual(expected.line_period(course, ISSUED)["mark"], "unknown")
                self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-05")

    def test_a_non_daily_calendar_span_is_not_extra_days_of_daily_supply(self):
        instruction = _schedule("specified_date", pattern="every_other_day", starts_on="2028-02-29")
        instruction["value"].update(calendar_days=13, dose_days=7)
        course = _course(instruction, started_on="2028-02-29")
        self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-13")
        counted, skipped, (bounds,) = observations._countable([course], ISSUED)
        self.assertEqual((counted, skipped), ([], {"spacing": 1}))
        self.assertEqual([day.isoformat() for day in bounds], ["2028-03-12", "2028-03-12"])

    def test_a_conditional_schedule_keeps_a_recorded_end_without_counting_the_course(self):
        for instruction_end, line_end, wanted in (
                ("2028-03-10", "2028-03-08", "2028-03-10"), (None, "2028-03-08", "2028-03-08"),
                (None, None, None)):
            with self.subTest(instruction_end=instruction_end, line_end=line_end):
                period = {"ends_on": instruction_end} if instruction_end else {}
                instruction = _schedule("first_dose", pattern="prn_conditional", **period)
                instruction["value"]["condition"] = "合成条件"
                course = _course(instruction, started_on="2028-02-27", ended_on=line_end)
                found = expected.line_period(course, ISSUED)
                self.assertEqual(found["mark"], "point")
                if wanted:
                    self.assertEqual(found["recorded_end"].isoformat(), wanted)
                else:
                    self.assertNotIn("recorded_end", found)
                self.assertIsNone(expected.expected_after([course], ISSUED))

    def test_a_conditional_timing_cannot_supply_a_siblings_end(self):
        def rule(timing, end, pattern="prn_conditional"):
            entry = _schedule("first_dose", pattern=pattern, timings=[timing], ends_on=end)
            if pattern == "prn_conditional":
                entry["value"]["condition"] = "合成条件"
            return entry

        evening = rule("bedtime", "2028-03-10")
        for morning, wanted in ((rule("morning", "2028-03-08", "daily"), None),
                                (rule("morning", "2028-03-12"), None),
                                (rule("morning", None), None),
                                (rule("morning", "2028-03-10"), "2028-03-10"),
                                (rule("morning", "2028-03-10", "daily"), "2028-03-10")):
            for rules in ((morning, evening), (evening, morning)):
                with self.subTest(rules=rules):
                    course = _course(*rules, started_on="2028-02-27", timings=["morning", "bedtime"])
                    found = expected.line_period(course, ISSUED)
                    self.assertEqual(found["mark"], "point")
                    self.assertEqual(found.get("recorded_end") and found["recorded_end"].isoformat(), wanted)
                    self.assertIsNone(expected.expected_after([course], ISSUED))
        partial = _course(evening, started_on="2028-02-27", timings=["morning", "bedtime"])
        self.assertNotIn("recorded_end", expected.line_period(partial, ISSUED))

    def test_a_timed_exception_cannot_set_the_end_when_line_timings_are_unknown(self):
        night = _schedule("first_dose", pattern="prn_conditional", timings=["bedtime"], ends_on="2028-03-10")
        night["value"]["condition"] = "合成条件"
        for timings in ([], ["bedtime"], ["bedtime", "bedtime"]):
            with self.subTest(timings=timings):
                course = _course(night, started_on="2028-02-27", ended_on="2028-03-19",
                                 timings=timings, per_day=2, usage="1日2回朝食後と就寝前")
                found = expected.line_period(course, ISSUED)
                self.assertEqual(found["mark"], "point")
                self.assertNotIn("recorded_end", found)
                self.assertIsNone(expected.expected_after([course], ISSUED))

    def test_prn_interval_uses_the_instruction_or_the_row_but_never_the_issue_date(self):
        instruction = _schedule(None, pattern="prn_conditional")
        instruction["value"].update(condition="発熱時", calendar_days=2)
        course = _course(line_kind="prn", days=None, started_on="2028-02-28")
        self.assertEqual(expected.schedule_interval(course, ISSUED, dict(instruction, starts_on="2028-03-02")),
                         ("2028-03-02", "2028-03-03", ()))
        self.assertEqual(expected.schedule_interval(course, ISSUED, instruction), ("2028-02-28", "2028-02-29", ()))
        self.assertEqual(expected.schedule_interval(dict(course, started_on=None), ISSUED, instruction), (None, None, ()))
        instruction["value"]["start_basis"] = "unknown"
        self.assertEqual(expected.schedule_interval(course, ISSUED, instruction), (None, None, ()))

    def test_a_later_titration_step_cannot_supply_the_missing_first_start(self):
        instruction = _schedule("first_dose", pattern="titration")
        quantity = {"amount": "2", "unit": "錠", "basis": "product", "meaning": "single"}
        instruction["value"]["steps"] = [
            {"quantity": quantity, "ends_on": "2028-02-29"},
            {"quantity": {**quantity, "amount": "1"}, "starts_on": "2028-03-01", "ends_on": "2028-03-03"},
        ]
        course = _course(instruction)
        self.assertEqual(expected.line_period(course, ISSUED)["mark"], "unknown")
        self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-04")
        instruction["value"]["steps"][0]["starts_on"] = "2028-02-27"
        self.assertEqual(expected.line_period(course, ISSUED)["start"], "2028-02-27")

    def test_a_line_end_before_the_instruction_start_cannot_feed_remaining_supply(self):
        course = _course(_schedule("first_dose", starts_on="2028-03-05"), ended_on="2028-03-02")
        self.assertIsNone(expected.expected_after([course], ISSUED))
        self.assertEqual(observations._countable([course], ISSUED), ([], {"schedule_uncertain": 1}, []))

    def test_exclusions_count_each_unknown_line_once_across_the_issue_day(self):
        dates = _schedule(None, pattern="specific_dates")
        dates["value"]["dates"] = ["2028-02-29", "2028-03-04"]
        first = [_course(dates, days=None), _course(days=None), _course(interval_days=2),
                 _course({"status": "unknown"}, ended_on="2028-04-02"), _course(line_kind="prn", days=None)]
        second = [_course(_schedule("first_dose"), interval_days=2), _course(_schedule("after_current_finish")),
                  _course(_schedule("first_dose", ends_on="2028-03-08"), days=None, interval_days=2)]
        rows = [{"issued_on": ISSUED, "prescription_id": n, "lines": lines}
                for n, lines in enumerate((first, second), 1)]
        with patch.object(expected, "line_period", wraps=expected.line_period) as decide:
            day, basis = expected._next_detail(rows)
        self.assertEqual(decide.call_count, len(first) + len(second))
        self.assertEqual((day, basis["prescription_id"], basis["derivation"]), ("2028-03-09", 2, "schedule_end"))
        self.assertEqual((basis["first_runout"]["date"], basis["first_runout"]["derivation"]),
                         ("2028-03-05", "schedule_specific_dates"))
        self.assertEqual((basis["counted_without_days"], basis["interval_without_end"],
                          basis["schedule_unconfirmed"], basis["schedule_uncertain"]), (1, 1, 1, 2))
        for invalid in (_course(unreadable_direction=True), _course(ended_on="9999-12-31")):
            with self.subTest(invalid=invalid):
                self.assertEqual(expected._next_detail([*rows, {"issued_on": ISSUED, "lines": [invalid]}]),
                                 (None, None))

    def test_an_earlier_recorded_end_cannot_replace_a_later_calculation(self):
        morning = _schedule("specified_date", starts_on="2028-02-29", timings=["morning"])
        morning["value"]["calendar_days"] = 7
        evening = _schedule("first_dose", ends_on="2028-03-05", timings=["evening"])
        for order in ((morning, evening), (evening, morning)):
            course = _course(*order)
            self.assertEqual(expected.line_period(course, ISSUED), {"mark": "unknown", "reason": "schedule_uncertain"})
            forecast = expected.line_period(course, ISSUED, for_forecast=True)
            self.assertEqual((forecast["start"], forecast["end"].isoformat(), forecast["derivation"]),
                             (None, "2028-03-06", "schedule_calendar_days"))


class StoredSchedulePeriod(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.pid = staff_and_patient(self.db)
        self.enterContext(patch.object(pharmacy_rx_products, "_lookup", return_value={}))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", return_value=None))
        self.enterContext(patch.object(matching.homecare_visits, "site_today", return_value="2028-03-01"))

    def save(self, instructions, *lines, issued=ISSUED, institution="合成医院"):
        values = {"patient_id": self.pid, "issued_on": issued, "institution": institution,
                  "lines": list(lines), "instructions": instructions}
        shown = pharmacy_api.write(self.db, "prescription.preview", {"values": values}, actor=self.actor, registry=REGISTRY)
        self.assertTrue(all("schedule_instructions" not in row for row in shown["lines"]))
        saved = prescriptions.create(self.db, values, actor=self.actor, expected_digest=shown["digest"])
        return saved, shown["expected_next"]

    def item(self, position=1):
        result = timeline.timeline(self.db, self.pid, start="2028-02-01", end="2028-03-31", today="2028-03-01")
        return next(item for row in result["rows"] for item in row["items"] if item["position"] == position)

    def test_relative_start_allows_no_estimate_confirmation_or_adjustment(self):
        rx, preview = self.save([_schedule("after_current_finish", target={"scope": "rp", "number": 1})], line(days=7))
        self.assertIsNone(preview)
        with self.assertRaises(InvalidFields) as missing:
            prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=rx["version"],
                                          actor=self.actor, registry=REGISTRY)
        self.assertEqual(missing.exception.fields, ["lines.1.started_on"])
        self.assertIsNone(expected.expected_next(self.db, self.pid))
        self.assertIsNone(expected.expected_with_width(self.db, self.pid))
        self.assertEqual(expected.correctable(self.db, self.pid), [])
        item = self.item()
        self.assertEqual((item["mark"], item["reason"], item["start_unknown"], item["end"]),
                         ("unknown", "schedule_uncertain", True, None))
        self.assertNotIn("recorded_end", item)
        headers, (match,) = matching._course(self.db, self.pid)
        self.assertEqual((match["mark"], match["start"], match["end"]), ("unknown", None, None))
        self.assertNotIn("instructions", headers[0])
        self.assertNotIn("schedule_instructions", match)
        with self.assertRaises(InvalidFields) as caught:
            pharmacy_supply.adjust(self.db, {"patient_id": self.pid, "kind": "next", "adjusted_on": "2028-03-15",
                                            "reason": "合成補正", "basis_prescription_id": rx["prescription_id"]},
                                   actor=self.actor, registry=REGISTRY, expected_basis_version=headers[0]["version"])
        self.assertEqual(caught.exception.fields, ["basis_prescription_id"])

    def test_correction_with_a_recorded_start_is_unchanged_by_period_confirmation(self):
        instructions = [_schedule("after_current_finish")]
        rx, preview = self.save(instructions, line(days=7))
        self.assertIsNone(preview)
        rid = rx["prescription_id"]
        changes = {"lines": [line(days=7, started_on="2028-02-29")], "instructions": instructions,
                   "prep_groups": [], "mixes": []}
        shown = pharmacy_api.write(self.db, "prescription.preview",
                                   {"id": rid, "expected_version": rx["version"], "values": changes},
                                   actor=self.actor, registry=REGISTRY)
        self.assertEqual(shown["expected_next"], "2028-03-07")
        corrected = prescriptions.update(self.db, rid, changes, actor=self.actor, expected_version=rx["version"],
                                         expected_digest=shown["digest"])
        self.assertEqual(expected.expected_next(self.db, self.pid), shown["expected_next"])
        prescriptions.confirm_periods(self.db, rid, expected_version=corrected["version"],
                                      actor=self.actor, registry=REGISTRY)
        self.assertEqual(expected.expected_next(self.db, self.pid), shown["expected_next"])
        self.assertEqual(self.item()["start"], "2028-02-29")

    def test_an_end_alone_supports_a_forecast_but_never_a_course(self):
        _, preview = self.save([_schedule("first_dose", ends_on="2028-03-10")], line(days=7))
        self.assertEqual(preview, "2028-03-11")
        width = expected.expected_with_width(self.db, self.pid)
        self.assertEqual((width["expected"], width["basis"]["derivation"]), (preview, "schedule_end"))
        item = self.item()
        self.assertEqual((item["mark"], item["start_unknown"], item["recorded_end"], item["end"]),
                         ("unknown", True, "2028-03-10", None))
        _, (match,) = matching._course(self.db, self.pid)
        self.assertEqual((match["mark"], match["start"], match["end"]), ("unknown", None, "2028-03-10"))
        expired = timeline.timeline(self.db, self.pid, start="2028-03-11", end="2028-03-31", today="2028-03-12")
        self.assertEqual(expired["rows"], [])

    def test_an_earlier_prescribers_recorded_end_stays_in_view_independently(self):
        def prescribe(issued, end, source):
            rx, _ = self.save([_schedule("first_dose", ends_on=end)], line(days=7), issued=issued, institution=source)
            return rx["prescription_id"]

        first = prescribe("2028-02-15", "2028-03-22", "合成第一医院")
        prescribe("2028-02-25", "2028-02-28", "合成第二医院")
        for start in ("2028-03-01", "2028-03-22", "2028-03-23"):
            with self.subTest(start=start):
                result = timeline.timeline(self.db, self.pid, start=start, end="2028-03-31", today="2028-03-29")
                items = [i for row in result["rows"] for i in row["items"]]
                expected_rows = [] if start > "2028-03-22" else [(first, "2028-03-22", True, None)]
                self.assertEqual([(i["prescription_id"], i["recorded_end"], i["start_unknown"], i["end"])
                                  for i in items], expected_rows)

    def test_a_shorter_course_cannot_reopen_a_gap_across_an_uncertain_period(self):
        self.save([_schedule("first_dose", ends_on="2028-03-05")], line(days=7),
                  issued="2028-02-15", institution="合成第一医院")
        for i, start in enumerate(("2028-02-25", "2028-03-10", "2028-03-20"), 2):
            self.save([], line(days=4, started_on=start), issued=start, institution=f"合成医院{i}")
        result = timeline.timeline(self.db, self.pid, start="2028-02-01", end="2028-03-31", today="2028-03-21")
        row, = result["rows"]
        self.assertEqual([i["recorded_end"] for i in row["items"] if i.get("start_unknown")], ["2028-03-05"])
        self.assertEqual([(gap["from"], gap["to"]) for gap in row["gaps"]], [("2028-03-14", "2028-03-19")])
        # A viewport containing only the uncertain portion must not create a gap-only row.
        clipped = timeline.timeline(self.db, self.pid, start="2028-03-01", end="2028-03-04", today="2028-03-21")
        self.assertEqual(clipped["rows"][0]["gaps"], [])

    def test_a_calculated_evening_end_guards_gaps_but_is_not_an_entered_end(self):
        early = _schedule("unknown", timings=["morning"], ends_on="2028-03-02")
        late = _schedule("specified_date", timings=["evening"], starts_on="2028-03-01")
        rx, forecast = self.save([early, late], line(days=7, started_on="2028-03-01",
                                                    timings=["morning", "evening"], per_day=2, amount="2"),
                                 issued="2028-03-01")
        self.assertEqual(forecast, "2028-03-08")
        for start in ("2028-03-02", "2028-03-08", "2028-03-14"):
            self.save([], line(days=2, started_on=start), issued=start, institution="合成別医院" + start)
        key = rx["prescription_id"]
        result = timeline.timeline(self.db, self.pid, start="2028-03-01", end="2028-03-22", today="2028-03-22")
        row, = result["rows"]
        item = next(i for i in row["items"] if i["prescription_id"] == key)
        self.assertEqual((item["mark"], item["start_unknown"], item["end"]), ("unknown", True, None))
        self.assertNotIn("recorded_end", item)
        self.assertNotIn("_calculated_end", item)
        self.assertEqual([(gap["from"], gap["to"]) for gap in row["gaps"]], [("2028-03-10", "2028-03-13")])
        for day, present in (("2028-03-06", True), ("2028-03-07", True), ("2028-03-08", False)):
            with self.subTest(day=day), patch.object(matching.homecare_visits, "site_today", return_value=day):
                _, matches = matching._course(self.db, self.pid)
                self.assertEqual(any(line["prescription_id"] == key for line in matches), present)
                window = timeline.timeline(self.db, self.pid, start=day, end=day, today=day)
                self.assertEqual(any(i["prescription_id"] == key for r in window["rows"] for i in r["items"]), present)

    def test_explicitly_unknown_start_never_uses_the_line_start_for_a_timeline_mark(self):
        self.save([_schedule("unknown", ends_on="2028-03-10")], line(days=7, started_on="2028-02-29"))
        item = self.item()
        self.assertEqual((item["mark"], item.get("start_unknown"), item["start"], item.get("recorded_end")),
                         ("unknown", True, ISSUED, "2028-03-10"))

    def test_equal_ends_keep_the_recorded_boundary_in_either_instruction_order(self):
        morning = _schedule("specified_date", starts_on="2028-02-29", timings=["morning"])
        evening = _schedule("first_dose", ends_on="2028-03-06", timings=["evening"])
        for order in ([morning, evening], [evening, morning]):
            with self.subTest(first=order[0]["timings"]):
                self.pid = patient(self.db, self.actor)["patient_id"]
                _, preview = self.save(order, line(days=7))
                width = expected.expected_with_width(self.db, self.pid)
                self.assertEqual((preview, width["expected"], width["basis"]["derivation"],
                                  width["first_runout"]["derivation"]),
                                 ("2028-03-07", "2028-03-07", "schedule_end", "schedule_end"))
                item = self.item()
                self.assertEqual((item["mark"], item["start_unknown"], item["recorded_end"], item["end"]),
                                 ("unknown", True, "2028-03-06", None))
                expired = timeline.timeline(self.db, self.pid, start="2028-03-07", end="2028-03-31", today="2028-03-07")
                self.assertEqual(expired["rows"], [])
                _, (match,) = matching._course(self.db, self.pid)
                self.assertEqual((match["mark"], match["start"], match["end"]), ("unknown", None, "2028-03-06"))
                series, = expected.series_many(self.db, [self.pid])[self.pid].values()
                later = _course(started_on="2028-02-29", days=10)
                counted, skipped, (bound,) = observations._countable([*series[0]["lines"], later], ISSUED)
                self.assertEqual((len(counted), skipped), (1, {"schedule_uncertain": 1}))
                self.assertEqual([day.isoformat() for day in bound], ["2028-03-06", "2028-03-06"])
                remaining = observations._dates({"visit_date": ISSUED, "remaining_days": 1, "includes_visit_day": True,
                                                 "covers": "previous"}, counted, [bound])
                self.assertEqual(remaining, {"next": "2028-03-10", "runout": None})

    def test_an_interval_with_a_schedule_end_is_a_complete_route_forecast(self):
        schedule = _schedule("first_dose", pattern="every_other_day", ends_on="2028-03-06")
        rx, preview = self.save([schedule], line(days=4, interval_days=2, supplements=[{"kind": "3", "text": "隔日"}]))
        width = expected.expected_with_width(self.db, self.pid)
        self.assertEqual(preview, "2028-03-07")
        self.assertEqual(width["basis"]["counted_without_days"], 0)
        self.assertNotIn("interval_without_end", width["basis"])
        self.assertEqual(candidates.route_needs(self.db, [self.pid])[self.pid],
                         {"runout": preview, "source": "schedule_end", "basis": rx["prescription_id"], "partial": False})

    def test_an_unconfirmed_schedule_with_a_line_end_makes_the_route_partial(self):
        pending = _schedule(None, target={"scope": "line", "number": 2}, status="unknown")
        del pending["value"]
        dates = _schedule(None, target={"scope": "line", "number": 1}, pattern="specific_dates")
        dates["value"]["dates"] = ["2028-02-29", "2028-03-04"]
        _, preview = self.save([dates, pending], line(days=2), line("合成薬B", 2, days=5, ended_on="2028-03-02"))
        width = expected.expected_with_width(self.db, self.pid)
        self.assertEqual((preview, width["basis"]["schedule_unconfirmed"]), ("2028-03-05", 1))
        self.assertEqual(width["by_source"][0]["basis"], width["basis"])
        need = candidates.route_needs(self.db, [self.pid])[self.pid]
        self.assertEqual((need["runout"], need["source"], need["partial"]), (preview, "schedule_specific_dates", True))

    def test_only_the_target_line_is_skipped_and_an_entered_end_bounds_remaining_supply(self):
        instructions = [_schedule("first_dose", target={"scope": "line", "number": n}) for n in (1, 3)]
        _, preview = self.save(instructions, line(days=28), line("合成薬B", 2, days=10, started_on="2028-02-29"),
                               line("合成薬C", 3, days=3, ended_on="2028-03-02"))
        width = expected.expected_with_width(self.db, self.pid)
        self.assertEqual((preview, width["expected"], width["first_runout"]["date"]),
                         ("2028-03-10", "2028-03-10", "2028-03-03"))
        self.assertEqual(width["basis"]["schedule_uncertain"], 1)
        self.assertTrue(candidates.route_needs(self.db, [self.pid])[self.pid]["partial"])
        self.assertEqual(self.item(3)["recorded_end"], "2028-03-02")
        series, = expected.series_many(self.db, [self.pid])[self.pid].values()
        counted, skipped, uncertain = observations._countable(series[0]["lines"], ISSUED)
        self.assertEqual((len(counted), skipped), (1, {"schedule_uncertain": 2}))
        remaining = observations._dates({"visit_date": ISSUED, "remaining_days": 1, "includes_visit_day": True,
                                         "covers": "previous"}, counted, uncertain)
        self.assertEqual(remaining, {"next": "2028-03-10", "runout": None})

    def test_an_actual_instruction_start_drives_the_line_days_across_leap_day(self):
        _, preview = self.save([_schedule("first_dose", starts_on="2028-02-29")], line(days=7))
        self.assertEqual(preview, "2028-03-07")
        self.assertEqual(expected.expected_next(self.db, self.pid), preview)
        item = self.item()
        self.assertEqual((item["start"], item["end"], item["start_substituted"]), ("2028-02-29", "2028-03-06", False))
        _, (match,) = matching._course(self.db, self.pid)
        self.assertEqual((match["start"], match["end"]), (item["start"], item["end"]))
        series, = expected.series_many(self.db, [self.pid])[self.pid].values()
        (period,), skipped, uncertain = observations._countable(series[0]["lines"], ISSUED)
        self.assertEqual([day.isoformat() for day in period], [item["start"], item["end"]])
        self.assertFalse(skipped or uncertain)
