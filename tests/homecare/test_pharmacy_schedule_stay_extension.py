"""#1782 延長で増える服用日が入院と重なる試算の保留と、前回確定末日との暦日差。入力は全て合成。"""
from unittest import TestCase
from unittest.mock import patch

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
        return homecare_absences.create(self.db, {"patient_id": self.w.pid, "kind": kind, "started_on": start,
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

    def test_change_to_a_hospital_stay_invalidates_the_shown_plan(self):
        self.course()
        day = "2027-01-15"
        stay = self.stay(day, day, "overnight")
        request = self.request(15)
        shown = self.lookup(request)
        self.assert_applicable(shown)
        for change, hold in (({"kind": "hospital"}, True), ({"note": "合成の訂正"}, True),
                             ({"started_on": "2027-01-10", "ended_on": "2027-01-14"}, False)):
            with self.subTest(change=change):
                stay = homecare_absences.update(self.db, stay["absence_id"], change,
                                                expected_version=stay["version"], actor=self.w.actor)
                fresh = self.lookup(dict(request, expected_revision=shown["revision"],
                                         expected_recheck=shown["recheck"]))
                self.assertTrue(fresh["validation"]["stale"])
                self.assertFalse(fresh["validation"]["applicable"])
                shown = self.lookup(request)
                (self.assert_held if hold else self.assert_applicable)(shown)
                self.assertNotIn("合成の訂正", str(shown))
                self.assertNotIn("absence_id", str(shown))

    def prior_with_stay(self):
        previous = self.w.create("2026-12-18", [proposal._bid(key, pos, days=14, start="2026-12-18")
                                                for pos, key in enumerate(("A", "B"), 1)])
        prior = proposal.prescriptions.confirm_periods(self.db, previous["prescription_id"],
                                                      expected_version=previous["version"],
                                                      registry=proposal.kit.REGISTRY, actor=self.w.actor)
        self.stay("2027-01-10", "2027-01-15")
        return prior

    def discharged_with(self, prescription, position=1, day="2027-01-15"):
        def save(**values):
            return self.w.write("discharge.save", {"values": dict(values, patient_id=self.w.pid),
                                                    "expected_version": 0})["record"]

        event = save(hospital="合成病院", discharged_on=day)
        save(transition_id=event["root_id"], transition_version=event["version"], drug="合成薬",
             prescription_id=prescription["prescription_id"], prescription_version=prescription["version"],
             position=position,
             state="confirmed", instruction="変更なし", observed="合成現物", observed_source="職員",
             used="未使用", use_source="本人", evidence="合成の退院指示")

    def test_discharge_referencing_the_prescription_being_edited_is_not_unrelated(self):
        self.prior_with_stay()
        self.course(drugs=[proposal._bid(key, pos, days=14) for pos, key in enumerate(("A", "B"), 1)])
        saved = self.w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        edit = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        self.discharged_with(saved)
        # 今回だけを参照する明細は前回の行を特定できない。退院日も入院期間に含める。
        for pos in (1, 2):
            with self.subTest(position=pos):
                self.assert_held(self.lookup(self.request(15, pos), **edit), pos)

    def check_later_first_dose(self, before, after):
        self.previous()
        self.course(drugs=[proposal._bid(days=before, start="2027-01-10"),
                           proposal._bid("B", 2, days=7, start="2027-01-24")])
        saved = self.w.create("2027-01-01", self.values["lines"])
        current = proposal.prescriptions.confirm_periods(self.db, saved["prescription_id"],
                                                        expected_version=saved["version"],
                                                        registry=proposal.kit.REGISTRY, actor=self.w.actor)
        self.values.pop("patient_id")
        self.stay("2027-01-06", "2027-01-10")
        self.discharged_with(current, 2, "2027-01-10")
        result = self.lookup(self.request(after), id=current["prescription_id"], expected_version=current["version"])
        self.assert_applicable(result)
        self.assertEqual(len(result["lines"][0]["diff"]["added_doses"]), max(0, after - before) * 2)

    def test_shortening_past_another_drugs_first_dose_does_not_add_an_admission(self):
        self.check_later_first_dose(28, 14)

    def test_extending_past_another_drugs_first_dose_only_after_discharge(self):
        self.check_later_first_dose(14, 28)

    def test_only_the_medicine_linked_to_discharge_is_held_on_the_last_day(self):
        self.discharged_with(self.prior_with_stay())
        self.course(drugs=[proposal._bid(key, pos, days=14) for pos, key in enumerate(("A", "B", "C"), 1)])
        self.assert_held(self.lookup(self.request(15)))
        self.assert_applicable(self.lookup(self.request(15, 2)), 2)
        # 新しい薬Cは前回の行と照合できず、Bと同じ除外根拠はない。
        self.assert_held(self.lookup(self.request(15, 3)), 3)

    def test_readmission_alone_protects_new_medicine_until_its_own_stay_ends(self):
        self.course()
        request = self.request(28)
        before = self.lookup(request)
        self.assert_applicable(before)
        record = {"patient_id": self.w.pid, "hospital": "合成病院",
                  "discharged_on": "2026-12-28", "readmitted_on": "2027-01-12"}
        header = self.w.write("discharge.save", {"values": record, "expected_version": 0})["record"]
        current = self.lookup(dict(request, expected_revision=before["revision"], expected_recheck=before["recheck"]))
        self.assertTrue(current["validation"]["stale"])
        self.assert_held(self.lookup(request))
        # 開始日の違う入院の末日を、再入院の末日に使わない。
        stay = self.stay("2027-01-11", "2027-01-14")
        self.assert_held(self.lookup(request))
        homecare_absences.update(self.db, stay["absence_id"], {"started_on": "2027-01-12"},
                                 expected_version=stay["version"], actor=self.w.actor)
        self.assert_applicable(self.lookup(request))
        # 再入院日を訂正したときは旧版の終了日で除外しない。
        self.w.write("discharge.save", {"values": dict(record, readmitted_on="2027-01-16"),
                                       "expected_version": header["version"], "root": header["root_id"]})
        self.assert_held(self.lookup(request))

    def test_no_previous_line_does_not_turn_an_unreadable_history_into_no_stay(self):
        self.course()
        with patch.object(homecare_absences, "for_patient", side_effect=RuntimeError):
            result = self.lookup(self.request(28))
        self.assertIn("history_unchecked", result["lines"][0]["reasons"])
        self.assertFalse(result["validation"]["applicable"])

    def test_first_prescription_loads_stays_by_patient_not_by_medicine(self):
        lookups = []
        for n in (1, 12):
            self.course(drugs=[proposal._bid(chr(65 + pos), pos + 1, days=14) for pos in range(n)])
            with patch.object(homecare_absences, "for_patient", wraps=homecare_absences.for_patient) as read:
                self.assert_applicable(self.lookup(self.request(28)))
            self.assertGreater(read.call_count, 0)
            lookups.append(read.call_count)
        self.assertEqual(lookups[0], lookups[1])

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
