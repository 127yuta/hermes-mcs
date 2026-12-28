"""同じ処方行の朝夕の服用期間を、見込み・年表・薬の照合・残薬で取り違えない。"""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_testkit import REGISTRY, connect, first_staff, patient
import homecare_visits
import pharmacy_api
import pharmacy_copy
import pharmacy_drug_timeline as timeline
import pharmacy_expected as expected
import pharmacy_matching as matching
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products
import pharmacy_supply_observations as observations
from rx_testkit import line
from test_pharmacy_schedule_period import ISSUED, _course, _schedule


def _daily(timing, start, end):
    return _schedule("specified_date", starts_on=start, ends_on=end, timings=[timing])


class StoredScheduleSpans(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        self.enterContext(patch.object(pharmacy_rx_products, "_lookup", return_value={}))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", return_value=None))
        self.enterContext(patch.object(matching.homecare_visits, "site_today", return_value="2028-03-02"))

    def save_without_countable_supply(self, instructions, **fields):
        self.pid = patient(self.db, self.actor)["patient_id"]
        values = {"patient_id": self.pid, "issued_on": ISSUED, "institution": "合成医院",
                  "lines": [line(days=7, **fields)], "instructions": instructions}
        shown = pharmacy_api.write(self.db, "prescription.preview", {"values": values},
                                   actor=self.actor, registry=REGISTRY)
        prescriptions.create(self.db, values, actor=self.actor, expected_digest=shown["digest"])
        self.assertEqual(expected.expected_next(self.db, self.pid), shown["expected_next"])
        visit = homecare_visits.create(self.db, REGISTRY, {"patient_id": self.pid, "staff_id": self.actor,
                                        "kind": "pharmacy.home_visit", "visit_date": "2028-03-02"}, actor=self.actor)
        source, = observations.of_visit(self.db, self.pid, visit["visit_id"])
        self.assertEqual((source["countable"], source["longest_days"], source["skipped"]),
                         (False, None, {"schedule_uncertain": 1}))
        return shown["expected_next"]

    def test_earlier_days_stay_visible_but_neither_span_is_a_single_daily_supply(self):
        morning = _daily("morning", "2028-03-01", "2028-03-07")
        evening = _daily("evening", "2028-03-04", "2028-03-07")
        for order in ([morning, evening], [evening, morning]):
            with self.subTest(first=order[0]["timings"]):
                self.assertEqual(self.save_without_countable_supply(order), "2028-03-08")
                # Only the morning instruction overlaps this window. Even the issue day is outside it.
                view = timeline.timeline(self.db, self.pid, start="2028-03-01", end="2028-03-03", today="2028-03-02")
                item = view["rows"][0]["items"][0]
                _, (match,) = matching._course(self.db, self.pid)
                for entry in (item, match):
                    self.assertEqual((entry["mark"], entry["start"], entry["end"]),
                                     ("period", "2028-03-01", "2028-03-07"))

    def test_calendar_days_never_turn_an_explicitly_unknown_start_into_the_line_start(self):
        morning = _schedule("specified_date", starts_on="2028-02-29", timings=["morning"])
        for duration in ({}, {"calendar_days": 7}):
            evening = _schedule("unknown", timings=["evening"])
            evening["value"].update(duration)
            for order in ([morning, evening], [evening, morning]):
                with self.subTest(duration=duration, first=order[0]["timings"]):
                    self.assertIsNone(self.save_without_countable_supply(order, started_on="2028-02-29"))
                    _, (match,) = matching._course(self.db, self.pid)
                    self.assertEqual((match["mark"], match["start"], match["end"]), ("unknown", None, None))


class ScheduleSpans(TestCase):
    def test_the_recorded_end_wins_without_moving_the_start_or_counting_identical_spans_twice(self):
        morning = _schedule("specified_date", starts_on="2028-03-01", timings=["morning"])
        morning["value"]["calendar_days"] = 7
        for start in ("2028-03-01", "2028-03-04"):
            evening = _daily("evening", start, "2028-03-07")
            for order in ((morning, evening), (evening, morning)):
                with self.subTest(start=start, first=order[0]["timings"]):
                    course = _course(*order)
                    found = expected.line_period(course, ISSUED)
                    self.assertEqual((found["start"], found["end"], found["derivation"]),
                                     ("2028-03-01", date(2028, 3, 7), "schedule_end"))
                    counted, _, _ = observations._countable([course], ISSUED)
                    self.assertEqual(counted, [(date(2028, 3, 1), date(2028, 3, 7))] if start == "2028-03-01" else [])

    def test_an_adjacent_span_follows_the_full_coverage_even_with_a_nested_shorter_course(self):
        morning = _daily("morning", "2028-03-01", "2028-03-05")
        noon = _daily("noon", "2028-03-02", "2028-03-03")
        evening = _daily("evening", "2028-03-06", "2028-03-07")
        course = _course(evening, noon, morning)
        found = expected.line_period(course, ISSUED)
        self.assertEqual((found["mark"], found["start"], found["end"]), ("period", "2028-03-01", date(2028, 3, 7)))
        self.assertEqual(observations._countable([course], ISSUED),
                         ([], {"schedule_uncertain": 1}, [(date(2028, 3, 3), date(2028, 3, 3))]))

    def test_disjoint_spans_keep_the_last_recorded_end_and_guard_the_first_possible_runout(self):
        morning = _daily("morning", "2028-03-01", "2028-03-02")
        evening = _daily("evening", "2028-03-04", "2028-03-07")
        other = _course(started_on="2028-03-01", days=5)
        for order in ((morning, evening), (evening, morning)):
            course = _course(*order)
            found = expected.line_period(course, ISSUED)
            self.assertEqual((found["mark"], found["reason"], found["recorded_end"]),
                             ("unknown", "schedule_uncertain", date(2028, 3, 7)))
            self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-08")
            counted, skipped, uncertain = observations._countable([course, other], ISSUED)
            self.assertEqual((len(counted), skipped), (1, {"schedule_uncertain": 1}))
            observation = {"visit_date": ISSUED, "remaining_days": 1, "includes_visit_day": True, "covers": "previous"}
            self.assertEqual(observations._dates(observation, counted, uncertain),
                             {"next": "2028-03-06", "runout": None})

    def test_a_calculated_end_beyond_a_gap_is_not_a_recorded_date(self):
        morning = _daily("morning", "2028-03-01", "2028-03-02")
        evening = _schedule("specified_date", starts_on="2028-03-04", timings=["evening"])
        evening["value"]["calendar_days"] = 4
        course = _course(morning, evening)
        found = expected.line_period(course, ISSUED)
        self.assertEqual(found["mark"], "unknown")
        self.assertNotIn("recorded_end", found)
        self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-08")

    def test_a_known_end_does_not_reinstate_the_line_start(self):
        for instruction, line_end in ((_schedule("unknown", ends_on="2028-03-07"), None),
                                      (_schedule("unknown"), "2028-03-07")):
            instruction["value"]["calendar_days"] = 7
            course = _course(instruction, started_on="2028-02-29", ended_on=line_end)
            self.assertEqual(expected.line_period(course, ISSUED),
                             {"mark": "unknown", "reason": "schedule_uncertain", "recorded_end": date(2028, 3, 7)})
            self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-08")
            self.assertEqual(observations._countable([course], ISSUED)[0], [])
