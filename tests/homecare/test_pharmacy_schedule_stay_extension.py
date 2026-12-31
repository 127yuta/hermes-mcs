"""#1782 延長で増える服用日が入院と重なる試算の保留と、前回確定末日との暦日差。入力は全て合成。"""
from unittest import TestCase

import homecare_absences
import test_pharmacy_schedule_proposal as proposal

# 延長で重なりが新たに生じる場合の、既存の保留理由。
OVERLAP = "schedule_intersection_new"


class ScheduleStayExtension(TestCase):
    # 親クラスを継承すると既存の試験まで重複して集めるため、補助だけを借りる。
    setUp = proposal.ScheduleProposal.setUp
    lookup = proposal.ScheduleProposal.lookup
    previous = proposal.ScheduleProposal.previous

    def patient(self):
        self.w.pid = proposal.kit.patient(self.db, self.w.actor)["patient_id"]

    def course(self, days=14, start="2027-01-01", drugs=None, issued="2027-01-01"):
        self.values = self.w.values(issued, drugs or [proposal._bid(days=days, start=start)])

    def stay(self, start, end=None, kind="hospital"):
        homecare_absences.create(self.db, {"patient_id": self.w.pid, "kind": kind, "started_on": start,
                                           "ended_on": end}, actor=self.w.actor)

    def request(self, days, position=1):
        return proposal._request(dict(position=position, days=days))

    def assert_held(self, result, position=1):
        row = result["lines"][position - 1]
        self.assertIn(OVERLAP, row["reasons"])
        self.assertEqual(row["decision"], "hold")
        self.assertFalse(result["auto_applicable"])
        self.assertFalse(result["validation"]["applicable"])

    def assert_applicable(self, result, position=1):
        row = result["lines"][position - 1]
        self.assertEqual((row["reasons"], row["decision"]), ([], "eligible"))
        self.assertTrue(result["validation"]["applicable"])

    def test_extension_into_a_stay_that_already_overlaps_the_course_is_held(self):
        self.previous()
        self.course()
        self.stay("2027-01-10")
        result = self.lookup(self.request(28))
        row, = result["lines"]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (28, 56))
        self.assertEqual(row["diff"]["added_doses"][0], {"date": "2027-01-15", "timing": "morning"})
        self.assert_held(result)

    def test_shortening_during_a_stay_is_not_held_for_the_overlap(self):
        self.previous()
        self.course(days=28)
        self.stay("2027-01-10")
        result = self.lookup(self.request(14))
        self.assertEqual(result["lines"][0]["diff"]["added_doses"], [])
        self.assert_applicable(result)

    def test_extension_outside_the_stay_is_not_held_for_the_overlap(self):
        for start, end in (("2027-01-10", "2027-01-14"), ("2027-01-29", None)):
            with self.subTest(start=start, end=end):
                self.patient()
                self.previous()
                self.course()
                self.stay(start, end)
                result = self.lookup(self.request(28))
                self.assertEqual(len(result["lines"][0]["diff"]["added_doses"]), 28)
                self.assert_applicable(result)

    def test_overnight_leave_and_visit_pause_are_not_treated_as_admission(self):
        for kind in ("overnight", "pause"):
            with self.subTest(kind=kind):
                self.patient()
                self.previous()
                self.course()
                self.stay("2027-01-20", "2027-01-21", kind)
                self.assert_applicable(self.lookup(self.request(28)))

    def test_first_prescription_is_held_and_a_later_admission_makes_the_preview_stale(self):
        self.course(days=28)
        request = self.request(35)
        checked = self.lookup(request)
        self.assert_applicable(checked)
        self.stay("2027-02-01")
        again = self.lookup(dict(request, expected_revision=checked["revision"], expected_recheck=checked["recheck"]))
        with self.subTest("recheck"):
            self.assertTrue(again["validation"]["stale"])
            self.assertFalse(again["validation"]["applicable"])
        with self.subTest("new preview"):
            self.assert_held(self.lookup(request))

    def test_new_drug_beside_a_continuing_drug_checks_the_same_admission(self):
        self.previous()
        self.course(drugs=[proposal._bid(), proposal._bid("B", 2)])
        request = self.request(35, position=2)
        checked = self.lookup(request)
        self.assert_applicable(checked, 2)
        self.stay("2027-02-01")
        again = self.lookup(dict(request, expected_revision=checked["revision"], expected_recheck=checked["recheck"]))
        with self.subTest("recheck"):
            self.assertTrue(again["validation"]["stale"])
            self.assertFalse(again["validation"]["applicable"])
        with self.subTest("new preview"):
            self.assert_held(self.lookup(request), 2)

    def test_previous_end_difference_counts_calendar_days_from_the_confirmed_end(self):
        self.previous()
        for start, days in (("2027-01-03", 3), ("2027-01-01", 1), ("2026-12-31", 0), ("2026-12-29", -2)):
            with self.subTest(start=start):
                # 開始日より後の処方日による食い違いを混ぜず、末日との差だけを確かめる。
                self.course(start=start, issued="2026-12-29")
                row, = self.lookup(self.request(28))["lines"]
                self.assertEqual(row["diff"]["previous_end_diff_days"], days)

    def test_previous_end_difference_is_unknown_without_a_confirmed_period(self):
        for previous in (False, True):
            with self.subTest(unconfirmed_previous=previous):
                self.patient()
                if previous:
                    self.w.create("2026-12-18", [proposal._bid(days=14, start="2026-12-18", ended_on="2026-12-31")])
                self.course(start="2027-01-03")
                row, = self.lookup(self.request(28))["lines"]
                self.assertIsNone(row["diff"]["previous_end_diff_days"])
