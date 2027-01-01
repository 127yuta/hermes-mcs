"""担当・服薬期間・希望・時間指定を守る訪問提案。一時台帳と完全合成の道路・処方を使う。"""
from datetime import datetime, timedelta
import sqlite3
from unittest.mock import patch

import homecare_absences as absences
import homecare_availability as availability
import homecare_links as links
import homecare_local_route
import homecare_meetings as meetings
import homecare_notices as notices
import homecare_preferences as preferences
import homecare_records as records
import homecare_roads as roads
import homecare_route_candidates as candidates
import homecare_schedule as schedule
import homecare_stats as stats
import homecare_store as store
import homecare_team as team
import homecare_visit_batches as batches
import homecare_visits as visits
import pharmacy_counting as counting
import pharmacy_episodes as episodes
import pharmacy_module
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as reports
import pharmacy_supply as supply
from rx_testkit import line
from test_homecare_visit_map import BRANCH, DAY, EAST, NORTH, VisitMapCase, synthetic_region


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
        return self.request("route.apply", **{"review": result["review"], "as_of": result["as_of"],
                                              "confirmed": True, **params})

    def lunch_policy(self, value, *, version=0, actor=None):
        return self.call("settings.update", actor=actor, changes=[{"key": "core.schedule.lunch_fallback",
                         "value": value, "expected_version": version}], reason="合成の昼休憩設定")

    def lunch_visits(self, morning="11:40", afternoon="14:00"):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        for person, start in ((self.a, morning), (self.b, afternoon)):
            vid = self.visit(person, start, minutes=15)
            visits.update(self.db, self.registry, vid, {"time_confirmed": True}, actor=self.actor, expected_version=1)

    def test_noon_return_wins_even_with_nearby_fallback(self):
        self.lunch_visits("11:20")
        self.lunch_policy("near_stop")
        for mode in ("roads", "estimate"):
            plan = self.preview(buffer=5, options={"mode": mode})
            self.assertEqual(plan["placed"], 2)
            self.assertEqual(plan["break_info"], {"start": "12:00", "end": "13:00", "after_stop": 1,
                                                   "location": "office", "automatic": True})
            self.assertEqual([leg["to"] for leg in plan["legs"]], [1, "lunch", 2, "office"])
            self.assertLessEqual(plan["legs"][1]["arrival"], "12:00")
            self.assertGreaterEqual(plan["legs"][2]["departure"], "13:00")
            self.assertEqual(plan["totals"]["break_seconds"], 3600)
            self.assertEqual(plan["totals"]["distance_m"], sum(leg["distance_m"] for leg in plan["legs"]))
            self.assertFalse(plan["changes"])

    def test_fallback_depends_on_office_not_on_the_request_or_other_offices(self):
        self.lunch_visits()
        self.assertEqual(self.request()["lunch_fallback"], "shift_return")
        shifted = self.preview(buffer=5)
        self.assertEqual(shifted["break_info"], {"start": "12:17", "end": "13:17", "after_stop": 1,
                                                  "location": "office", "automatic": True})
        self.assertEqual(shifted["legs"][1]["arrival"], "12:17")
        self.assertEqual(shifted["legs"][2]["departure"], "13:17")
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.preview(options={"lunch_fallback": "near_stop"})
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.lunch_policy("skip")
        with self.assertRaisesRegex(ValueError, "admin_required"):
            self.lunch_policy("near_stop", actor=self.clerk)
        self.lunch_policy("near_stop")
        self.assertEqual(self.request()["lunch_fallback"], "near_stop")
        self.assertEqual(self.call()["lunch_fallback"], "near_stop")
        nearby = self.preview(buffer=5)
        self.assertEqual(nearby["break_info"], {"start": "12:00", "end": "13:00", "after_stop": 1,
                                                 "location": "stop", "automatic": True})
        self.assertEqual([leg["to"] for leg in nearby["legs"]], [1, 2, "office"])
        self.assertLess(nearby["totals"]["distance_m"], shifted["totals"]["distance_m"])
        for plan in (shifted, nearby):
            self.assertEqual([s["arrival"] for s in plan["stops"]], ["11:40", "14:00"])
            self.assertEqual(plan["totals"]["break_seconds"], 3600)
            self.assertEqual(sum(v for k, v in plan["totals"].items() if k.endswith("_seconds") and k != "elapsed_seconds"),
                             plan["totals"]["elapsed_seconds"])
        self.assertNotEqual(nearby["version"], shifted["version"])
        with self.assertRaises(store.Conflict):
            self.preview(buffer=5, options={"version": shifted["version"], "order": [1, 2]})

    def test_explicit_break_and_no_morning_or_afternoon(self):
        self.save(self.a, EAST)
        self.visit(self.a, minutes=15)
        for options in ({}, {"return_by": "12:00"}, {"depart_time": "12:00"}, {"depart_time": "13:30"}):
            plan = self.preview(options=options)
            self.assertIsNone(plan["break_info"])
            self.assertEqual(plan["totals"]["break_seconds"], 0)
        plan = self.preview(options={"break_start": "09:00", "break_end": "09:20"})
        self.assertEqual(plan["break_info"], {"start": "09:00", "end": "09:20", "after_stop": 0,
                                               "location": "office", "automatic": False})
        self.assertEqual(plan["stops"][0]["arrival"], "09:25")

    def test_fallback_respects_late_visit_meeting_and_an_early_afternoon_promise(self):
        self.lunch_visits("11:00", "14:00")
        schedule.create(self.db, self.registry, {"kind": "core.meeting", "staff_id": self.actor,
                        "event_date": DAY, "start_time": "11:55", "end_time": "12:30", "title": "合成会議"},
                        actor=self.actor)
        plan = self.preview(buffer=5)
        self.assertEqual(plan["break_info"]["start"], "12:30")
        self.assertEqual(plan["totals"]["blocked_seconds"], 35 * 60)
        self.assertEqual(plan["totals"]["break_seconds"], 3600)
        self.assertEqual(plan["placed"], 2)

    def test_lunch_can_end_just_before_a_meeting_to_keep_the_next_booking(self):
        self.lunch_visits("10:20", "14:30")
        schedule.create(self.db, self.registry, {"kind": "core.meeting", "staff_id": self.actor,
                        "event_date": DAY, "start_time": "12:30", "end_time": "14:00", "title": "合成会議"},
                        actor=self.actor)
        plan = self.preview(buffer=5)
        self.assertEqual([s["arrival"] for s in plan["stops"]], ["10:20", "14:30"])
        self.assertEqual(plan["break_info"], {"start": "11:30", "end": "12:30", "after_stop": 1,
                                               "location": "office", "automatic": True})
        self.assertEqual(plan["legs"][2]["departure"], "14:00")
        self.assertEqual(plan["totals"]["blocked_seconds"], 90 * 60)
        self.assertEqual(plan["totals"]["break_seconds"], 3600)

    def test_earlier_lunch_can_preserve_a_fixed_thirteen_oclock_visit(self):
        self.lunch_visits("10:30", "13:00")
        plan = self.preview(buffer=5)
        self.assertEqual([s["arrival"] for s in plan["stops"]], ["10:30", "13:00"])
        self.assertEqual(plan["break_info"]["end"], "12:48")
        self.assertEqual(plan["break_info"]["start"], "11:48")
        self.assertEqual(plan["legs"][2]["departure"], "12:48")
        self.assertEqual(plan["totals"]["break_seconds"], 3600)

    def test_each_office_keeps_its_own_lunch_setting(self):
        self.lunch_policy("near_stop")
        other = VisitMapCase()
        self.addCleanup(other.doCleanups)
        other.setUp()
        self.assertEqual(other.call()["lunch_fallback"], "shift_return")
        self.assertEqual(self.call()["lunch_fallback"], "near_stop")

    def test_nearby_break_can_finish_in_time_for_a_locked_visit(self):
        self.lunch_visits("11:00", "13:00")
        self.lunch_policy("near_stop")
        plan = self.preview(buffer=5)
        self.assertEqual(plan["break_info"], {"start": "11:53", "end": "12:53", "after_stop": 1,
                                               "location": "stop", "automatic": True})
        self.assertEqual([leg["to"] for leg in plan["legs"]], [1, 2, "office"])
        self.assertEqual(plan["legs"][1]["departure"], "12:53")
        self.assertEqual(plan["stops"][1]["arrival"], "13:00")

    def test_delayed_break_after_the_last_return_does_not_change_the_return_deadline(self):
        self.lunch_visits("10:15", "11:45")
        options = {"return_by": "12:15"}
        plan = self.preview(buffer=5, options=options)
        self.assertEqual(plan["placed"], 2)
        self.assertEqual(plan["return_at"], "12:15")
        self.assertEqual(plan["break_info"], {"start": "12:15", "end": "13:15", "after_stop": 2,
                                               "location": "office", "automatic": True, "after_return": True})
        self.assertEqual(plan["totals"]["break_seconds"], 0)
        self.assertEqual(plan["totals"]["elapsed_seconds"], 195 * 60)
        repeat = self.preview(buffer=5, options=dict(options, order=[1, 2], version=plan["version"]))
        self.assertEqual(repeat["break_info"], plan["break_info"])
        self.assertEqual(repeat["totals"], plan["totals"])

    def test_break_after_the_last_return_keeps_promised_afternoon_visits(self):
        """昼前から会議や連絡済みの訪問が続く日は、訪問を外さず、帰着した後に休憩を取る。"""
        self.lunch_visits("12:00", "13:00")
        for plan in (self.preview(buffer=5), self.plan()):
            self.assertEqual([s["arrival"] for s in plan["stops"]], ["12:00", "13:00"])
            self.assertFalse(plan["excluded"])
            self.assertTrue(plan["break_info"]["after_return"])
            self.assertEqual(plan["break_info"]["start"], plan["return_at"])
            self.assertEqual(plan["totals"]["break_seconds"], 0)
            fixed = {"order": [1, 2], "version": plan["version"]}
            again = self.plan(**fixed) if "review" not in plan else self.preview(buffer=5, options=fixed)
            self.assertEqual(again["break_info"], plan["break_info"])

    def test_meeting_before_a_promised_visit_moves_the_break_after_it(self):
        schedule.create(self.db, self.registry, {"kind": "core.meeting", "staff_id": self.actor,
                        "event_date": DAY, "start_time": "11:00", "end_time": "12:00", "title": "合成会議"},
                        actor=self.actor)
        self.save(self.a, EAST)
        vid = self.visit(self.a, "13:00", minutes=15)
        visits.update(self.db, self.registry, vid, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        plan = self.preview(buffer=5)
        self.assertEqual((plan["placed"], plan["blocked"]), (1, False))
        self.assertTrue(plan["break_info"]["after_return"])

    def test_compare_lunch_only_after_restoring_each_routes_missed_bookings(self):
        # With lunch on return, EAST and both BRANCH visits appear to fit. Restoring the
        # missed NORTH bookings blocks that drive. Lunch at noon keeps both NORTH visits.
        minutes = [(0, 1, 10), (0, 2, 10), (0, 3, 30), (1, 0, 40), (2, 0, 5), (3, 0, 5),
                   (1, 2, 45), (1, 3, 40), (2, 3, 35)]
        edges = [[a, b, t * 60, t * 450] for a, b, t in minutes]
        self.settings.region = roads.Region(dict(synthetic_region(), edges=edges), "synthetic")
        schedule.create(self.db, self.registry, {"kind": "core.meeting", "staff_id": self.actor,
                        "event_date": DAY, "start_time": "09:30", "end_time": "12:00", "title": "合成会議"},
                        actor=self.actor)
        bookings = [(EAST, "13:00"), (NORTH, "13:25"), (NORTH, "13:50"), (BRANCH, "14:10"), (BRANCH, "14:25")]
        for i, (point, start) in enumerate(bookings):
            pid = records.create(self.db, "patient", {"name": f"合成 {i}", "address": f"合成地点{i}", "phone": "000"},
                                 actor=self.actor, registry=self.registry)["patient_id"]
            links.link(self.db, pid, 13 + i, actor=self.actor)
            self.save(pid, point)
            vid = self.visit(pid, start, minutes=10)
            visits.update(self.db, self.registry, vid, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        with patch.object(homecare_local_route, "_matrix", wraps=homecare_local_route._matrix) as matrix:
            trial, suggestion = self.plan(), self.preview(buffer=0)
        self.assertEqual(matrix.call_count, 2, "each request builds the directed matrix only once")
        for plan in (trial, suggestion):
            self.assertEqual([s["arrival"] for s in plan["stops"]], ["13:25", "13:50"])
            self.assertEqual(plan["break_info"]["start"], "12:00")
            self.assertEqual(len(plan["excluded"]), 3)
        self.assertTrue(suggestion["blocked"])

    def test_visit_without_a_time_never_pushes_lunch_past_the_afternoon(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        self.visit(self.a, minutes=170)
        self.visit(self.b, minutes=170)
        plan = self.preview(buffer=5)
        self.assertEqual(plan["placed"], 2)
        self.assertFalse(plan["break_info"].get("after_return"))
        self.assertFalse(plan["break_unavailable"])
        self.assertEqual(plan["totals"]["break_seconds"], 3600)

    def test_equal_booking_count_prefers_the_break_that_keeps_more_confirmed_times(self):
        self.lunch_visits("12:55", "14:40")
        self.visit(self.a, "15:00", minutes=20)
        schedule.create(self.db, self.registry, {"kind": "core.meeting", "staff_id": self.actor,
                        "event_date": DAY, "start_time": "11:00", "end_time": "12:00", "title": "合成会議"},
                        actor=self.actor)
        # Both alternatives fit two bookings. A 13:32 lunch loses the 14:40 promise.
        plan = self.preview(buffer=5)
        self.assertEqual([s["arrival"] for s in plan["stops"]], ["12:55", "14:40"])
        self.assertEqual([row["start_time"] for row in plan["excluded"]], ["15:00"])
        self.assertFalse(plan["break_unavailable"])
        self.assertTrue(plan["break_info"]["after_return"])
        self.assertEqual((plan["break_info"]["start"], plan["break_info"]["end"]), ("15:30", "16:30"))
        self.assertTrue(plan["blocked"])  # The third visit still needs to be rescheduled.

    def full_lunch_calendar(self):
        self.lunch_visits("10:20", "17:00")
        return schedule.create(self.db, self.registry, {"kind": "core.meeting", "staff_id": self.actor,
                               "event_date": DAY, "start_time": "11:00", "end_time": "16:30", "title": "合成会議"},
                               actor=self.actor)

    def test_impossible_lunch_keeps_announced_appointments_visible_for_both_office_policies(self):
        self.full_lunch_calendar()
        for policy in ("shift_return", "near_stop"):
            if policy == "near_stop":
                self.lunch_policy(policy)
            preview = self.preview(buffer=5)
            ordered = self.preview(buffer=5, options={"order": [1, 2], "version": preview["version"]})
            for plan in (preview, ordered, self.preview(buffer=5, options={"mode": "estimate"}), self.plan()):
                self.assertEqual([s["arrival"] for s in plan["stops"]], ["10:20", "17:00"])
                self.assertEqual(plan["placed"], 2)
                self.assertFalse(plan["excluded"])
                self.assertTrue(plan["break_unavailable"])
                self.assertFalse(plan["ready"])
                self.assertIsNone(plan["break_info"])
                self.assertEqual(plan["totals"]["break_seconds"], 0)
                self.assertNotIn("lunch", [leg["to"] for leg in plan["legs"]])
            self.assertTrue(preview["blocked"])
            self.assertFalse(preview["can_apply"])
            with self.assertRaises(store.Conflict):
                self.apply(preview, buffer=5)
        # A user-specified break stays authoritative. No automatic replacement is allowed.
        custom = self.preview(buffer=5, options={"break_start": "09:10", "break_end": "10:10", "lunch_return": True})
        self.assertFalse(custom["break_unavailable"])
        self.assertEqual(custom["break_info"]["start"], "09:10")
        self.assertEqual(custom["placed"], 2)

    def test_booked_morning_does_not_remove_lunch_or_the_apply_guard(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        vid = self.visit(self.b, "17:10", minutes=15)
        visits.update(self.db, self.registry, vid, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        meeting = schedule.create(self.db, self.registry, {"kind": "core.meeting", "staff_id": self.actor,
                                  "event_date": DAY, "start_time": "09:00", "end_time": "16:30", "title": "合成会議"},
                                  actor=self.actor)
        addition = {"kind": "pharmacy.task.contract", "patient_id": self.a, "minutes": 10, "start_time": "16:40"}
        params = {"activities": [addition], "buffer": 5}
        for policy in ("shift_return", "near_stop"):
            if policy == "near_stop":
                self.lunch_policy(policy)
            plan = self.preview(**params)
            self.assertEqual([s["arrival"] for s in plan["stops"]], ["16:40", "17:10"])
            self.assertEqual(len(plan["changes"]), 1)
            self.assertFalse(plan["excluded"])
            self.assertTrue(plan["break_unavailable"])
            self.assertTrue(plan["blocked"])
            self.assertFalse(plan["can_apply"])
            self.assertIsNone(plan["break_info"])
            with self.assertRaises(store.Conflict):
                self.apply(plan, **params)
            self.assertEqual(len(visits.for_day(self.db, DAY)), 1)
            self.assertFalse(self.request()["history"])
            self.assertTrue(self.plan()["break_unavailable"])
        schedule.update(self.db, self.registry, meeting["event_id"], {"end_time": "15:00"},
                        expected_version=1, actor=self.actor)
        fixed = self.preview(**params)
        self.assertEqual((fixed["break_info"]["start"], fixed["break_info"]["end"]), ("15:00", "16:00"))
        self.assertFalse(fixed["break_unavailable"])
        self.assertTrue(fixed["can_apply"])
        with self.assertRaises(store.Conflict):
            self.apply(plan, **params)
        self.assertEqual(self.apply(fixed, **params)["count"], 1)

    def test_afternoon_emergency_after_morning_work_precedes_the_delayed_lunch(self):
        self.save(self.a, EAST)
        schedule.create(self.db, self.registry, {"kind": "core.meeting", "staff_id": self.actor,
                        "event_date": DAY, "start_time": "09:00", "end_time": "13:00", "title": "合成会議"},
                        actor=self.actor)
        for policy, location in (("shift_return", "office"), ("near_stop", "stop")):
            if policy == "near_stop":
                self.lunch_policy(policy)
            plan = self.preview(urgent_patient_id=self.a, urgent_minutes=15, buffer=5)
            self.assertEqual(plan["stops"][0]["arrival"], "13:05")
            self.assertTrue(plan["can_apply"])
            pause = plan["break_info"]
            self.assertEqual((pause["location"], pause["after_stop"]), (location, 1))
            self.assertEqual(pause["start"], plan["return_at"] if location == "office" else plan["stops"][0]["leave"])

    def test_morning_off_is_not_a_meeting_and_needs_no_second_break(self):
        self.save(self.a, EAST)
        self.visit(self.a, "13:05", minutes=15)
        schedule.create(self.db, self.registry, {"kind": "core.leave", "staff_id": self.actor,
                        "event_date": DAY, "start_time": "09:00", "end_time": "13:00", "title": "合成休暇"},
                        actor=self.actor)
        for plan in (self.plan(), self.preview()):
            self.assertIsNone(plan["break_info"])
            self.assertFalse(plan["break_unavailable"])
            self.assertEqual([s["arrival"] for s in plan["stops"]], ["13:05"])

    def test_no_lunch_exception_just_to_fit_an_unconfirmed_booking(self):
        self.full_lunch_calendar()
        visits.update(self.db, self.registry, 2, {"time_confirmed": False}, actor=self.actor, expected_version=2)
        plan = self.preview(buffer=5)
        self.assertFalse(plan["break_unavailable"])
        self.assertEqual([s["arrival"] for s in plan["stops"]], ["10:20"])
        self.assertEqual([row["start_time"] for row in plan["excluded"]], ["17:00"])
        self.assertTrue(plan["blocked"])

    def test_unavailable_lunch_blocks_writes_until_a_fresh_calculation_with_a_break(self):
        meeting = self.full_lunch_calendar()
        addition = {"kind": "pharmacy.task.contract", "patient_id": self.a, "minutes": 10, "start_time": "09:30"}
        params = {"activities": [addition], "buffer": 5}
        plan = self.preview(**params)
        self.assertEqual(len(plan["changes"]), 1)
        self.assertEqual(plan["placed"], 3)
        self.assertTrue(plan["break_unavailable"])
        self.assertTrue(plan["blocked"])
        self.assertFalse(plan["can_apply"])
        self.assertFalse(plan["excluded"])
        with self.assertRaises(store.Conflict):
            self.apply(plan, **params)
        self.assertEqual(len(visits.for_day(self.db, DAY)), 2)
        self.assertFalse(self.request()["history"])
        schedule.update(self.db, self.registry, meeting["event_id"], {"end_time": "12:00"},
                        expected_version=1, actor=self.actor)
        with self.assertRaises(store.Conflict):
            self.apply(plan, **params)
        fixed = self.preview(**params)
        self.assertNotEqual(fixed["review"], plan["review"])
        self.assertFalse(fixed["break_unavailable"])
        self.assertEqual(fixed["totals"]["break_seconds"], 3600)
        self.assertTrue(fixed["can_apply"])
        self.assertEqual(self.apply(fixed, **params)["count"], 1)
        self.assertEqual(len(visits.for_day(self.db, DAY)), 3)

    def test_custom_lunch_overrides_policy_and_invalid_policy_never_becomes_a_default(self):
        self.lunch_visits("11:20")
        self.lunch_policy("near_stop")
        options = {"break_start": "12:15", "break_end": "12:50", "lunch_return": True}
        plan = self.preview(buffer=5, options=options)
        self.assertEqual(plan["break_info"], {"start": "12:15", "end": "12:50", "after_stop": 1,
                                               "location": "office", "automatic": False})
        self.assertEqual(plan["totals"]["break_seconds"], 35 * 60)
        self.db.execute("UPDATE homecare_settings SET value_json='null' WHERE key='core.schedule.lunch_fallback'")
        self.assertIsNone(self.request()["lunch_fallback"])
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.preview(buffer=5)
        self.assertEqual(self.preview(buffer=5, options=options)["break_info"], plan["break_info"])

    def test_route_trial_and_suggestion_honour_the_same_office_lunch_policy(self):
        self.lunch_visits("11:45")
        self.lunch_policy("near_stop")
        plan = self.plan()
        self.assertEqual(plan["break_info"], {"start": "12:00", "end": "13:00", "after_stop": 1,
                                               "location": "stop", "automatic": True})
        self.assertEqual(plan["totals"]["break_seconds"], 3600)
        self.assertEqual(self.preview(buffer=0)["break_info"], plan["break_info"])
        manual = self.plan(version=plan["version"], mode="manual", order=[1, 2], travel_minutes=[5, 7, 10],
                           break_start="12:00", break_end="13:00")
        self.assertEqual(manual["break_info"], dict(plan["break_info"], automatic=False))
        self.assertEqual([leg["travel_seconds"] for leg in manual["legs"]], [300, 420, 600])

    def test_applying_revalidates_tenant_policy_even_when_both_would_return_at_noon(self):
        self.lunch_visits("10:00")
        params = {"activities": [{"kind": "pharmacy.task.collection", "patient_id": self.a, "minutes": 10}]}
        plan = self.preview(**params)
        self.assertTrue(plan["can_apply"])
        self.lunch_policy("near_stop")
        with self.assertRaises(store.Conflict):
            self.apply(plan, **params)
        self.assertEqual(len(visits.for_day(self.db, DAY)), 2)
        refreshed = self.preview(**params)
        self.assertEqual(refreshed["break_info"], plan["break_info"])
        self.assertEqual(self.apply(refreshed, **params)["count"], 1)
        self.assertEqual(len(visits.for_day(self.db, DAY)), 3)

    def test_default_hour_and_explicit_minutes_match_in_both_event_conflict_directions(self):
        event = schedule.create(self.db, self.registry, {"kind": "core.meeting", "staff_id": self.actor,
                                "event_date": DAY, "start_time": "10:00", "end_time": "10:30", "title": "合成会議"},
                                actor=self.actor)
        for when, minutes, overlap in (("09:00", None, False), ("09:01", None, True), ("09:45", 15, False),
                                       ("09:46", 15, True), ("10:30", None, False)):
            vid = self.visit(self.a, when, minutes=minutes)
            row = visits.visit(self.db, vid)
            self.assertEqual(bool(schedule.event_warnings(self.db, self.registry, row)), overlap, (when, minutes))
            conflicts = schedule.event_conflicts(self.db, self.registry, event)
            self.assertEqual(vid in {item["visit_id"] for item in conflicts}, overlap, (when, minutes))

    def test_three_conferences_block_only_attendees_and_never_create_visits(self):
        self.save(self.a, EAST)
        for hour, kind in enumerate(("core.discharge_conference", "core.care_team_meeting", "core.death_conference"), 9):
            self.call("meeting.create", patient=self.b, values={"kind": kind, "meeting_date": DAY,
                      "place": "合成会場", "staff_ids": [self.actor], "start_time": f"{hour:02}:00",
                      "end_time": f"{hour + 1:02}:00"})
        self.assertFalse(visits.for_day(self.db, DAY))
        self.assertEqual(len(self.request()["commitments"]), 3)
        self.assertEqual(self.request(allowed={11})["commitments"], [])
        self.assertTrue(meetings.on_day(self.db, DAY)[0]["patient_name"])
        self.assertFalse(schedule.blocked_minutes(self.db, self.registry, self.clerk, DAY))
        plan = self.preview(allowed={11}, urgent_patient_id=self.a, urgent_minutes=15)
        self.assertEqual(plan["stops"][0]["arrival"], "12:05")
        self.assertEqual(plan["urgent_visit_id"], -self.a)
        self.assertTrue(plan["break_info"]["after_return"])
        self.assertEqual(plan["break_info"]["start"], plan["return_at"])
        self.assertFalse(plan["break_unavailable"])
        self.assertNotIn("合成会場", str(plan))
        self.assertEqual(plan["totals"]["blocked_seconds"], 3 * 3600)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.call("meeting.create", allowed={11}, patient=self.b, values={"kind": "core.death_conference",
                      "meeting_date": DAY, "staff_ids": [self.actor]})

    def test_business_stops_share_routing_without_suppressing_care_or_generating_clinical_counts(self):
        self.save(self.a, EAST)
        self.assign(self.a)
        self.rx(self.a, days=2)
        tasks = [{"kind": kind, "patient_id": self.a, "minutes": 10} for kind in pharmacy_module.TASKS]
        tasks[0].update(start_time="10:00", time_confirmed=True)
        plan = self.preview(activities=tasks)
        self.assertEqual(len(plan["changes"]), 4)
        self.assertEqual(plan["totals"]["buffer_seconds"], 1200)
        self.apply(plan, activities=tasks)
        self.assertEqual(len(visits.for_day(self.db, DAY)), 4)
        self.assertNotIn(self.a, visits.next_planned_dates(self.db, DAY, [self.a]))
        self.assertNotIn(self.a, visits.next_planned(self.db, DAY))
        self.assertFalse(visits.upcoming(self.db, self.a, DAY))
        self.assertTrue(notices._no_next(self.db, self.registry, DAY, {self.a}))
        self.assertEqual(self.request()["items"][0]["day"], DAY)
        self.assertEqual(self.preview(patient_ids=[self.a])["placed"], 5)
        with self.assertRaises(store.Conflict):
            self.preview(activities=tasks)
        for visit in visits.for_day(self.db, DAY):
            if visit["kind"] == "pharmacy.task.collection":
                self.assertTrue(visit["time_confirmed"])
                self.assertEqual(visit["start_time"], "10:00")
            with self.assertRaises(records.InvalidFields), store.transaction(self.db):
                reports.create_tx(self.db, {"visit_id": visit["visit_id"], "patient_id": self.a}, actor=self.actor)
            visits.update(self.db, self.registry, visit["visit_id"], {"status": "done"}, expected_version=1, actor=self.actor)
        self.assertFalse(visits.done(self.db, self.a))
        self.assertEqual(set(counting.month_counts(self.db, pharmacy_module.MODULE, self.a, DAY[:7])["groups"].values()), {0})
        self.assertEqual(stats._visit_stats(self.db, self.registry, self.now.date())["today"]["total"], 0)
        self.assertEqual(stats._record_stats(self.db, self.now.date())["memo_missing"], 0)

    def test_meeting_travel_blocks_slots_and_changes_invalidate_review(self):
        self.save(self.a, EAST)
        args = {"urgent_patient_id": self.a, "urgent_minutes": 20}
        values = {"kind": "core.discharge_conference", "meeting_date": DAY, "start_time": "09:40", "end_time": "10:20",
                  "staff_ids": [self.actor], "travel_before": 15, "travel_after": 10}
        meeting = self.call("meeting.create", patient=self.a, values=values)["record"]
        result = self.preview(**args)
        self.assertEqual(schedule.blocked_minutes(self.db, self.registry, self.actor, DAY), [(565, 630)])
        self.assertEqual(result["stops"][0]["arrival"], "10:35")
        self.assertEqual(self.request()["commitments"][0]["travel_before"], 15)
        self.call("meeting.update", id=meeting["meeting_id"], expected_version=1, values={"travel_after": 20})
        with self.assertRaises(store.Conflict):
            self.apply(result, **args)
        for bad in ({"travel_before": 600}, {"travel_before": True}, {"travel_after": -1},
                    {"end_time": ""}, {"travel_after": 1000}):
            with self.assertRaises(records.InvalidFields):
                self.call("meeting.create", patient=self.a, values=values | bad)

    def test_joint_appointment_and_fixed_business_errand_remain_fixed_during_emergency(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        joint = {"kind": "pharmacy.physician_joint", "patient_id": self.a, "minutes": 20, "start_time": "10:30"}
        self.apply(self.preview(activities=[joint]), activities=[joint])
        task = {"kind": "pharmacy.task.contract", "patient_id": self.b, "minutes": 10, "start_time": "11:50"}
        args = {"activities": [task], "urgent_patient_id": self.b, "urgent_minutes": 15}
        result = self.preview(**args)
        self.assertEqual([s["arrival"] for s in result["stops"]], ["09:12", "10:30", "11:50"])
        self.assertEqual([s["locked"] for s in result["stops"]], [False, True, True])
        self.assertEqual([c["kind"] for c in result["changes"]], ["pharmacy.emergency_visit", "pharmacy.task.contract"])
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.preview(activities=[task], allowed={11})
        for invalid in (dict(task, kind="core.death_conference"), dict(task, time_confirmed=True, start_time=None),
                        dict(task, minutes=0), dict(task, start_time="25:00"), dict(task, actor=self.clerk)):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.preview(activities=[invalid])
        with self.assertRaises(store.Conflict):
            self.preview(activities=[task, task])
        changed = dict(task, kind="pharmacy.task.collection")
        with self.assertRaises(store.Conflict):
            self.apply(result, **{**args, "activities": [changed]})
        self.assertEqual(len(visits.for_day(self.db, DAY)), 1)

    def test_substitute_is_a_separate_option_after_all_primary_days_fail(self):
        self.assign(self.a)
        self.rx(self.a)
        self.prefer(self.a, "10:00", "11:00", "0,1")
        replacement = records.create(self.db, "staff", {"name": "合成 代行", "qualifications": ["pharmacy.pharmacist"]},
                                     actor=self.actor, registry=self.registry)["staff_id"]
        for day in (DAY, "2026-12-22"):
            event = schedule.create(self.db, self.registry, {"event_date": day, "kind": "core.leave", "staff_id": self.actor,
                                                             "all_day": True, "title": "合成"}, actor=self.actor)
            item = self.request()["items"][0]
            if day == DAY:
                first_leave = event
                self.assertNotIn("alternative", item)
                self.assertEqual(item["day"], "2026-12-22")
        self.assertIsNone(item["day"])
        self.assertEqual(item["alternative"], {"staff_id": replacement, "day": "2026-12-22"})
        self.save(self.a, NORTH)
        args = {"staff": replacement, "date": "2026-12-22", "patient_ids": [self.a], "substitute_for": self.actor,
                "suggested_from": DAY}
        result = self.preview(**args)
        self.assertEqual(result["stops"][0]["arrival"], "10:00")
        schedule.delete(self.db, first_leave["event_id"], expected_version=1, actor=self.actor)
        with self.assertRaises(store.Conflict):
            self.apply(result, **args)
        self.assertFalse(visits.for_day(self.db, args["date"]))
        self.assertEqual(self.request()["items"][0]["day"], DAY)
        schedule.create(self.db, self.registry, {"event_date": DAY, "kind": "core.leave", "staff_id": self.actor,
                                                  "all_day": True, "title": "合成"}, actor=self.actor)
        result = self.preview(**args)
        self.apply(result, **args)
        self.assertEqual(team.current(self.db, self.a)[0]["staff_id"], self.actor)
        self.assertEqual(visits.for_day(self.db, args["date"])[0]["staff_id"], replacement)

    def test_completed_times_override_plans_and_overnight_work_occupies_the_next_morning(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        old = self.visit(self.a, "09:00", minutes=120)
        visits.update(self.db, self.registry, old, {"status": "done", "actual_start_time": "09:01",
                                                   "actual_end_time": "09:19"}, actor=self.actor, expected_version=1)
        self.assertIsNone(self.request()["previous"])
        self.now = self.now.replace(hour=9, minute=20)
        self.assertEqual(self.request()["previous"]["visit_id"], old)
        plan = self.preview(from_visit=old, urgent_patient_id=self.b, urgent_minutes=15)
        self.assertEqual(plan["stops"][0]["arrival"], "09:32")
        overnight = self.visit(self.a)
        visits.update(self.db, self.registry, overnight, {"status": "done", "actual_start_time": "23:40",
                      "actual_end_time": "09:40", "actual_end_next_day": True}, actor=self.actor, expected_version=1)
        self.assertIsNone(self.request()["previous"])
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, "2026-12-22", include_done=True), [(0, 580)])
        self.assertEqual(self.preview(date="2026-12-22", urgent_patient_id=self.b)["stops"][0]["arrival"], "09:52")

    def test_previous_actual_without_an_end_blocks_departure_until_the_estimate_and_is_rechecked(self):
        self.save(self.b, NORTH)
        visit = self.visit(self.a, "13:30", minutes=600)
        visits.update(self.db, self.registry, visit, {"status": "done", "actual_start_time": "23:45"},
                      actor=self.actor, expected_version=1)
        args = {"date": "2026-12-22", "urgent_patient_id": self.b, "urgent_minutes": 15}
        plan = self.preview(**args)
        self.assertEqual(plan["stops"][0]["arrival"], "09:57")
        visits.update(self.db, self.registry, visit, {"actual_end_time": "09:20", "actual_end_next_day": 1},
                      actor=self.actor, expected_version=2)
        with self.assertRaises(store.Conflict):
            self.apply(plan, **args)
        self.assertFalse(visits.for_day(self.db, args["date"]))
        self.assertEqual(self.preview(**args)["stops"][0]["arrival"], "09:32")

    def test_prioritize_the_number_of_visits_over_one_long_optional_stop_and_allow_estimates(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        self.prefer(self.a, "09:00", "10:00")
        tasks = [{"kind": "pharmacy.task.collection", "patient_id": self.a, "minutes": 50},
                 {"kind": "pharmacy.task.collection", "patient_id": self.b, "minutes": 15},
                 {"kind": "pharmacy.task.contract", "patient_id": self.b, "minutes": 20}]
        result = self.preview(activities=tasks, options={"return_by": "10:17"})
        self.assertEqual([row["patient_id"] for row in result["changes"]], [self.b, self.b])
        self.assertEqual([row["patient_id"] for row in result["excluded"]], [self.a])
        self.assertTrue(result["can_apply"])
        estimate = self.preview(activities=tasks, options={"mode": "estimate"})
        self.assertEqual(estimate["placed"], 3)
        self.assertGreater(estimate["totals"]["distance_m"], 0)
        self.assertTrue(all(leg["line"] is None for leg in estimate["legs"]))
        self.assertEqual(estimate["legs"][0]["travel_seconds"], 300)

    def test_staff_workload_includes_preceding_appointments_and_never_assigns_missed_visits(self):
        self.assign(self.a)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        with store.transaction(self.db):
            availability.set_tx(self.db, self.actor, {**availability.DEFAULTS, "daily_target": 1},
                                expected_version=0, actor=self.actor)
        self.visit(self.a, "09:00", minutes=15)
        earlier = self.visit(self.a, "09:30", minutes=15, staff=False)
        visits.create(self.db, self.registry, {"patient_id": self.a, "kind": "pharmacy.task.collection",
                      "visit_date": DAY, "start_time": "13:00", "planned_minutes": 10}, actor=self.actor)
        self.now = self.now.replace(hour=10, minute=0)
        self.assertEqual([r["can_prioritize"] for r in self.request()["unassigned"]], [True, False])
        result = self.preview(urgent_patient_id=self.b)
        self.assertTrue(result["over_target"])
        self.assertTrue(result["can_apply"])
        invalid = self.preview(urgent_patient_id=self.b, unassigned_ids=[earlier])
        self.assertTrue(invalid["blocked"])
        self.assertFalse(invalid["can_apply"])
        self.assertIsNone(visits.visit(self.db, earlier)["staff_id"])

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
        # The exact same confirmation re-sent after a lost answer returns the original batch instead of failing (#1159).
        repeat = self.apply(result, **args)
        self.assertTrue(repeat["reused"])
        self.assertEqual(repeat["batch_id"], answer["batch_id"])
        self.assertEqual(len(visits.for_day(self.db, DAY)), 2)
        plan = batches.revert_plan(self.db, self.registry, answer["batch_id"])
        batches.revert(self.db, self.registry, answer["batch_id"], actor=self.actor, expected_digest=plan["digest"])
        self.assertEqual(visits.for_patient(self.db, self.b)[0]["status"], "cancelled")
        self.assertEqual(self.request()["history"][0]["status"], "reverted")

    def test_a_communicated_time_outside_the_usual_wishes_stays_in_the_route(self):
        vid = self.visit(self.a, "10:00", minutes=30)
        visits.update(self.db, self.registry, vid, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        args = {"urgent_patient_id": self.b, "urgent_minutes": 15}
        for version, wish in enumerate((("13:00", "", ""), ("", "09:20", ""), ("", "", "2"))):
            with self.subTest(wish=wish):
                self.prefer(self.a, *wish, version=version)
                result = self.preview(**args)
                self.assertEqual((result["placed"], result["excluded"], result["can_apply"]), (2, [], True))
                self.assertIn((vid, "10:00"), [(s["id"], s["arrival"]) for s in result["stops"]])
                plan = self.call("route.plan", staff=self.actor, options={})
                self.assertEqual([(s["id"], s["arrival"]) for s in plan["stops"]], [(vid, "10:00")])
        # A time nobody was told yet still follows the wish.
        visits.update(self.db, self.registry, vid, {"time_confirmed": False}, actor=self.actor, expected_version=2)
        self.assertEqual(self.preview(**args)["excluded"][0]["visit_id"], vid)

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
        self.assertEqual(result["departure"], "10:10")
        self.assertEqual(result["stops"][0]["arrival"], "10:17")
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

    def test_same_day_proposal_can_be_confirmed_until_its_departure_passes(self):
        self.save(self.a, EAST)
        args = {"urgent_patient_id": self.a, "urgent_minutes": 10}

        def at(clock):
            self.now = datetime.fromisoformat(f"{DAY}T{clock}+09:00")

        for options in ({}, {"depart_time": "09:00"}):
            with self.subTest(options=options):
                at("10:04:40")
                result = self.preview(**args, options=options)
                self.assertEqual(result["departure"], "10:10")
                confirmed = {**options, "depart_time": result["departure"]}
                at("10:10:01")
                with self.assertRaisesRegex(ValueError, "route_plan_expired"):
                    self.apply(result, **args, options=confirmed)
                self.assertFalse(visits.for_patient(self.db, self.a))
        at("10:09:50")
        self.assertEqual(self.apply(result, **args, options=confirmed)["count"], 1)
        self.assertEqual(visits.for_patient(self.db, self.a)[0]["start_time"], result["changes"][0]["after"])

    def test_a_moved_visit_may_pass_its_old_time_while_the_proposal_is_checked(self):
        def at(clock):
            self.now = datetime.fromisoformat(f"{DAY}T{clock}+09:00")

        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        vid = self.visit(self.b, "10:15", minutes=20)
        args = {"urgent_patient_id": self.a, "urgent_minutes": 10, "options": {"depart_time": "10:30"}}
        at("10:00:00")
        result = self.preview(**args)
        self.assertEqual((result["as_of"], result["departure"]), ("10:00", "10:30"))
        moved = {row["visit_id"]: row["after"] for row in result["changes"]}
        at("10:15:10")
        with self.assertRaisesRegex(ValueError, "bad_request"):     # never a time still to come
            self.apply(result, **args, as_of="10:17")
        # A page from before the update sends no time, and a new proposal leaves the visit where it was.
        with self.assertRaises(store.Conflict):
            self.apply(result, **args, as_of=None)
        self.assertEqual([row["reason"] for row in self.preview(**args)["excluded"]], ["started"])
        at("10:30:01")
        with self.assertRaisesRegex(ValueError, "route_plan_expired"):
            self.apply(result, **args)
        at("10:29:50")
        self.assertEqual(self.apply(result, **args)["count"], 2)
        self.assertEqual(visits.visit(self.db, vid)["start_time"], moved[vid])

    def test_a_visit_recorded_while_the_proposal_is_checked_still_refuses_it(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        vid = self.visit(self.b, "10:15", minutes=20)
        args = {"urgent_patient_id": self.a, "urgent_minutes": 10, "options": {"depart_time": "10:30"}}
        self.now = datetime.fromisoformat(DAY + "T10:00:00+09:00")
        result = self.preview(**args)
        self.now = datetime.fromisoformat(DAY + "T10:20:00+09:00")
        visits.update(self.db, self.registry, vid, {"status": "done", "actual_start_time": "10:14",
                                                   "actual_end_time": "10:19"}, actor=self.actor, expected_version=1)
        with self.assertRaises(store.Conflict):
            self.apply(result, **args)
        self.assertFalse(visits.for_patient(self.db, self.a))

    def test_later_departure_is_kept_and_a_late_one_stays_inside_work_hours(self):
        self.save(self.a, EAST)
        args = {"urgent_patient_id": self.a, "urgent_minutes": 10}
        self.now = datetime.fromisoformat(DAY + "T10:04:40+09:00")
        self.assertEqual(self.preview(**args, options={"depart_time": "10:06"})["departure"], "10:06")
        end = datetime.fromisoformat(f"{DAY}T{availability.of_staff(self.db, self.actor)['end_time']}:00+09:00")
        self.now = end - timedelta(minutes=3)
        self.assertEqual(self.preview(**args)["departure"], (end - timedelta(minutes=1)).strftime("%H:%M"))
        self.now = end
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.preview(**args)

    def urgent_patient(self):
        pid = records.create(self.db, "patient", {"name": "合成 臨時", "address": "合成住所3", "phone": "000"},
                             actor=self.actor, registry=self.registry)["patient_id"]
        links.link(self.db, pid, 13, actor=self.actor)
        self.save(pid, NORTH)
        return pid

    def test_shared_stop_does_not_move_away_from_a_hidden_booking(self):
        fid = self.facility(self.a, self.b)
        urgent = self.urgent_patient()
        vid = self.visit(self.a, "10:00", minutes=20)
        self.visit(self.b, "10:00", minutes=30)
        plan = self.preview(allowed={11, 13}, urgent_patient_id=urgent, urgent_minutes=60)
        stop, = [s for s in plan["stops"] if s["facility_id"] == fid]
        self.assertEqual((stop["visit_ids"], stop["arrival"], stop["locked"]), ([vid], "10:00", True))
        self.assertEqual(stop["service_seconds"], 50 * 60)
        self.assertNotIn("合成 <患者> 2", str(plan))

    def test_resident_finished_before_now_neither_locks_nor_lengthens_the_shared_stop(self):
        fid = self.facility(self.a, self.b)
        urgent = self.urgent_patient()
        done = self.visit(self.a, "10:00", minutes=20)
        vid = self.visit(self.b, "10:00", minutes=20)
        self.now = datetime.fromisoformat(DAY + "T09:50:00+09:00")
        for version, (end, locked, minutes) in enumerate((("09:50", False, 20), ("09:55", True, 29)), 1):
            visits.update(self.db, self.registry, done, {"status": "done", "actual_start_time": "09:46",
                                                         "actual_end_time": end}, actor=self.actor,
                          expected_version=version)
            plan = self.preview(urgent_patient_id=urgent, urgent_minutes=30)
            stop, = [s for s in plan["stops"] if s["facility_id"] == fid]
            self.assertEqual((stop["visit_ids"], stop["locked"], stop["service_seconds"]), ([vid], locked, minutes * 60))
            self.assertEqual(plan["stops"][0]["urgent"], not locked)

    def test_suggestion_waits_for_the_same_single_calculation(self):
        self.save(self.a, EAST)
        with patch.object(homecare_local_route, "_WAIT_SECONDS", .01):
            with homecare_local_route.calculation(), self.assertRaisesRegex(ValueError, "route_busy"):
                self.preview(urgent_patient_id=self.a)
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.preview(urgent_patient_id=self.a, options={"mode": "unknown"})
            self.assertEqual(self.preview(urgent_patient_id=self.a)["placed"], 1)

    def test_todays_plan_can_be_read_and_confirmed_until_its_departure(self):
        self.save(self.b, NORTH)
        self.now = datetime.fromisoformat(DAY + "T10:01:20+09:00")
        args = {"urgent_patient_id": self.b, "urgent_minutes": 10}
        self.assertEqual(self.preview(**args, options={"depart_time": "10:00"})["departure"], "10:10")
        self.assertEqual(self.preview(**args, options={"depart_time": "10:03"})["departure"], "10:03")
        plan = self.preview(**args)
        self.assertEqual(plan["departure"], "10:10")
        args["options"] = {"depart_time": plan["departure"]}
        self.now = self.now.replace(minute=11)
        with self.assertRaisesRegex(ValueError, "route_plan_expired"):
            self.apply(plan, **args)
        self.now = self.now.replace(minute=9)
        real = homecare_local_route.calculate

        def slow(*given):
            answer = real(*given)
            self.now = self.now.replace(minute=12)
            return answer

        with patch.object(homecare_local_route, "calculate", slow), self.assertRaisesRegex(ValueError, "route_plan_expired"):
            self.apply(plan, **args)
        self.assertFalse(visits.for_day(self.db, DAY))
        self.now = self.now.replace(minute=9)
        self.assertEqual(self.apply(plan, **args)["count"], 1)

    def test_urgent_patient_already_booked_with_someone_else_is_explained(self):
        self.save(self.a, EAST)
        visits.create(self.db, self.registry, {"patient_id": self.a, "kind": "pharmacy.home_visit", "visit_date": DAY,
                                               "staff_id": self.clerk}, actor=self.actor)
        with self.assertRaisesRegex(store.Conflict, "urgent_already_booked"):
            self.preview(urgent_patient_id=self.a)

    def test_a_stop_shared_with_people_out_of_view_is_not_moved(self):
        self.residence(self.a, self.b)
        for pid in (self.a, self.b):
            self.visit(pid, "10:00", minutes=20)
        plan = self.preview(allowed={11}, flexible=True)
        stop, = plan["stops"]
        self.assertEqual((stop["arrival"], stop["locked"], stop["service_seconds"]), ("10:00", True, 40 * 60))
        self.assertFalse(plan["changes"])
        self.assertNotIn("合成 <患者> 2", str(plan))

    def test_a_visit_without_a_fixed_place_does_not_stop_the_rest_from_being_applied(self):
        self.save(self.b, NORTH)
        errand = self.errand(self.a, start="13:00")
        args = {"urgent_patient_id": self.b}
        plan = self.preview(**args)
        self.assertEqual([(r["visit_id"], r["reason"], r["key"]) for r in plan["excluded"]],
                         [(errand, "manual_destination", None)])
        self.assertFalse(plan["ready"])
        self.assertTrue(plan["can_apply"])
        self.assertEqual(self.apply(plan, **args)["count"], 1)
        self.assertEqual(visits.visit(self.db, errand)["version"], 1)

    def test_suggestions_share_the_calculation_seats(self):
        with patch.object(homecare_local_route, "_WAIT_SECONDS", .01), homecare_local_route.calculation():
            with self.assertRaisesRegex(ValueError, "route_busy"):
                self.preview()

    def test_candidates_are_withheld_if_the_scope_changes_or_the_audit_fails(self):
        self.assign(self.a)
        self.rx(self.a)
        real, calls = candidates.context, []

        def narrowed(*args):
            rules, visible, minutes = real(*args)
            calls.append(visible)
            return rules, visible if len(calls) < 3 else set(), minutes

        with patch.object(candidates, "context", narrowed), self.assertRaises(store.Conflict):
            self.request()
        self.assertEqual(len(calls), 3)
        self.assertFalse(self.db.execute("SELECT 1 FROM audit_events WHERE kind='route.candidates'").fetchone())
        self.db.execute("CREATE TRIGGER reject_candidates BEFORE INSERT ON audit_events "
                        "WHEN NEW.kind='route.candidates' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.request()

    def test_candidates_are_searched_without_blocking_other_writes(self):
        self.assign(self.a)
        real, searched = candidates.find, []
        other = sqlite3.connect(self.root / "test.db", timeout=0, isolation_level=None)
        self.addCleanup(other.close)

        def find(*args):
            other.execute("BEGIN IMMEDIATE")
            other.execute("ROLLBACK")
            searched.append(real(*args))
            return searched[-1]

        with patch.object(candidates, "find", find):
            for allowed in (None, {11}):
                self.assertEqual(self.request(allowed=allowed), searched[-1])
        self.assertEqual(len(searched), 2)

    def test_unassigned_manual_destinations_stay_off_the_automatic_route(self):
        self.assign(self.a)
        self.save(self.a, EAST)
        allowed = self.visit(self.a, "10:00", minutes=15, staff=False)
        manual = visits.create(self.db, self.registry, {"patient_id": self.a, "kind": "pharmacy.task.bereavement",
                               "visit_date": DAY, "start_time": "13:00", "planned_minutes": 15}, actor=self.actor)
        self.assertEqual([r["visit_id"] for r in self.request()["unassigned"]], [allowed])
        self.assertTrue(self.preview(unassigned_ids=[allowed])["can_apply"])
        with self.assertRaises(store.Conflict):
            self.preview(unassigned_ids=[manual["visit_id"]])
        self.assertIsNone(visits.visit(self.db, manual["visit_id"])["staff_id"])

    def test_a_route_calculation_and_its_apply_never_write_a_contact(self):
        self.assign(self.a)
        self.save(self.a, EAST)
        vid = self.visit(self.a, None, minutes=15, staff=False)
        args = {"unassigned_ids": [vid], "flexible": True}
        plan = self.preview(buffer=5, **args)
        # A discarded calculation leaves no trace in the contact records (#1161).
        self.assertFalse(self.db.execute("SELECT 1 FROM contact_logs").fetchone())
        self.apply(plan, **args)
        # Confirming the plan does not notify anyone either: a contact is always a person's own record.
        self.assertFalse(self.db.execute("SELECT 1 FROM contact_logs").fetchone())

    def test_repeated_apply_returns_the_same_batch_without_writing_twice(self):
        self.assign(self.a)
        self.save(self.a, EAST)
        vid = self.visit(self.a, None, minutes=15, staff=False)
        args = {"unassigned_ids": [vid], "flexible": True}
        plan = self.preview(buffer=5, **args)
        first = self.apply(plan, **args)
        self.assertFalse(first["reused"])
        written = self.db.execute("SELECT count(*) c FROM visits WHERE staff_id IS NOT NULL").fetchone()["c"]
        # The same request re-sent after its response was lost returns the original batch.
        second = self.apply(plan, **args)
        self.assertTrue(second["reused"])
        self.assertEqual(second["batch_id"], first["batch_id"])
        self.assertEqual(second["count"], first["count"])
        self.assertEqual(self.db.execute("SELECT count(*) c FROM visits WHERE staff_id IS NOT NULL").fetchone()["c"], written)
        self.assertEqual(self.db.execute("SELECT count(*) c FROM visit_batches").fetchone()["c"], 1)
        self.assertEqual(visits.visit(self.db, vid)["staff_id"], self.actor)

    def test_replayed_apply_after_the_visits_changed_reports_stale(self):
        self.assign(self.a)
        self.save(self.a, EAST)
        vid = self.visit(self.a, None, minutes=15, staff=False)
        args = {"unassigned_ids": [vid], "flexible": True}
        plan = self.preview(buffer=5, **args)
        self.apply(plan, **args)
        current = visits.visit(self.db, vid)
        visits.update(self.db, self.registry, vid, {"start_time": "12:30"}, actor=self.actor,
                      expected_version=current["version"])
        with self.assertRaises(store.Conflict):
            self.apply(plan, **args)

    def test_unassigned_rows_carry_the_visit_identity_a_selection_is_restored_on(self):
        self.assign(self.a)
        self.save(self.a, EAST)
        morning = self.visit(self.a, "09:30", minutes=15, staff=False)
        afternoon = self.visit(self.a, "14:00", minutes=15, staff=False)
        rows = self.request()["unassigned"]
        # Two visits of one patient on one day stay two distinct rows, never merged by patient or stop.
        self.assertEqual([r["visit_id"] for r in rows], [morning, afternoon])
        for row in rows:
            self.assertEqual(row["patient_id"], self.a)
            self.assertEqual(row["visit_date"], DAY)
            self.assertEqual(row["version"], 1)
        # A change of the visit bumps its version, so a stored selection cannot move onto it unnoticed.
        visits.update(self.db, self.registry, morning, {"start_time": "09:45"}, actor=self.actor, expected_version=1)
        rows = {r["visit_id"]: r for r in self.request()["unassigned"]}
        self.assertEqual(rows[morning]["version"], 2)
        self.assertEqual(rows[afternoon]["version"], 1)
        # A cancelled visit is not offered at all; it cannot be restored either.
        visits.update(self.db, self.registry, afternoon, {"status": "cancelled"}, actor=self.actor, expected_version=1)
        self.assertEqual([r["visit_id"] for r in self.request()["unassigned"]], [morning])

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
        real = homecare_local_route.calculate

        def change(*args):
            self.assertFalse(self.db.in_transaction)
            answer = real(*args)
            self.prefer(self.a, "14:00", version=1)
            return answer

        with patch.object(homecare_local_route, "calculate", change), self.assertRaises(store.Conflict):
            self.preview()
        self.assertFalse(self.db.execute("SELECT 1 FROM visit_batches").fetchone())
        self.assertIsNone(visits.for_patient(self.db, self.a)[0]["start_time"])

    def progress(self, vid, *phases):
        """Record how far the visit has come, exactly as the visit screen does."""
        row = episodes.create_episode(self.db, {"visit_id": vid}, actor=self.actor)
        for phase in phases:
            row = episodes.transition_episode(self.db, self.registry, row["episode_id"], phase, reason="合成の理由",
                                              expected_version=row["version"], actor=self.actor)
        return row

    def test_a_visit_under_way_keeps_its_time_while_the_rest_is_arranged_again(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        args = {"urgent_patient_id": self.b, "urgent_minutes": 45}
        for phases in ((), ("departed",), ("departed", "onsite"), ("departed", "blocked"), ("cancelled",)):
            with self.subTest(phases=phases):
                vid = self.visit(self.a, "09:15", minutes=20)
                self.progress(vid, *phases)
                plan = self.preview(**args)
                moved = [row["visit_id"] for row in plan["changes"]]
                self.assertEqual(moved, [None] if phases else [None, vid])
                stop = next(row for row in plan["stops"] if row["id"] == vid)
                self.assertEqual((stop["locked"], stop["arrival"] == "09:15"), (bool(phases), bool(phases)))
                trial = next(row for row in self.plan()["stops"] if row["id"] == vid)
                self.assertEqual(trial["locked"], bool(phases))
                visits.update(self.db, self.registry, vid, {"status": "cancelled"}, actor=self.actor, expected_version=1)

    def test_a_visit_on_the_way_never_blocks_the_plan_it_cannot_join(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        vid = self.visit(self.a, "10:05", minutes=20)
        self.progress(vid, "departed")
        self.now = datetime.fromisoformat(DAY + "T09:58:00+09:00")
        args = {"urgent_patient_id": self.b, "urgent_minutes": 45}
        plan = self.preview(**args)
        self.assertEqual([(row["visit_id"], row["reason"]) for row in plan["excluded"]], [(vid, "in_progress")])
        self.assertGreaterEqual(plan["stops"][0]["arrival"], "10:25", "its own time stays taken")
        self.assertEqual(self.apply(plan, **args)["count"], 1)
        saved = visits.visit(self.db, vid)
        self.assertEqual((saved["start_time"], saved["version"]), ("10:05", 1))

    def test_a_visit_on_the_way_without_a_place_still_stops_the_plan(self):
        self.save(self.b, NORTH)
        vid = self.visit(self.a, "09:15", minutes=20)
        args = {"urgent_patient_id": self.b, "urgent_minutes": 45}
        before = self.preview(**args)
        self.progress(vid, "departed")
        plan = self.preview(**args)
        for row in (before, plan):
            self.assertEqual([(x["visit_id"], x["reason"]) for x in row["excluded"]], [(vid, "missing")])
            self.assertFalse(row["can_apply"])

    def test_a_visit_on_the_way_without_a_road_still_stops_the_plan(self):
        self.save(self.b, NORTH)
        vid = self.visit(self.a, "09:15", minutes=20)
        self.progress(vid, "departed")
        args = {"urgent_patient_id": self.b, "urgent_minutes": 45}
        for point, reason in (([135.1, 34.1], "unconnected"), (BRANCH, "unreachable")):
            with self.subTest(reason=reason):
                self.save(self.a, point)
                plan = self.preview(**args)
                self.assertEqual([(row["visit_id"], row["reason"]) for row in plan["excluded"]], [(vid, reason)])
                self.assertEqual((plan["blocked"], plan["can_apply"]), (True, False))

    def test_a_visit_under_way_without_a_time_waits_for_a_person(self):
        self.save(self.a, EAST)
        vid = self.visit(self.a, minutes=20)
        self.progress(vid, "departed", "onsite")
        plan = self.preview()
        self.assertEqual([row["reason"] for row in plan["excluded"]], ["progress_untimed"])
        self.assertFalse(plan["can_apply"])
        self.assertEqual([row["reason"] for row in self.plan()["excluded"]], ["progress_untimed"])
        with self.assertRaises(store.Conflict):
            self.apply(plan)
        self.assertIsNone(visits.visit(self.db, vid)["start_time"])
        visits.update(self.db, self.registry, vid, {"start_time": "09:30"}, actor=self.actor, expected_version=1)
        plan = self.preview()
        self.assertEqual((plan["stops"][0]["arrival"], plan["changes"], plan["blocked"]), ("09:30", [], False))

    def test_an_untimed_visit_others_go_along_on_gets_no_time_from_a_proposal(self):
        self.save(self.a, EAST)
        vid = self.visit(self.a, minutes=20)
        self.assertEqual([row["visit_id"] for row in self.preview()["changes"]], [vid])
        made = visits.update(self.db, self.registry, vid, {"companions": [{"staff_id": self.clerk}]},
                             actor=self.actor, expected_version=1)
        plan = self.preview()
        self.assertEqual([(row["visit_id"], row["reason"]) for row in plan["excluded"]], [(vid, "companion_time")])
        self.assertEqual((plan["changes"], plan["can_apply"]), ([], False))
        visits.update(self.db, self.registry, vid, {"start_time": "09:30"}, actor=self.actor,
                      expected_version=made["version"])
        plan = self.preview()
        self.assertEqual((plan["stops"][0]["arrival"], plan["changes"], plan["excluded"]), ("09:30", [], []))

    def test_setting_out_after_the_proposal_refuses_it(self):
        self.save(self.a, EAST)
        vid = self.visit(self.a, minutes=20)
        plan = self.preview()
        self.assertTrue(plan["can_apply"])
        self.progress(vid, "departed")
        self.assertEqual(visits.visit(self.db, vid)["version"], 1, "the visit's own version does not tell")
        with self.assertRaises(store.Conflict):
            self.apply(plan)
        self.assertIsNone(visits.visit(self.db, vid)["start_time"])

    def test_other_records_of_the_visit_leave_the_proposal_usable(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        vid = self.visit(self.a, "09:15", minutes=20)
        self.visit(self.b, minutes=20)
        plan = self.preview()
        self.assertTrue(plan["can_apply"])
        row = self.progress(vid)
        with store.transaction(self.db):
            episodes.update_episode_tx(self.db, row["episode_id"], {"accompanying": "no"},
                                       expected_version=row["version"], actor=self.actor)
        self.assertEqual(self.preview()["review"], plan["review"])
        self.assertTrue(self.apply(plan)["ok"])

    def test_an_unassigned_visit_under_way_is_not_offered(self):
        self.assign(self.a)
        self.save(self.a, EAST)
        vid = self.visit(self.a, "10:00", staff=False, minutes=15)
        self.assertEqual([row["visit_id"] for row in self.request()["unassigned"]], [vid])
        self.progress(vid, "departed")
        self.assertEqual(self.request()["unassigned"], [])
        with self.assertRaises(store.Conflict):
            self.preview(unassigned_ids=[vid])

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

    def test_a_visit_completed_today_does_not_hide_the_next_one_but_rules_out_a_second_today(self):
        self.save(self.a, EAST)
        self.assign(self.a)
        rx = self.rx(self.a, days=7)
        done = self.visit(self.a, "09:00", minutes=20)
        self.assertEqual(self.request()["items"][0]["reason"], "scheduled")
        visits.update(self.db, self.registry, done, {"status": "done"}, expected_version=1, actor=self.actor)
        item = self.request()["items"][0]
        self.assertIsNone(item["reason"])
        self.assertGreater(item["day"], DAY)
        self.assertEqual(self.preview(date=item["day"], patient_ids=[self.a])["placed"], 1)
        # The preferred lead points at today, which already has its visit.
        supply.adjust(self.db, {"patient_id": self.a, "kind": "runout", "adjusted_on": "2026-12-23",
                                "reason": "合成補正", "basis_prescription_id": rx["prescription_id"]},
                      actor=self.actor, registry=self.registry)
        self.assertEqual(self.request()["items"][0]["day"], "2026-12-22")
        with self.assertRaises(store.Conflict):
            self.preview(patient_ids=[self.a])
        self.assertEqual(self.preview(date="2026-12-22", patient_ids=[self.a])["placed"], 1)
        visits.create(self.db, self.registry, {"visit_date": "2026-12-22", "kind": "pharmacy.home_visit",
                                               "patient_id": self.a}, actor=self.actor)
        self.assertEqual(self.request()["items"][0]["reason"], "scheduled")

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
