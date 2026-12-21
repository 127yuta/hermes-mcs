"""担当・服薬期間・希望・時間指定を守る訪問提案。一時台帳と完全合成の道路・処方を使う。"""
from datetime import datetime
from unittest.mock import patch

import homecare_absences as absences
import homecare_local_route
import homecare_preferences as preferences
import homecare_records as records
import homecare_schedule as schedule
import homecare_store as store
import homecare_team as team
import homecare_visit_batches as batches
import homecare_visits as visits
import pharmacy_prescriptions as prescriptions
import pharmacy_supply as supply
from rx_testkit import line
from test_homecare_visit_map import DAY, EAST, NORTH, VisitMapCase


class SuggestionTest(VisitMapCase):
    def setUp(self):
        super().setUp()
        self.now = datetime.fromisoformat(DAY + "T07:30:00+09:00")
        clock = patch.object(visits, "site_now", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def assign(self, pid):
        return team.assign(self.db, self.registry, pid, self.actor, "pharmacy.primary_pharmacist",
                           expected_assignments=[], actor=self.actor)

    def rx(self, pid, days=4, **extra):
        return prescriptions.create(self.db, {"patient_id": pid, "issued_on": DAY,
                                              "lines": [line(days=days, started_on=DAY)], **extra}, actor=self.actor)

    def prefer(self, pid, start="", end="", days="", version=0):
        with store.transaction(self.db):
            preferences.set_tx(self.db, pid, {"preferred_start": start, "preferred_end": end,
                                              "preferred_weekdays": days}, expected_version=version, actor=self.actor)

    def request(self, op="route.candidates", **params):
        return self.call(op, **{"staff": self.actor, "module": "pharmacy", **params})

    def preview(self, **params):
        return self.request("route.suggest", **params)

    def apply(self, result, **params):
        return self.request("route.apply", review=result["review"], confirmed=True, **params)

    def test_substitute_is_a_separate_option_after_all_primary_days_fail(self):
        self.assign(self.a)
        self.rx(self.a)
        self.prefer(self.a, "10:00", "11:00", "0,1")
        replacement = records.create(self.db, "staff", {"name": "合成 代行", "qualifications": ["pharmacy.pharmacist"]},
                                     actor=self.actor, registry=self.registry)["staff_id"]
        for day in (DAY, "2026-12-22"):
            schedule.create(self.db, self.registry, {"event_date": day, "kind": "core.leave", "staff_id": self.actor,
                                                      "all_day": True, "title": "合成"}, actor=self.actor)
            item = self.request()["items"][0]
            if day == DAY:
                self.assertNotIn("alternative", item)
                self.assertEqual(item["day"], "2026-12-22")
        self.assertIsNone(item["day"])
        self.assertEqual(item["alternative"], {"staff_id": replacement, "day": "2026-12-22"})
        self.save(self.a, NORTH)
        args = {"staff": replacement, "date": "2026-12-22", "patient_ids": [self.a], "substitute_for": self.actor}
        result = self.preview(**args)
        self.assertEqual(result["stops"][0]["arrival"], "10:00")
        self.apply(result, **args)
        self.assertEqual(team.current(self.db, self.a)[0]["staff_id"], self.actor)
        self.assertEqual(visits.for_day(self.db, args["date"])[0]["staff_id"], replacement)

    def test_confirmed_slot_wait_walk_reserve_and_one_atomic_reversible_batch(self):
        self.assign(self.b)
        self.rx(self.b, days=2)
        self.prefer(self.b, "09:20", "09:50")
        vid = self.visit(self.a, "10:30", minutes=30)
        visits.update(self.db, self.registry, vid, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        self.save(self.a, EAST, purpose="parking", walk=3)
        self.save(self.b, NORTH, purpose="parking", walk=2)
        args = {"patient_ids": [self.b], "minutes": 30, "flexible": True}
        result = self.preview(**args)
        self.assertTrue(result["can_apply"])
        self.assertEqual([s["arrival"] for s in result["stops"]], ["09:20", "10:30"])
        self.assertEqual(result["totals"]["buffer_seconds"], 600)
        self.assertEqual(result["totals"]["walk_seconds"], 600)
        self.assertEqual(result["totals"]["wait_seconds"], 21 * 60)
        self.assertEqual(len(visits.for_day(self.db, DAY)), 1)
        answer = self.apply(result, **args)
        self.assertEqual(answer["count"], 1)
        self.assertEqual(self.request()["history"][0]["batch_id"], answer["batch_id"])
        self.assertFalse(self.request(allowed={11})["history"])
        self.assertEqual(visits.visit(self.db, vid)["version"], 2)
        self.assertEqual(len(visits.for_day(self.db, DAY)), 2)
        with self.assertRaises(store.Conflict):
            self.apply(result, **args)
        plan = batches.revert_plan(self.db, self.registry, answer["batch_id"])
        batches.revert(self.db, self.registry, answer["batch_id"], actor=self.actor, expected_digest=plan["digest"])
        self.assertEqual(visits.for_patient(self.db, self.b)[0]["status"], "cancelled")
        self.assertEqual(self.request()["history"][0]["status"], "reverted")

    def test_emergency_refits_future_only_and_can_depart_from_last_completed_visit(self):
        old = self.visit(self.a, "08:00", minutes=20)
        visits.update(self.db, self.registry, old, {"status": "done", "actual_start_time": "08:05",
                                                   "actual_end_time": "08:25"}, actor=self.actor, expected_version=1)
        before = self.visit(self.a, "09:00", minutes=10)
        later = self.visit(self.a, "10:50", minutes=20)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        self.now = datetime.fromisoformat(DAY + "T10:01:20+09:00")
        self.assertEqual(self.request()["previous"]["visit_id"], old)
        args = {"urgent_patient_id": self.b, "urgent_minutes": 10, "from_visit": old}
        result = self.preview(**args)
        self.assertEqual(result["departure"], "10:05")
        self.assertEqual(result["stops"][0]["arrival"], "10:12")
        self.assertEqual(result["stops"][0]["travel_seconds"], 420)
        self.assertEqual(result["excluded"][0]["reason"], "started")
        self.assertTrue(result["stops"][0]["urgent"])
        self.assertEqual(result["changes"][1]["before"], "10:50")
        self.assertTrue(result["can_apply"])
        applied = self.apply(result, **args)
        self.assertEqual(applied["count"], 2)
        self.assertEqual(visits.visit(self.db, before)["version"], 1)
        self.assertEqual(visits.visit(self.db, old)["status"], "done")
        self.assertEqual(visits.visit(self.db, later)["start_time"], result["changes"][1]["after"])
        self.assertEqual(visits.for_patient(self.db, self.b)[0]["kind"], "pharmacy.emergency_visit")

    def test_unassigned_requires_current_team_and_does_not_move_confirmed_time(self):
        assignment = self.assign(self.a)
        vid = self.visit(self.a, "10:00", staff=False, minutes=30)
        self.save(self.a, EAST)
        visits.update(self.db, self.registry, vid, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        args = {"unassigned_ids": [vid], "flexible": True}
        result = self.preview(**args)
        self.assertEqual(result["changes"][0]["after"], "10:00")
        team.end(self.db, self.registry, assignment, actor=self.actor)
        with self.assertRaises(store.Conflict):
            self.apply(result, **args)
        self.assertIsNone(visits.visit(self.db, vid)["staff_id"])

    def test_unauthorized_or_changed_patient_cannot_be_scheduled_even_on_confirmation(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        self.visit(self.a)
        result = self.preview()
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.preview(urgent_patient_id=self.b, allowed={11})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.preview(urgent_patient_id=self.b, patient_scope="person:1")
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.apply(result, changes=[])
        with self.assertRaises(store.Conflict):
            self.apply(result, buffer=6)
        self.prefer(self.a, "11:00")
        with self.assertRaises(store.Conflict):
            self.apply(result)
        real = homecare_local_route._calculate

        def change(*args):
            self.assertFalse(self.db.in_transaction)
            answer = real(*args)
            self.prefer(self.a, "14:00", version=1)
            return answer

        with patch.object(homecare_local_route, "_calculate", change), self.assertRaises(store.Conflict):
            self.preview()
        self.assertFalse(self.db.execute("SELECT 1 FROM visit_batches").fetchone())
        self.assertIsNone(visits.for_patient(self.db, self.a)[0]["start_time"])

    def test_no_double_book_on_forced_order_or_impossible_emergency(self):
        first = self.visit(self.a, "09:15", minutes=20)
        visits.update(self.db, self.registry, first, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        args = {"urgent_patient_id": self.b, "urgent_minutes": 45}
        result = self.preview(**args)
        self.assertEqual([s["id"] for s in result["stops"]], [first, -self.b])
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.preview(**args, options={"version": result["version"], "hold": [first]})
        bad = self.preview(**args, options={"version": result["version"], "order": [-self.b, first]})
        self.assertFalse(bad["can_apply"])
        short = self.preview(**args, options={"return_by": "09:58"})
        self.assertFalse(short["can_apply"])
        self.assertIn(-self.b, short["unscheduled"])
        with self.assertRaises(store.Conflict):
            self.apply(short, **args, options={"return_by": "09:58"})

    def test_primary_assignment_first_supply_gap_and_correction_without_private_detail(self):
        self.assign(self.a)
        self.assign(self.b)
        rx = self.rx(self.a, lines=[line("合成長期", days=14, started_on=DAY),
                                    line("合成短期", rp_no=2, days=4, started_on=DAY)])
        self.rx(self.b)
        result = self.request(allowed={11})
        self.assertEqual(len(result["items"]), 1)
        item = result["items"][0]
        self.assertEqual((item["day"], item["runout"]), ("2026-12-23", "2026-12-25"))
        self.assertNotIn("合成短期", str(result))
        self.assertNotIn("合成 <患者> 2", str(result))
        supply.adjust(self.db, {"patient_id": self.a, "kind": "runout", "adjusted_on": "2026-12-24",
                                "reason": "合成補正", "basis_prescription_id": rx["prescription_id"]},
                      actor=self.actor, registry=self.registry)
        result = self.request(patient_scope=f"person:{self.a}")
        self.assertNotIn("合成補正", str(result))
        self.assertEqual(result["items"][0]["day"], "2026-12-22")
        self.assertEqual(result["items"][0]["source"], "adjusted")
        self.assertEqual(self.request(allowed=set())["items"], [])

    def test_preferred_window_absence_and_conflicting_reservation_do_not_double_book(self):
        for pid in (self.a, self.b):
            self.assign(pid)
            self.rx(pid)
            self.prefer(pid, "10:00", "11:00", "0,1,2")
        absences.create(self.db, {"kind": "hospital", "patient_id": self.a,
                                   "started_on": "2026-12-23", "ended_on": "2026-12-23"}, actor=self.actor)
        result = self.request()
        self.assertEqual([r["day"] for r in result["items"]], ["2026-12-22", "2026-12-23"])
        self.visit(self.b, staff=False)
        result = self.request()
        self.assertEqual(result["items"][1]["reason"], "scheduled")
        self.assertEqual([r["patient_id"] for r in result["unassigned"]], [self.b])

    def test_missing_temporary_cancelled_and_past_supply_never_create_any_visit(self):
        self.assertFalse(self.request()["items"])
        self.assign(self.a)
        self.assign(self.b)
        self.rx(self.a, prescription_kind="temporary")
        rx = self.rx(self.b)
        self.assertEqual(self.request()["unknown"], 1)
        self.assertEqual(self.request(date="2026-12-26")["items"][0]["reason"], "due")
        prescriptions.void(self.db, rx["prescription_id"], "entry_error", "", expected_version=rx["version"], actor=self.actor)
        self.assertEqual(self.request()["unknown"], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM visits").fetchone()[0], 0)
        with self.assertRaisesRegex(ValueError, "not_qualified"):
            self.request(staff=self.clerk)
        with self.assertRaisesRegex(ValueError, "not_qualified"):
            self.request(actor=self.clerk)
        for params in ({"minutes": False}, {"buffer": -1}, {"date": "2026-12-20"}, {"lead_days": 0}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.request(**params)
