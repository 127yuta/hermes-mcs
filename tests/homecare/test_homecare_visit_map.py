"""訪問地図・端末内ルートの契約を一時台帳と完全合成の道路だけで検査する。"""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import homecare_absences
import homecare_api
import homecare_catalog
import homecare_checks
import homecare_facilities as facilities
import homecare_links as links
import homecare_local_route
import homecare_locations as locations
import homecare_proposals as proposals
import homecare_records as records
import homecare_roads as roads
import homecare_route as route
import homecare_schedule as schedule
import homecare_store
import homecare_team as team
import homecare_visit_map as visit_map
import homecare_visits as visits

DAY = "2026-12-21"
BASE = [135.0, 34.0]
EAST = [135.01, 34.0]
NORTH = [135.01, 34.01]
BRANCH = [135.0, 34.01]


def synthetic_region():
    return {"schema": "mcs-visit-region/1", "edition": "test-1", "attribution": "合成道路",
            "nodes": [BASE, EAST, NORTH, BRANCH],
            "edges": [[0, 1, 300, 1000], [1, 2, 420, 1200], [2, 0, 600, 1600]],
            "addresses": [["合成住所1", EAST], ["合成住所2", NORTH], ["合成住所2", BRANCH]]}


class VisitMapCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.registry = homecare_catalog.registry(["pharmacy"])
        self.db = homecare_store.connect(self.root / "test.db", self.registry.modules)
        self.addCleanup(self.db.close)
        self.actor = records.create(self.db, "staff", {"name": "合成 担当", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=self.registry)["staff_id"]
        self.clerk = records.create(self.db, "staff", {"name": "合成 事務", "qualifications": ["core.clerk"]},
                                    actor=self.actor, registry=self.registry)["staff_id"]
        self.a, self.b = [records.create(self.db, "patient", {"name": f"合成 <患者> {n}", "address": f"合成住所{n}",
                                                               "phone": "000"}, actor=self.actor,
                                               registry=self.registry)["patient_id"] for n in (1, 2)]
        links.link(self.db, self.a, 11, actor=self.actor)
        links.link(self.db, self.b, 12, actor=self.actor)
        self.path = self.root / "route.json"
        self.region_file = self.root / "visit-region.json"
        self.region_file.write_text(json.dumps(synthetic_region()), encoding="utf-8")
        self.region_file.chmod(0o600)
        self.digest = hashlib.sha256(self.region_file.read_bytes()).hexdigest()
        self.settings = self.configure({"mode": "local", "origin": BASE, "region_sha256": self.digest})

    def configure(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.path.chmod(0o600)
        return route.RouteSettings(self.path)

    def call(self, op="route.map", *, actor=None, allowed=None, **params):
        body = {"actor": self.actor if actor is None else actor, "date": DAY, **params}
        return homecare_api.write(self.db, op, body, registry=self.registry, allowed=allowed,
                                  route_settings=self.settings)

    def visit(self, pid, start=None, staff=True, minutes=None):
        data = {"visit_date": DAY, "kind": "pharmacy.home_visit", "patient_id": pid}
        if minutes is not None:
            data["planned_minutes"] = minutes
        if start:
            data["start_time"] = start
        if staff:
            data["staff_id"] = self.actor
        return visits.create(self.db, self.registry, data, actor=self.actor)["visit_id"]

    def plan(self, **options):
        return self.call("route.plan", staff=self.actor, options=options)

    def save(self, pid, point, *, purpose="entrance", walk=0):
        target = f"p-{pid}"
        before = self.call("route.location", target=target, population="patients")
        return self.call("route.location.save", target=target, population="patients", position=point,
                         purpose=purpose, walk_minutes=walk, confirmed=True, expected_version=before["version"])

    def facility(self, *patients):
        fid = facilities.create_facility(self.db, {"name": "合成施設", "address": "合成施設住所"},
                                         actor=self.actor)["facility_id"]
        for pid in patients:
            facilities.start_residency(self.db, {"patient_id": pid, "facility_id": fid, "started_on": DAY},
                                       actor=self.actor)
        target = f"f-{fid}"
        detail = self.call("route.location", target=target, population="patients")
        self.call("route.location.save", target=target, population="patients", purpose="entrance", position=EAST,
                  confirmed=True, expected_version=detail["version"])
        return fid

    def person(self, name, point):
        pid = records.create(self.db, "patient", {"name": name, "address": "合成住所9", "phone": "000"},
                             actor=self.actor, registry=self.registry)["patient_id"]
        self.save(pid, point)
        return pid

    def residence(self, *patients, point=EAST):
        """Everyone lives at one confirmed facility on the day."""
        fid = facilities.create_facility(self.db, {"name": "合成施設", "address": "合成施設住所"},
                                         actor=self.actor)["facility_id"]
        for pid in patients:
            facilities.start_residency(self.db, {"patient_id": pid, "facility_id": fid, "started_on": DAY},
                                       actor=self.actor)
        target = {"target": f"f-{fid}", "population": "patients"}
        self.call("route.location.save", **target, purpose="entrance", position=point, confirmed=True,
                  expected_version=self.call("route.location", **target)["version"])
        return fid

    def errand(self, pid, kind="pharmacy.task.bereavement", day=DAY, start=None):
        """A collection after a death has no routable home; other errands do."""
        return visits.create(self.db, self.registry, {"patient_id": pid, "kind": kind, "visit_date": day,
                             "start_time": start, "staff_id": self.actor, "planned_minutes": 15},
                             actor=self.actor)["visit_id"]


class VisitMapTest(VisitMapCase):
    def test_return_display_is_a_usable_deadline_even_with_fractional_minutes(self):
        self.visit(self.a, minutes=15)
        self.save(self.a, EAST)
        # The last two edges take 17 minutes plus a fraction. Start at 09:00 and
        # spend 5 minutes driving out and 15 at the visit.
        for extra, shown in ((1, "09:38"), (59, "09:38"), (0, "09:37")):
            with self.subTest(extra=extra):
                region = synthetic_region()
                region["edges"][2][2] += extra
                self.region_file.write_text(json.dumps(region), encoding="utf-8")
                digest = hashlib.sha256(self.region_file.read_bytes()).hexdigest()
                self.settings = self.configure({"mode": "local", "origin": BASE, "region_sha256": digest})
                result = self.plan(depart_time="09:00")
                self.assertEqual(result["totals"]["elapsed_seconds"], 37 * 60 + extra)
                self.assertEqual(result["return_at"], shown)
                self.assertEqual(result["legs"][-1]["arrival"], shown)
                self.assertTrue(self.plan(depart_time="09:00", return_by=shown)["ready"])
                if extra:
                    self.assertFalse(self.plan(depart_time="09:00", return_by="09:37")["ready"])

    def test_directed_legs_service_walk_wait_return_and_audit(self):
        a = self.visit(self.a, "09:40", minutes=25)
        b = self.visit(self.b)
        self.save(self.a, EAST, purpose="parking", walk=5)
        self.save(self.b, NORTH)
        with patch.object(socket, "getaddrinfo", side_effect=AssertionError), \
                patch.object(socket, "create_connection", side_effect=AssertionError):
            initial = self.plan()
            result = self.plan(order=[a, b], version=initial["version"])
        self.assertTrue(result["ready"])
        self.assertEqual([s["visit_id"] for s in result["stops"]], [a, b])
        self.assertEqual([s["arrival"] for s in result["stops"]], ["09:25", "10:02"])
        self.assertEqual(result["return_at"], "11:12")
        self.assertEqual(result["totals"], dict(travel_seconds=1320, distance_m=3800, walk_seconds=600,
                                                service_seconds=5100, elapsed_seconds=7920, wait_seconds=900,
                                                blocked_seconds=0, break_seconds=0))
        self.assertEqual([leg["to"] for leg in result["legs"]], [a, b, "office"])
        self.assertEqual(result["legs"][-1]["line"], [tuple(NORTH), tuple(BASE)])
        self.assertTrue(result["stops"][-1]["estimated"])
        self.assertFalse(result["stops"][0]["estimated"])
        self.assertIsNone(visits.visit(self.db, b)["start_time"])
        audit = str([tuple(r) for r in self.db.execute("SELECT * FROM audit_events WHERE kind='route.plan'")])
        self.assertNotIn("合成", audit)
        self.assertNotIn("135.01", audit)

    def test_communicated_time_is_exact_until_the_appointment_moves(self):
        vid = self.visit(self.a, "09:40")
        self.save(self.a, EAST)

        def change(version, **values):
            return visits.update(self.db, self.registry, vid, values, actor=self.actor, expected_version=version)

        self.assertEqual(self.plan()["stops"][0]["arrival"], "09:25")
        change(1, time_confirmed=True)
        self.assertEqual(change(2, note="合成")["time_confirmed"], 1)
        plan = self.plan()
        self.assertTrue(plan["stops"][0]["time_confirmed"])
        self.assertEqual(plan["stops"][0]["arrival"], "09:40")
        self.assertEqual(self.plan(depart_time="09:36")["excluded"][0]["reason"], "window")
        self.assertEqual(change(3, start_time="09:45")["time_confirmed"], 0)
        with self.assertRaises(records.InvalidFields):
            change(4, start_time=None, time_confirmed=True)
        with self.assertRaises(records.InvalidFields):
            change(4, time_confirmed="false")

    def test_scoped_staff_membership_and_recalculation(self):
        a = self.visit(self.a)
        self.visit(self.b)
        self.visit(self.a, staff=False)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        self.assertEqual(self.call(staff="none")["items"][0]["visits"], 1)
        self.assertEqual(self.call(staff=self.actor)["items"][0]["visits"], 1)
        plan = self.call("route.plan", staff=self.actor, allowed={11})
        self.assertEqual([s["visit_id"] for s in plan["stops"]], [a])
        self.assertNotIn("合成 <患者> 2", str(plan))
        self.assertEqual(plan["targets"], 1)
        for staff in (None, True, -1):
            with self.assertRaises(ValueError):
                self.call("route.plan", staff=staff)
        with self.assertRaisesRegex(ValueError, "not_qualified"):
            self.call("route.plan", actor=self.clerk, staff=self.actor)
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            self.plan(version=plan["version"], order=[a])

    def test_absent_disconnected_and_unconfirmed_each_count_once(self):
        a, b = self.visit(self.a), self.visit(self.b)
        self.save(self.a, BRANCH)
        result = self.plan()
        self.assertEqual({r["visit_id"]: r["reason"] for r in result["excluded"]}, {a: "unreachable", b: "missing"})
        self.assertFalse(result["ready"])
        self.assertIsNone(result["return_at"])
        self.assertEqual(result["legs"], [])
        homecare_absences.create(self.db, {"patient_id": self.a, "started_on": DAY, "kind": "hospital"},
                                 actor=self.actor)
        self.save(self.b, [135.1, 34.1])
        plan = self.plan()
        self.assertEqual({r["visit_id"]: r["reason"] for r in plan["excluded"]}, {a: "absent", b: "unconnected"})
        self.assertEqual(self.call()["items"][0]["absent"], 1)

    def test_manual_order_travel_must_match_all_legs_and_current_revision(self):
        self.settings = None
        a, b = self.visit(self.a), self.visit(self.b)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        with self.assertRaisesRegex(ValueError, "route_unavailable"):
            self.plan()
        initial = self.plan(mode="manual")
        self.assertFalse(initial["stops"])
        self.assertEqual(len(initial["choices"]), 2)
        self.assertEqual({r["reason"] for r in initial["excluded"]}, {"travel_required"})
        params = dict(mode="manual", version=initial["version"], order=[b, a], travel_minutes=[8, 15, 17])
        for invalid in ({"order": [a, a]}, {"order": [b]}, {"order": [b, 999]}, {"mode": "roads"},
                        {"travel_minutes": [3, 4]}, {"travel_minutes": [False, 10, 3]}, {"duration": 100}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.plan(**{**params, **invalid})
        plan = self.plan(**params)
        self.assertEqual(plan["return_at"], "11:40")
        self.assertEqual([s["visit_id"] for s in plan["stops"]], [b, a])
        self.assertTrue(all(leg["line"] is None for leg in plan["legs"]))
        self.assertIsNone(plan["totals"]["distance_m"])
        short = self.plan(**params, return_by="11:30")
        self.assertFalse(short["stops"])
        self.assertEqual(len(short["excluded"]), 2)
        self.assertIsNone(short["return_at"])
        # A long final leg does not describe the way home from the first stop.
        # Keep the actual failure, even if that invented leg would finish too late.
        late = self.plan(**{**params, "travel_minutes": [8, 15, 720]}, return_by="11:30")
        self.assertEqual({r["visit_id"]: r["reason"] for r in late["excluded"]},
                         {b: "missing_return", a: "return_limit"})
        self.assertFalse(late["ready"])
        self.assertEqual((late["stops"], late["legs"], late["return_at"]), ([], [], None))
        self.save(self.a, NORTH)
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            self.plan(**params)

    def test_drawing_and_plan_must_cover_the_same_points(self):
        self.visit(self.a)
        self.save(self.a, EAST)
        shown = self.call(staff=self.actor)["map_version"]
        self.assertTrue(self.plan(map_version=shown)["ready"])
        self.save(self.a, NORTH)
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            self.plan(map_version=shown)

    def test_regional_overview_shows_both_edges_without_changing_the_route(self):
        # A west-to-east source must not hide all the roads at the other end of the map.
        nodes = [[135 + i / 1000, 34] for i in range(101)]
        region = roads.Region(dict(synthetic_region(), nodes=nodes,
                                   edges=[[i, i + 1, 10, 100] for i in range(100)]), "synthetic")
        with patch.object(roads, "MAX_DRAW", 9):
            lines, partial = region.drawing([nodes[0], nodes[-1]])
            self.assertTrue(partial)
            self.assertEqual(len(lines), 9)
            self.assertTrue(any(p[0] < 135.035 for p, _ in lines))
            self.assertTrue(any(p[0] > 135.065 for p, _ in lines))
        costs, _ = region.paths(0, {100}, float("inf"))
        self.assertEqual(costs[100], (1000, 10000))

    def test_break_office_return_work_limits_and_held_visits(self):
        a, b = self.visit(self.a), self.visit(self.b)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        rest = dict(break_start="10:30", break_end="11:00", lunch_return=True)
        plan = self.plan(**rest)
        self.assertEqual([leg["to"] for leg in plan["legs"]], [a, "lunch", b, "office"])
        self.assertEqual(plan["return_at"], "12:22")
        self.assertEqual(plan["totals"]["break_seconds"], 1800)
        self.assertEqual(plan["totals"]["wait_seconds"], 480)
        held = self.plan(order=[b, a], hold=[a], version=plan["version"])
        self.assertEqual([s["id"] for s in held["stops"]], [b])
        self.assertFalse(held["ready"])
        self.assertEqual(held["excluded"][0]["reason"], "held")
        late = self.plan(depart_time="17:00")
        self.assertEqual({r["reason"] for r in late["excluded"]}, {"return_limit"})
        for invalid in ({"depart_time": "08:59"}, {"return_by": "18:30"}, {"break_start": "10:00"},
                        {"break_start": "11:00", "break_end": "10:00"}, {"order": [a, b]}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.plan(**invalid)

    def test_commitments_preferences_and_working_day(self):
        self.visit(self.a)
        self.save(self.a, EAST)
        schedule.create(self.db, self.registry, {"staff_id": self.actor, "title": "合成", "event_date": DAY,
                        "kind": sorted(self.registry.unavailable_events)[0], "start_time": "09:30", "end_time": "10:00"},
                        actor=self.actor)
        plan = self.plan()
        self.assertEqual(plan["stops"][0]["arrival"], "10:05")
        self.assertEqual(plan["totals"]["blocked_seconds"], 1800)
        self.assertEqual(plan["totals"]["wait_seconds"], 1800)
        self.db.execute("INSERT INTO patient_preferences(patient_id,preferred_start,preferred_end) VALUES(?,?,?)",
                        (self.a, "14:00", "14:30"))
        self.assertEqual(self.plan()["excluded"][0]["reason"], "availability")
        self.db.execute("INSERT INTO staff_availability(staff_id,weekdays,start_time,end_time,daily_target) "
                        "VALUES(?,'1,2','08:00','16:00',5)", (self.actor,))
        self.assertEqual(self.plan()["excluded"][0]["reason"], "outside_work")

    def test_last_return_before_lunch_is_the_actual_return_even_if_afternoon_is_impossible(self):
        self.visit(self.a, "09:10", minutes=30)
        other = self.visit(self.b, "10:00", minutes=45)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        plan = self.plan(break_start="10:30", break_end="11:00", lunch_return=True)
        self.assertEqual(plan["unscheduled"], [other])
        self.assertEqual(plan["return_at"], "09:52")
        self.assertEqual(plan["legs"][-1]["to"], "office")
        self.assertEqual(plan["totals"]["elapsed_seconds"], 52 * 60)
        self.assertEqual(plan["totals"]["break_seconds"], 0)

    def test_provisional_break_overlap_does_not_discard_the_final_morning_route(self):
        morning = self.visit(self.a, "09:20", minutes=30)
        held = self.visit(self.b, "12:00", minutes=30)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        afternoon = []
        for start in ("13:00", "13:30"):
            pid = records.create(self.db, "patient", {"name": "合成 " + start, "address": "合成住所", "phone": "000"},
                                 actor=self.actor, registry=self.registry)["patient_id"]
            afternoon.append(self.visit(pid, start, minutes=30))
            self.save(pid, NORTH)
        # Travel to NORTH takes 20 minutes. Reserving the missed 13:00 slot
        # in the second pass makes the provisional 13:30 stop impossible too.
        self.settings.region.outgoing[1] = [(2, 900, 1200)]
        plan = self.plan(hold=[held], version=self.plan()["version"], break_start="12:00", break_end="13:00",
                         lunch_return=True)
        self.assertEqual([s["id"] for s in plan["stops"]], [morning])
        self.assertEqual(set(plan["unscheduled"]), {held, *afternoon})
        self.assertEqual(plan["totals"]["break_seconds"], 0)
        self.assertEqual(plan["legs"][-1]["to"], "office")

    def test_excluded_bookings_remain_busy_during_travel_and_service(self):
        a = self.visit(self.a, "09:20", minutes=30)
        b = self.visit(self.b, minutes=40)
        self.save(self.b, NORTH)

        def check(plan, reason):
            self.assertEqual([s["id"] for s in plan["stops"]], [b])
            self.assertEqual(plan["legs"][0]["departure"], "09:50")
            self.assertEqual(plan["totals"]["blocked_seconds"], 1800)
            self.assertEqual([(r["visit_id"], r["reason"]) for r in plan["excluded"]], [(a, reason)])

        check(self.plan(), "missing")
        self.save(self.a, BRANCH)
        check(self.plan(), "unreachable")
        self.save(self.a, EAST)
        check(self.plan(hold=[a], version=self.plan()["version"]), "held")
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.plan(hold=[a], version=self.plan()["version"], break_start="09:25", break_end="09:40")
        self.db.execute("INSERT INTO patient_preferences(patient_id,preferred_start) VALUES(?,?)", (self.a, "14:00"))
        check(self.plan(), "window")

    def test_a_home_address_match_never_places_a_resident(self):
        self.db.execute("INSERT INTO patient_locations(patient_id,address_sha256,lon,lat,located_at) VALUES(?,?,?,?,1)",
                        (self.a, locations.address_digest("合成住所1"), *EAST))
        args = dict(staff=self.actor, day=DAY, kind="pharmacy.home_visit", patient_ids=[self.a])
        at_home = self.call("visit-proposal.preview", **args)["proposal"]
        self.assertEqual([item["patient_id"] for item in at_home["items"]], [self.a])
        fid = facilities.create_facility(self.db, {"name": "合成施設", "address": ""}, actor=self.actor)["facility_id"]
        facilities.start_residency(self.db, {"patient_id": self.a, "facility_id": fid, "started_on": DAY},
                                   actor=self.actor)
        current = self.call("visit-proposal.preview", **args)["proposal"]
        self.assertEqual(current["items"], [])
        self.assertEqual(current["unplaceable"][0]["reasons"][0]["code"], "no_location")
        with self.assertRaises(homecare_store.Conflict):
            proposals.confirm(self.db, self.registry, at_home, actor=self.actor)

    def test_duration_must_fit_both_shift_and_preference_until_the_last_minute(self):
        self.db.execute("INSERT INTO patient_preferences(patient_id,preferred_end) VALUES(?,?)", (self.a, "18:00"))
        vid = self.visit(self.a, "17:35", minutes=25)
        row = visits.visit(self.db, vid)

        def check(minutes):
            warnings = schedule.planned_visit_warnings(self.db, self.registry, dict(row, planned_minutes=minutes))
            return {w["code"] for w in warnings}

        self.assertEqual(check(25), set())
        self.assertEqual(check(26), {"outside_working_hours", "after_preferred_hours"})

    def test_day_comparison_counts_actuals_and_travel_without_returning_private_visits(self):
        self.call("staff-event.create", values={"staff_id": self.clerk, "event_date": DAY,
                  "kind": "core.leave", "all_day": True, "title": "合成休暇"})
        self.call("meeting.create", patient=self.a, values={"kind": "core.care_team_meeting", "meeting_date": DAY,
                  "staff_ids": [self.actor], "start_time": "11:00", "end_time": "11:45", "travel_before": 10, "travel_after": 20})
        visits.create(self.db, self.registry, {"staff_id": self.actor, "patient_id": self.a,
                      "visit_date": "2026-12-20", "kind": "pharmacy.home_visit", "status": "done",
                      "actual_start_time": "23:40", "actual_end_time": "09:15", "actual_end_next_day": True}, actor=self.actor)
        visits.update(self.db, self.registry, self.visit(self.a, "11:00"), {"status": "done", "actual_start_time": "09:45",
                      "actual_end_time": "10:20"}, actor=self.actor, expected_version=1)
        self.visit(self.b, "14:15", minutes=45)

        def read(**params):
            return homecare_api.read(self.db, "free-slots", dict(day=DAY, minutes="5", **params),
                                     registry=self.registry, allowed=set())

        standard = read()["slots"]["staff"]
        self.assertNotIn(self.clerk, standard)
        self.assertEqual(standard[self.actor][0]["start"], "09:00")
        reply = read(compare="1")
        self.assertTrue(reply["compare"])
        staff = reply["slots"]["staff"]
        self.assertEqual(staff[self.clerk], [])
        self.assertEqual([(w["start"], w["end"]) for w in staff[self.actor]],
                         [("09:15", "09:45"), ("10:20", "10:50"), ("12:05", "14:15"), ("15:00", "18:00")])
        for window in staff[self.actor]:
            self.assertEqual(set(window), {"date", "start", "end", "minutes"})
        self.assertNotIn("合成", str(reply))
        self.assertEqual(reply["days"], 1)
        week = read(compare="1", days="7")
        self.assertEqual(week["days"], 7)
        self.assertNotIn("合成", str(week))
        for person, windows in week["slots"]["staff"].items():
            self.assertEqual([w for w in windows if w["date"] == DAY], staff[person])
            self.assertEqual([w["date"] for w in windows if w["date"] != DAY],
                             ["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"])
            for window in windows:
                self.assertEqual(set(window), {"date", "start", "end", "minutes"})
        for days in ("", "0", "-1", "2", "08", "999", "week"):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                read(compare="1", days=days)
        with self.assertRaisesRegex(ValueError, "bad_request"):
            homecare_api.read(self.db, "free-slots", dict(day="9999-12-26", minutes="5", compare="1", days="7"),
                              registry=self.registry, allowed=set())
        with self.assertRaisesRegex(ValueError, "bad_request"):
            read(compare="1", kind="pharmacy.home_visit")

    def test_timed_facility_stop_occupies_the_sum_of_visits_in_all_planners(self):
        fid = facilities.create_facility(self.db, {"name": "合成施設", "address": "合成施設住所"},
                                         actor=self.actor)["facility_id"]
        members = {}
        for pid, minutes in ((self.a, 15), (self.b, 35)):
            facilities.start_residency(self.db, {"patient_id": pid, "facility_id": fid, "started_on": DAY},
                                       actor=self.actor)
            members[pid] = self.visit(pid, "09:00", minutes=minutes)
        target = f"f-{fid}"
        self.call("route.location.save", target=target, purpose="entrance", position=EAST, confirmed=True,
                  expected_version=self.call("route.location", target=target)["version"])
        self.assertEqual(self.plan()["stops"][0]["service_seconds"], 50 * 60)
        slots = schedule.free_slots(self.db, self.registry, DAY, 15)["staff"][self.actor]
        self.assertEqual(slots[0]["start"], "09:50")
        moving = homecare_api.read(self.db, "visit-move-slots", {"id": str(members[self.a])},
                                    registry=self.registry, allowed={11})
        self.assertEqual(moving["slots"]["staff"][self.actor][0]["start"], "09:35")
        self.assertEqual(moving["slots"]["minutes"], 15)

        def warnings():
            preview = homecare_api.read(self.db, "visit-move-preview", {"id": str(members[self.a])},
                                        registry=self.registry, allowed={11})
            return [row["code"] for row in preview["warnings"]]

        self.assertNotIn("staff_visit_overlap", warnings())
        findings = []
        homecare_checks._staff_overlaps(findings, homecare_checks._load(self.db, DAY, DAY), schedule.VisitRules(self.db))
        self.assertFalse(findings)
        self.visit(self.b, "09:49", minutes=15)
        self.assertIn("staff_visit_overlap", warnings())
        homecare_checks._staff_overlaps(findings, homecare_checks._load(self.db, DAY, DAY), schedule.VisitRules(self.db))
        self.assertEqual(len(findings), 1)
        self.assertEqual(len(findings[0]["visits"]), 3)

    def test_round_blocks_late_proposals_events_and_meeting_travel_even_in_a_limited_view(self):
        fid = facilities.create_facility(self.db, {"name": "合成巡回", "address": "合成施設住所"},
                                         actor=self.actor)["facility_id"]
        for pid in (self.a, self.b):
            facilities.start_residency(self.db, {"patient_id": pid, "facility_id": fid, "started_on": DAY},
                                       actor=self.actor)
        patient = records.create(self.db, "patient", {"name": "合成臨時", "address": "合成住所3", "phone": "000"},
                                 actor=self.actor, registry=self.registry)["patient_id"]
        self.save(patient, NORTH)
        kind = "pharmacy.home_visit"

        def propose():
            return proposals.propose(self.db, self.registry, DAY, [patient], self.actor, kind,
                                     depart_time="10:00", minutes=30)

        stale = propose()
        self.assertLess(stale["items"][0]["start_time"], "11:00")
        event = {"staff_id": self.actor, "event_date": DAY, "kind": "core.meeting", "title": "合成会議",
                 "start_time": "10:15", "end_time": "10:45"}
        self.call("staff-event.create", values=event)
        self.call("meeting.create", patient=self.a, values={"kind": "core.care_team_meeting", "meeting_date": DAY,
                  "staff_ids": [self.actor], "start_time": "11:00", "end_time": "11:15", "travel_before": 10})
        made = self.call("round.create", values={"facility_id": fid, "staff_id": self.actor, "round_date": DAY,
                         "start_time": "09:00", "kind": kind, "patient_ids": [self.a, self.b]})
        self.assertEqual({w["code"] for w in made["warnings"]}, {"staff_unavailable", "staff_meeting_overlap"})
        group = made["record"]["visits"]
        vids = [v["visit_id"] for v in group]
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, DAY), [(540, 660)])
        self.assertEqual(propose()["items"][0]["start_time"], "11:15")
        with self.assertRaises(homecare_store.Conflict):
            proposals.confirm(self.db, self.registry, stale, actor=self.actor)
        answer = self.call("staff-event.create", values=event, allowed={12})
        self.assertEqual([w["visit_id"] for w in answer["warnings"]], [vids[1]])
        self.assertNotIn("合成 <患者> 1", str(answer))
        answer = self.call("staff-event.create", values=event | {"start_time": "11:00", "end_time": "12:00"})
        self.assertFalse(answer["warnings"])
        for scope in (None, {self.b}):
            report = homecare_checks.run(self.db, self.registry, DAY, DAY, patient_ids=scope)
            for rule in ("staff_event_overlap", "staff_meeting_overlap"):
                finding, = [f for f in report["findings"] if f["rule"] == rule]
                self.assertEqual(finding["visits"], vids if scope is None else [vids[1]])
                self.assertEqual(finding["detail"]["visit_id"], finding["visits"][0])
                self.assertEqual(finding["hidden"], int(scope is not None))
                self.assertEqual(finding["detail"]["stop_window"], [540, 660])
                if rule == "staff_meeting_overlap":
                    self.assertEqual(finding["detail"]["travel"], [[10, 0]])
                    self.assertEqual(finding["detail"]["times"], [["11:00", "11:15"]])
                else:
                    self.assertEqual(finding["detail"]["times"], [["10:15", "10:45"]] * 2)
        self.assertTrue(schedule.event_warnings(self.db, self.registry, group[0]))
        shorter = dict(group[0], planned_minutes=15)
        self.assertFalse(schedule.event_warnings(self.db, self.registry, shorter))
        visits.update(self.db, self.registry, vids[1], {"status": "cancelled"}, actor=self.actor, expected_version=1)
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, DAY), [(540, 600)])
        self.assertFalse(schedule.event_warnings(self.db, self.registry, group[0]))
        self.assertFalse(self.call("staff-event.create", values=event)["warnings"])

    def test_overnight_round_warns_in_both_orders_using_the_whole_stop_and_only_visible_names(self):
        fid = facilities.create_facility(self.db, {"name": "合成巡回", "address": "合成施設住所"},
                                         actor=self.actor)["facility_id"]
        for pid in (self.a, self.b):
            facilities.start_residency(self.db, {"patient_id": pid, "facility_id": fid, "started_on": DAY},
                                       actor=self.actor)
        tomorrow = "2026-12-22"
        event = {"staff_id": self.actor, "event_date": tomorrow, "kind": "core.meeting", "title": "合成会議",
                 "start_time": "00:45", "end_time": "01:10"}
        self.call("staff-event.create", values=event)
        self.call("visit.create", values={"kind": "pharmacy.home_visit", "patient_id": self.a,
                                           "visit_date": tomorrow, "start_time": "00:40", "staff_id": self.actor})
        self.call("meeting.create", patient=self.a, values={"kind": "core.care_team_meeting", "meeting_date": tomorrow,
                  "staff_ids": [self.actor], "start_time": "01:05", "end_time": "01:20", "travel_before": 10})
        made = self.call("round.create", values={"facility_id": fid, "staff_id": self.actor, "round_date": DAY,
                         "start_time": "23:00", "kind": "pharmacy.home_visit", "patient_ids": [self.a, self.b]})
        by_code = {w["code"]: w for w in made["warnings"]}
        self.assertEqual(set(by_code), {"staff_unavailable", "staff_visit_overlap", "staff_meeting_overlap"})
        self.assertEqual(by_code["staff_unavailable"]["event_date"], tomorrow)
        warnings = self.call("staff-event.create", values=event, allowed={12})["warnings"]
        self.assertEqual([(w["visit_date"], w["start_time"], w["title"]) for w in warnings], [(DAY, "23:00", "合成 <患者> 2")])
        self.assertNotIn("合成 <患者> 1", str(warnings))
        touching = event | {"start_time": "01:00"}
        self.assertFalse(self.call("staff-event.create", values=touching, allowed={12})["warnings"])
        self.visit(self.b)  # Yesterday's untimed visit is not carried forward.
        leave = dict(staff_id=self.actor, event_date=tomorrow, kind="core.leave", title="合成休暇", all_day=True)
        self.assertEqual(self.call("staff-event.create", values=leave, allowed={12})["warnings"], warnings)

    def test_staff_event_warning_replay_rechecks_every_patient_after_unlink(self):
        for patient in (self.a, self.b):
            self.visit(patient, "09:45", minutes=20)
        event = {"staff_id": self.actor, "event_date": DAY, "kind": "core.meeting", "title": "合成会議",
                 "start_time": "10:00", "end_time": "10:30"}

        def save():
            return self.call("staff-event.create", values=event, allowed={11}, request_key="synthetic-staff-event-01")

        saved = save()
        self.assertEqual(len(saved["warnings"]), 1)
        self.assertEqual(save(), saved)
        links.unlink(self.db, self.a, 11, actor=self.actor)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            save()
        self.assertEqual(self.db.execute("SELECT count(*) FROM staff_events").fetchone()[0], 1)
        self.assertFalse(self.call("staff-event.update", id=saved["record"]["event_id"], expected_version=1,
                                   values={"title": "合成変更"}, allowed={11})["warnings"])

    def test_facility_visit_minutes_are_counted_per_visit_and_drive_only_once(self):
        fid = facilities.create_facility(self.db, {"name": "合成施設", "address": "合成施設住所"},
                                         actor=self.actor)["facility_id"]
        for patient in (self.a, self.b):
            facilities.start_residency(self.db, {"patient_id": patient, "facility_id": fid, "started_on": DAY},
                                       actor=self.actor)
            self.visit(patient, minutes=15)
        target = f"f-{fid}"
        detail = self.call("route.location", target=target)
        self.call("route.location.save", target=target, purpose="entrance", position=NORTH,
                  confirmed=True, expected_version=detail["version"])
        plan = self.plan()
        self.assertEqual(len(plan["stops"]), 1)
        self.assertEqual(plan["stops"][0]["visits"], 2)
        self.assertEqual(plan["stops"][0]["patient_name"], "合成施設")
        self.assertIsNone(plan["stops"][0]["patient_id"])
        self.assertEqual(plan["return_at"], "09:52")
        limited = self.call("route.plan", staff=self.actor, allowed={11})
        self.assertEqual(limited["stops"][0]["patient_id"], self.a)
        self.assertEqual(limited["return_at"], "09:37")

    def shared_stops(self, *conditions):
        """A round and separate visits for the same two residents, each condition on its own day."""
        fid = self.facility(self.a, self.b)
        day = 21
        for rounded in (True, False):
            for condition in conditions:
                date = f"2026-12-{day}"
                day += 1
                common = {"staff_id": self.actor, "start_time": "10:00", "kind": "pharmacy.home_visit"}
                if rounded:
                    rows = self.call("round.create", values={**common, "facility_id": fid, "round_date": date,
                                     "patient_ids": [self.a, self.b]})["record"]["visits"]
                else:
                    rows = [visits.create(self.db, self.registry, {**common, "patient_id": pid, "visit_date": date},
                                          actor=self.actor) for pid in (self.a, self.b)]
                yield condition, date, *(row["visit_id"] for row in rows)

    def test_rest_of_a_shared_stop_stays_when_a_resident_is_absent_or_out_of_scope(self):
        self.db.execute("INSERT INTO patient_preferences(patient_id,preferred_end) VALUES(?,?)", (self.b, "11:00"))
        for condition, date, a, b in self.shared_stops("scope", "absent"):
            with self.subTest(date=date):
                if condition == "scope":
                    # The other booking lengthens the stop without identifying its patient.
                    plan = self.call("route.plan", staff=self.actor, date=date, allowed={11})
                    self.assertEqual((plan["targets"], plan["excluded"]), (1, []))
                    self.assertNotIn("合成 <患者> 2", str(plan))
                    stay = a
                else:
                    homecare_absences.create(self.db, {"patient_id": self.a, "started_on": date, "ended_on": date,
                                                       "kind": "hospital"}, actor=self.actor)
                    plan = self.call("route.plan", staff=self.actor, date=date)
                    self.assertEqual([(r["visit_id"], r["reason"]) for r in plan["excluded"]], [(a, "absent")])
                    stay = b
                stop, = plan["stops"]
                self.assertEqual((stop["visit_ids"], stop["visits"]), ([stay], 1))
                minutes = 60 if condition == "absent" else 120
                self.assertEqual((stop["arrival"], stop["finish"]), ("09:45", "10:45" if minutes == 60 else "11:45"))
                self.assertEqual(stop["service_seconds"], minutes * 60)
                self.assertEqual(plan["totals"]["blocked_seconds"], 0)

    def test_shared_stop_is_an_estimate_when_a_hidden_booking_has_no_duration(self):
        self.facility(self.a, self.b)
        self.visit(self.a, "10:00", minutes=15)
        hidden = self.visit(self.b, "10:00")
        for minutes, seconds in ((None, 75 * 60), (30, 45 * 60)):
            if minutes:
                visits.update(self.db, self.registry, hidden, {"planned_minutes": minutes}, actor=self.actor,
                              expected_version=1)
            stop, = self.call("route.plan", staff=self.actor, allowed={11})["stops"]
            self.assertEqual((stop["service_seconds"], stop["estimated"]), (seconds, minutes is None))

    def test_completed_resident_joins_the_stop_only_near_its_booked_time(self):
        for start, date, a, b in self.shared_stops("10:15", "09:00"):
            with self.subTest(date=date):
                end = start[:-2] + str(int(start[-2:]) + 10)
                visits.update(self.db, self.registry, a, {"status": "done", "actual_start_time": start,
                                                          "actual_end_time": end}, actor=self.actor, expected_version=1)
                plan = self.call("route.plan", staff=self.actor, date=date)
                stop, = plan["stops"]
                self.assertEqual(stop["visit_ids"], [b])
                near = start == "10:15"
                self.assertEqual(stop["service_seconds"], 4200 if near else 3600)
                self.assertEqual(plan["totals"]["blocked_seconds"], 0 if near else 600)

    def test_residents_completed_together_take_their_shared_time_once(self):
        c = records.create(self.db, "patient", {"name": "合成 <患者> 3", "phone": "000"}, actor=self.actor,
                           registry=self.registry)["patient_id"]
        self.facility(self.a, self.b, c)
        for pid, start, end in ((self.a, "10:00", "10:30"), (self.b, "10:10", "10:40")):
            visits.update(self.db, self.registry, self.visit(pid, "10:00", minutes=30), {
                "status": "done", "actual_start_time": start, "actual_end_time": end}, actor=self.actor, expected_version=1)
        waiting = self.visit(c, "10:00", minutes=30)
        stop, = self.plan()["stops"]
        self.assertEqual((stop["visit_ids"], stop["service_seconds"]), ([waiting], 70 * 60))

    def test_completed_resident_without_an_end_adds_its_whole_assumed_time(self):
        c = records.create(self.db, "patient", {"name": "合成 <患者> 3", "phone": "000"}, actor=self.actor,
                           registry=self.registry)["patient_id"]
        self.facility(self.a, self.b, c)
        for pid, start, end in ((self.a, "10:00", "10:30"), (self.b, "10:10", None)):
            visits.update(self.db, self.registry, self.visit(pid, "10:00", minutes=30), {
                "status": "done", "actual_start_time": start, "actual_end_time": end}, actor=self.actor, expected_version=1)
        self.visit(c, "10:00", minutes=30)
        stop, = self.plan()["stops"]
        self.assertEqual(stop["service_seconds"], 90 * 60)

    def test_shared_stop_is_not_left_before_the_completed_resident_was_finished(self):
        self.facility(self.a, self.b)
        done, waiting = self.visit(self.a, "10:00", minutes=30), self.visit(self.b, "10:00", minutes=5)
        visits.update(self.db, self.registry, done, {"status": "done", "actual_start_time": "10:15",
                                                     "actual_end_time": "10:45"}, actor=self.actor, expected_version=1)
        plan = self.plan()
        stop, = plan["stops"]
        self.assertEqual((stop["visit_ids"], stop["arrival"], stop["finish"]), ([waiting], "09:45", "10:45"))
        self.assertEqual((stop["service_seconds"], plan["totals"]["service_seconds"]), (35 * 60, 35 * 60))
        self.assertEqual(plan["totals"]["wait_seconds"], stop["wait_seconds"])
        self.assertNotIn("worked", stop)

    def test_work_recorded_at_one_stop_blocks_the_visits_elsewhere(self):
        job = {"walk_seconds": 0, "lower": 0, "upper": 86400, "service_seconds": 900, "worked": []}
        span = (10 * 3600 + 900, 10 * 3600 + 2700)
        self.assertEqual(homecare_local_route._fit(10 * 3600, job, 300, [span])[0], span[1])
        self.assertEqual(homecare_local_route._fit(10 * 3600, {**job, "worked": [span]}, 300, [])[3], span[1])

    def test_errand_elsewhere_at_the_same_time_is_not_part_of_the_facility_stop(self):
        self.facility(self.a, self.b)
        vid = self.visit(self.a, "10:00")
        other = self.errand(self.b, start="10:00")
        self.assertEqual([(r["visit_id"], r["reason"]) for r in self.plan()["excluded"]],
                         [(other, "manual_destination"), (vid, "window")])

    def test_two_calculations_run_in_turn_and_a_long_wait_is_refused(self):
        self.visit(self.a)
        self.save(self.a, EAST)
        real = homecare_local_route.calculate
        entered, resume = threading.Event(), threading.Event()
        self.addCleanup(resume.set)
        started, answers = [], []

        def slow(*args):
            started.append(1)
            entered.set()
            self.assertTrue(resume.wait(5))
            return real(*args)

        def request():
            db = homecare_store.connect(self.root / "test.db", self.registry.modules)
            try:
                answers.append(homecare_api.write(db, "route.plan", {"actor": self.actor, "date": DAY, "staff": self.actor},
                                                  registry=self.registry, allowed=None, route_settings=self.settings))
            finally:
                db.close()

        with patch.object(homecare_local_route, "calculate", slow):
            workers = [threading.Thread(target=request) for _ in range(2)]
            workers[0].start()
            self.assertTrue(entered.wait(5))
            with patch.object(homecare_local_route, "_WAIT_SECONDS", .01), \
                    self.assertRaisesRegex(ValueError, "route_busy"):
                self.plan()
            workers[1].start()
            workers[1].join(.2)
            self.assertEqual(len(started), 1)
            resume.set()
            for worker in workers:
                worker.join(10)
        self.assertEqual([a["ready"] for a in answers], [True, True])
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.plan(mode="unknown")
        with patch.object(homecare_local_route, "_WAIT_SECONDS", .01):
            self.assertTrue(self.plan()["ready"])

    def test_people_at_the_same_stop_never_block_each_other(self):
        fid = self.residence(self.a, self.b)
        a, b = self.visit(self.a, "10:00", minutes=15), self.visit(self.b, "10:00", minutes=35)
        limited = self.call("route.plan", staff=self.actor, allowed={11})
        self.assertTrue(limited["ready"])
        stop, = limited["stops"]
        self.assertEqual((stop["visit_ids"], stop["visits"], stop["service_seconds"]), ([a], 1, 50 * 60))
        self.assertEqual(limited["targets"], 1)
        self.assertNotIn("合成 <患者> 2", str(limited))
        homecare_absences.create(self.db, {"patient_id": self.b, "started_on": DAY, "kind": "hospital"}, actor=self.actor)
        plan = self.plan()
        self.assertEqual([(s["visit_ids"], s["service_seconds"]) for s in plan["stops"]], [([a], 15 * 60)])
        self.assertEqual([(r["visit_id"], r["reason"]) for r in plan["excluded"]], [(b, "absent")])
        # Without any stop there, the time stays reserved. A visit whose place is agreed each time never joins the stop.
        site = ("site", fid, "10:00")
        self.assertEqual(schedule.around_stops(self.db, self.registry, self.actor, DAY, {}, tolerance=15),
                         ({}, [(600, 650)]))
        self.errand(self.a, start="10:00")
        self.assertEqual(schedule.around_stops(self.db, self.registry, self.actor, DAY, {site: {a}}, tolerance=15),
                         ({}, [(600, 615)]))

    def test_every_visit_is_kept_when_one_order_fits_them_all(self):
        # Filling the idle start of the day with the untimed visit would push the second booking out.
        first = self.visit(self.a, "09:30", minutes=65)
        self.save(self.a, EAST)
        second = self.visit(self.person("合成 三郎", EAST), "10:30", minutes=30)
        untimed = self.visit(self.person("合成 四郎", EAST), minutes=40)
        plan = self.plan()
        self.assertTrue(plan["ready"])
        self.assertEqual([(s["id"], s["arrival"]) for s in plan["stops"]],
                         [(first, "09:15"), (second, "10:20"), (untimed, "10:50")])

    def test_excluded_rows_identify_the_visit_and_what_took_its_time(self):
        a, b = self.visit(self.a, "10:00"), self.visit(self.b, "10:00")
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        visits.update(self.db, self.registry, a, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        rows = {r["visit_id"]: r for r in self.plan()["excluded"]}
        self.assertEqual(rows[b], {"visit_id": b, "key": f"p-{self.b}", "reason": "window", "patient_id": self.b,
                                   "patient_name": "合成 <患者> 2", "kind": "pharmacy.home_visit", "start_time": "10:00",
                                   "time_confirmed": False,
                                   "conflict": {"type": "visit", "name": "合成 <患者> 1", "start_time": "10:00"}})
        self.assertTrue(rows[a]["time_confirmed"])
        self.assertEqual(rows[a]["conflict"]["name"], "合成 <患者> 2")
        visits.update(self.db, self.registry, b, {"status": "cancelled"}, actor=self.actor, expected_version=1)
        self.assertTrue(self.plan()["ready"])
        schedule.create(self.db, self.registry, {"staff_id": self.actor, "title": "合成の会議名", "event_date": DAY,
                        "kind": "core.meeting", "start_time": "09:50", "end_time": "10:40"}, actor=self.actor)
        plan = self.plan()
        self.assertEqual([(r["reason"], r["conflict"]) for r in plan["excluded"]], [("window", {"type": "commitment"})])
        self.assertNotIn("合成の会議名", str(plan))

    def test_a_clash_names_the_time_shown_for_the_other_visit(self):
        kept = self.visit(self.a, "09:30", minutes=65)
        self.save(self.a, EAST)
        lost = self.visit(self.b, "10:00", minutes=30)
        self.save(self.b, NORTH)
        visits.update(self.db, self.registry, kept, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        rows = {row["visit_id"]: row["conflict"] for row in self.plan()["excluded"]}
        # Both bookings drop out of the plan, so each is named by its booked time and not by a trial's.
        self.assertEqual((rows[lost]["start_time"], rows[kept]["start_time"]), ("09:30", "10:00"))

    def test_a_clash_with_an_untimed_visit_that_also_dropped_out_is_not_named(self):
        early = self.visit(self.a, minutes=60)
        self.save(self.a, EAST)
        booked = self.visit(self.b, "09:30", minutes=60)
        self.save(self.b, NORTH)
        self.db.execute("INSERT INTO patient_preferences(patient_id,preferred_start,preferred_end) VALUES(?,?,?)",
                        (self.a, "09:00", "10:15"))
        version = self.plan()["version"]
        plan = self.plan(order=[early, booked], version=version)
        rows = {row["visit_id"]: row["conflict"] for row in plan["excluded"]}
        self.assertIsNone(rows[booked])

    def test_a_promised_time_outside_the_wish_is_kept_and_pointed_out(self):
        vid = self.visit(self.a, "09:40", minutes=20)
        self.save(self.a, EAST)
        self.assertFalse(self.plan()["stops"][0]["outside_preference"])
        self.db.execute("INSERT INTO patient_preferences(patient_id,preferred_start) VALUES(?,?)", (self.a, "14:00"))
        self.assertEqual(self.plan()["excluded"][0]["reason"], "window")
        visits.update(self.db, self.registry, vid, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        for column, value in (("preferred_start", "14:00"), ("preferred_start", ""), ("preferred_weekdays", "1")):
            self.db.execute(f"UPDATE patient_preferences SET {column}=?", (value,))
            stop, = self.plan()["stops"]
            self.assertEqual((stop["arrival"], stop["outside_preference"]), ("09:40", bool(value)))

    def test_visits_without_a_fixed_place_are_counted_but_not_located(self):
        a = self.visit(self.a)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        errand = self.errand(self.b, start="09:30")
        plan = self.plan()
        self.assertEqual((plan["targets"], plan["placed"], plan["ready"]), (2, 1, False))
        row, = plan["excluded"]
        self.assertEqual((row["visit_id"], row["reason"], row["key"], row["start_time"], row["conflict"]),
                         (errand, "manual_destination", None, "09:30", None))
        self.assertEqual(plan["unscheduled"] + plan["unlocated"], [])
        self.assertNotIn("合成住所2", str(plan))
        self.assertEqual([s["arrival"] for s in plan["stops"] if s["id"] == a], ["09:50"])
        self.assertEqual(self.call("route.plan", staff=self.actor, allowed={11})["targets"], 1)

    def test_a_full_house_and_a_timeout_are_told_apart_from_a_failed_route(self):
        self.visit(self.a)
        self.save(self.a, EAST)
        with patch.object(homecare_local_route, "_WAIT_SECONDS", .01), homecare_local_route.calculation():
            with self.assertRaisesRegex(ValueError, "route_busy"):
                self.plan()
        self.assertTrue(self.plan()["ready"])
        real = homecare_local_route.calculate
        with patch.object(homecare_local_route, "calculate", lambda data, settings, options, _: real(
                data, settings, options, 0)), self.assertRaisesRegex(ValueError, "route_timeout"):
            self.plan(mode="manual")

    def test_next_visit_on_the_map_is_a_care_visit(self):
        self.errand(self.a, kind="pharmacy.task.collection")
        visits.create(self.db, self.registry, {"patient_id": self.a, "kind": "pharmacy.home_visit",
                                               "visit_date": "2026-12-28"}, actor=self.actor)
        self.assertEqual(self.call("route.location", target=f"p-{self.a}")["members"][0]["next"], "2026-12-28")

    def test_map_lines_are_chosen_without_holding_the_ledger(self):
        self.visit(self.a)
        self.save(self.a, EAST)
        held = []

        def drawing(points):
            held.append(self.db.in_transaction)
            self.assertEqual(set(points), {tuple(EAST), tuple(BASE)})
            return [], True

        with patch.object(self.settings.region, "drawing", drawing):
            for allowed in (None, {11}):  # a restricted launch does not hold it either
                self.assertTrue(self.call(allowed=allowed)["roads_partial"])
        self.assertEqual(held, [False, False])
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit_events WHERE kind='route.map'").fetchone()[0], 2)

    def test_change_while_computing_rejected_and_audit_failure_does_not_return_route(self):
        self.visit(self.a)
        self.save(self.a, NORTH)
        real = homecare_local_route.calculate

        def changed(*args):
            self.assertFalse(self.db.in_transaction)
            result = real(*args)
            self.db.execute("UPDATE patients SET address='合成住所5' WHERE patient_id=?", (self.a,))
            return result

        with patch.object(homecare_local_route, "calculate", changed), self.assertRaisesRegex(ValueError, "version_conflict"):
            self.plan()
        self.assertFalse(self.db.execute("SELECT 1 FROM audit_events WHERE kind='route.plan'").fetchone())
        self.save(self.a, EAST)
        self.db.execute("CREATE TRIGGER reject_route BEFORE INSERT ON audit_events WHEN NEW.kind='route.plan' "
                        "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.plan()

    def test_planned_minutes_drive_availability_overlap_and_visit_validation(self):
        for minutes in (0, True, 601, "20", 15.5):
            with self.assertRaises(records.InvalidFields):
                self.visit(self.a, "09:00", minutes=minutes)
        with self.assertRaises(records.InvalidFields):
            self.visit(self.a, "23:45", minutes=30)
        vid = self.visit(self.a, "09:00", minutes=20)
        self.visit(self.b, "09:45", minutes=10)
        free = schedule.free_slots(self.db, self.registry, DAY, 10)["staff"][self.actor]
        self.assertEqual([(s["start"], s["end"]) for s in free], [("09:20", "09:45"), ("09:55", "18:00")])

        def overlaps():
            findings = []
            homecare_checks._staff_overlaps(findings, homecare_checks._load(self.db, DAY, DAY), schedule.VisitRules(self.db))
            return len(findings)

        self.assertEqual(overlaps(), 0)
        visits.update(self.db, self.registry, vid, {"planned_minutes": 90}, actor=self.actor, expected_version=1)
        self.assertEqual(overlaps(), 1)
        visits.update(self.db, self.registry, vid, {"planned_minutes": None}, actor=self.actor, expected_version=2)
        self.assertIsNone(visits.visit(self.db, vid)["planned_minutes"])
        self.assertEqual(overlaps(), 1)

    def test_actor_scope_and_minimal_audit(self):
        self.assertEqual(self.call()["items"], [])
        with self.assertRaisesRegex(ValueError, "not_qualified"):
            self.call(actor=self.clerk, population="patients")
        with self.assertRaisesRegex(ValueError, "actor_required"):
            self.call(actor=True)
        self.assertEqual(self.call(population="patients", allowed=set())["items"], [])
        self.visit(self.a)
        self.visit(self.b)
        summary = self.call(allowed={11})
        self.assertEqual([p["key"] for p in summary["items"]], [f"p-{self.a}"])
        self.assertNotIn("合成 <患者>", str(summary))
        self.assertNotIn("合成住所", str(summary))
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.call("route.location", target=f"p-{self.b}", allowed={11})
        item = self.call("route.location", target=f"p-{self.a}", allowed={11})
        self.assertEqual(item["candidates"][0]["position"], tuple(EAST))
        self.assertEqual(item["members"][0]["next"], DAY)
        self.assertEqual(len(self.call("route.location", target=f"p-{self.b}")["candidates"]), 2)
        self.assertFalse(self.db.execute("SELECT 1 FROM visit_points").fetchone())
        history = str([tuple(r) for r in self.db.execute("SELECT * FROM audit_events WHERE kind LIKE 'route.%'")])
        for secret in ("合成住所", "135.01", "合成 <患者>", "coordinates", "position"):
            self.assertNotIn(secret, history)

    def test_confirmed_points_and_duration_follow_the_proposal_to_registration(self):
        self.save(self.a, EAST)
        self.save(self.b, NORTH, purpose="parking", walk=4)
        self.assertEqual(locations.patient_point(self.db, self.a), tuple(EAST))
        self.assertIsNone(locations.patient_point(self.db, self.b))
        args = dict(staff=self.actor, day=DAY, patient_ids=[self.a, self.b], minutes=35, kind="pharmacy.home_visit")
        with self.assertRaisesRegex(ValueError, "not_qualified"):
            self.call("visit-proposal.preview", actor=self.clerk, **args)
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.call("visit-proposal.preview", **dict(args, minutes=True))
        proposed = self.call("visit-proposal.preview", **args)["proposal"]
        self.assertEqual(proposed["items"][0]["end_time"], "09:40")
        self.save(self.b, EAST)
        with self.assertRaises(homecare_store.Conflict):
            proposals.confirm(self.db, self.registry, proposed, actor=self.actor)
        self.assertFalse(self.db.execute("SELECT 1 FROM visits").fetchone())
        proposed = self.call("visit-proposal.preview", **args)["proposal"]
        applied = proposals.confirm(self.db, self.registry, proposed, actor=self.actor, request_key="synthetic-test")
        self.assertEqual([v["planned_minutes"] for v in applied["visits"]], [35, 35])
        with self.assertRaises(records.InvalidFields):
            proposals.confirm(self.db, self.registry, dict(proposed, visit_minutes=20), actor=self.actor,
                              request_key="synthetic-test")

    def test_withdrawal_overrides_an_old_match_and_the_evidence_is_immutable(self):
        self.db.execute("INSERT INTO patient_locations VALUES(?,?,?,?,?)",
                        (self.a, locations.address_digest("合成住所1"), *NORTH, 1))
        self.save(self.a, EAST)
        self.assertEqual(locations.patient_point(self.db, self.a), tuple(EAST))
        detail = self.call("route.location", target=f"p-{self.a}", population="patients")
        self.call("route.location.save", population="patients", target=detail["key"], purpose="withdrawn",
                  confirmed=True, expected_version=detail["version"])
        self.assertIsNone(locations.patient_point(self.db, self.a))
        for sql in ("DELETE FROM visit_points", "UPDATE visit_points SET lon=135.2 WHERE purpose='entrance'"):
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable_visit_point"):
                self.db.execute(sql)

    def test_audit_failure_denies_results_and_rolls_back_position(self):
        self.visit(self.a)
        self.db.execute("CREATE TRIGGER reject_maps BEFORE INSERT ON audit_events WHEN NEW.kind LIKE 'route.%' "
                        "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.call()
        with self.assertRaises(sqlite3.IntegrityError):
            self.call("route.location", target=f"p-{self.a}")
        self.db.execute("DROP TRIGGER reject_maps")
        before = self.call("route.location", target=f"p-{self.a}")
        self.db.execute("CREATE TRIGGER reject_save BEFORE INSERT ON audit_events WHEN NEW.kind='route.location.save' "
                        "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.call("route.location.save", target=before["key"], position=EAST, confirmed=True, purpose="entrance",
                      expected_version=before["version"])
        self.assertFalse(self.db.execute("SELECT 1 FROM visit_points").fetchone())

    def test_stale_edit_reconfirmation_and_never_promote_old_cache(self):
        self.visit(self.a)
        self.db.execute("INSERT INTO patient_locations VALUES(?,?,?,?,?)",
                        (self.a, locations.address_digest("合成住所1"), *NORTH, 1))
        key = f"p-{self.a}"
        before = self.call("route.location", target=key)
        self.assertIsNone(before["position"])
        self.assertEqual([row["source"] for row in before["candidates"]], ["region", "legacy"])
        edit = {"target": key, "position": EAST, "purpose": "parking", "expected_version": before["version"],
                "walk_minutes": 3, "confirmed": True, "source": "region"}
        for change in ({"confirmed": False}, {"position": [True, 30]}, {"position": [34, 135]},
                       {"walk_minutes": True}, {"walk_minutes": -1}, {"walk_minutes": 61}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.call("route.location.save", **{**edit, **change})
        self.call("route.location.save", **edit)
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            self.call("route.location.save", **edit)
        self.assertEqual(self.call()["items"][0]["status"], "confirmed")
        for address in ("合成住所3", "合成住所1"):
            self.db.execute("UPDATE patients SET address=? WHERE patient_id=?", (address, self.a))
            row = self.call()["items"][0]
            self.assertIsNone(row["position"])
            self.assertEqual(row["status"], "stale")
        self.save(self.a, EAST)
        item = self.call("route.location", target=key)
        self.call("route.location.save", target=key, purpose="withdrawn", confirmed=True,
                  expected_version=item["version"])
        self.assertIsNone(self.call()["items"][0]["position"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM visit_points").fetchone()[0], 3)

    def test_facility_is_grouped_only_for_the_visible_day_and_members(self):
        fid = facilities.create_facility(self.db, {"name": "合成施設", "address": "合成施設住所"},
                                         actor=self.actor)["facility_id"]
        for patient in (self.a, self.b):
            facilities.start_residency(self.db, {"patient_id": patient, "facility_id": fid, "started_on": DAY},
                                       actor=self.actor)
            self.visit(patient)
        target = f"f-{fid}"
        self.assertEqual(len(self.call(date="2026-12-20", population="patients")["items"]), 2)
        self.assertEqual(self.call()["items"][0]["people"], 2)
        self.assertEqual(self.call(allowed={11})["items"][0]["people"], 1)
        detail = self.call("route.location", target=target, allowed={11})
        self.assertFalse(detail["can_edit"])
        self.assertEqual(len(detail["members"]), 1)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.call("route.location.save", target=target, allowed={11}, purpose="entrance", position=NORTH,
                      confirmed=True, expected_version=detail["version"])
        self.assertEqual(self.call(patient_scope=f"facility:{fid}")["items"][0]["visits"], 2)
        self.assertEqual(self.call(patient_scope="home")["items"], [])

    def day_answers(self, scope, *, allowed=None):
        """The visits every answer about one day contains, for one scope."""
        params = {"date": DAY, "scope": scope, "actor": str(self.actor)}

        def read(name, **extra):
            return homecare_api.read(self.db, name, {**params, **extra}, registry=self.registry, allowed=allowed)

        listed = read("visits")["items"]
        ids = {row["visit_id"] for row in listed}
        found = {"schedule": {row["visit_id"] for row in read("schedule")["visits"]}}
        for view in ("overview", "board"):
            found[view] = {row["visit_id"] for row in read("schedule", view=view)["visits"]}
        items = visit_map.targets(self.db, self.registry, self.actor, DAY, allowed=allowed, patient_scope=scope)
        found["map"] = {row["visit_id"] for item in items.values() for row in item["visits"]}
        for op, extra in (("route.plan", {}), ("route.suggest", {"module": "pharmacy"})):
            plan = self.call(op, staff=self.actor, patient_scope=scope, allowed=allowed, **extra)
            found[op] = {vid for stop in plan["stops"] for vid in stop["visit_ids"]} | {
                row["visit_id"] for row in plan["excluded"]}
        report = {"date": DAY, "staff_id": None, **({} if scope == "all" else {"patient_scope": scope})}
        # The report refuses to print when its own rows differ from the listed ones.
        printed = homecare_api.write(self.db, "output", {"report": "daily-visits", "format": "print", "scope": report,
                                     "actor": self.actor, "expected_visits": [
                                         {key: row[key] for key in ("visit_id", "version")} for row in listed]},
                                     registry=self.registry, allowed=allowed)
        self.assertEqual(printed["count"], len(ids))
        week = {row["date"]: row["planned"] for row in read("days", **{"from": "2026-12-15"})["days"]}
        self.assertEqual(week[DAY], len(ids))
        self.assertEqual({name: ids for name in found}, found)
        return ids

    def test_every_answer_about_a_day_uses_the_residents_and_carers_of_that_day(self):
        """a leaves and b arrives between today and the visit day, and their carers change."""
        fid = facilities.create_facility(self.db, {"name": "合成施設", "address": "合成施設住所"},
                                         actor=self.actor)["facility_id"]
        unit = facilities.create_unit(self.db, {"facility_id": fid, "name": "1階"}, actor=self.actor)["unit_id"]
        stay = facilities.start_residency(self.db, {"patient_id": self.a, "facility_id": fid, "unit_id": unit,
                                                    "started_on": "2026-12-01"}, actor=self.actor)
        facilities.end_residency(self.db, stay["residency_id"], "2026-12-17",
                                 expected_version=1, actor=self.actor)
        facilities.start_residency(self.db, {"patient_id": self.b, "facility_id": fid, "unit_id": unit,
                                             "started_on": "2026-12-18"}, actor=self.actor)
        other = records.create(self.db, "staff", {"name": "合成 別担当", "qualifications": ["pharmacy.pharmacist"]},
                               actor=self.actor, registry=self.registry)["staff_id"]
        for pid, before, after in ((self.a, self.actor, other), (self.b, other, self.actor)):
            held = team.assign(self.db, self.registry, pid, before, "pharmacy.primary_pharmacist",
                               expected_assignments=[], actor=self.actor)
            team.assign(self.db, self.registry, pid, after, "pharmacy.primary_pharmacist",
                        expected_assignments=[held], actor=self.actor)
        a, b = self.visit(self.a, "10:00"), self.visit(self.b, "11:00")
        for day in ("2026-12-16", "2026-12-19"):
            for pid in (self.a, self.b):
                visits.create(self.db, self.registry, {"patient_id": pid, "kind": "pharmacy.home_visit",
                              "visit_date": day, "staff_id": self.actor}, actor=self.actor)
        with patch.object(visits, "site_now", return_value=datetime.fromisoformat("2026-12-10T08:00:00+09:00")):
            for scope, expected in (("all", {a, b}), (f"facility:{fid}", {b}), (f"unit:{unit}", {b}), ("home", {a}),
                                    ("mine", {b}), (f"person:{self.a}", {a})):
                with self.subTest(scope=scope):
                    self.assertEqual(self.day_answers(scope), expected)
            self.assertEqual(self.day_answers(f"facility:{fid}", allowed={11}), set())
            week = homecare_api.read(self.db, "days", {"from": "2026-12-15", "scope": f"facility:{fid}"},
                                     registry=self.registry)["days"]
            self.assertEqual({row["date"]: row["planned"] for row in week if row["planned"]},
                             {"2026-12-16": 1, "2026-12-19": 1, DAY: 1}, "each day counts its own residents")

    def test_stops_are_limited_after_joining_shared_stops(self):
        def snapshot():
            return homecare_local_route.snapshot(self.db, self.registry, self.settings, DAY, self.actor, self.actor,
                                                 "all", None)
        for n in range(homecare_local_route.MAX_STOPS):
            self.visit(self.person(f"合成 {n}", EAST))
        self.assertEqual(len(snapshot()["jobs"]), 40)
        self.assertEqual(self.plan()["targets"], 40)
        self.visit(self.person("合成 追加", EAST))
        with self.assertRaisesRegex(ValueError, "too_many_stops"):
            self.plan()

    def test_a_thousand_residents_of_one_facility_are_one_stop(self):
        with homecare_store.transaction(self.db):
            people = [records.create_tx(self.db, "patient", {"name": f"合成 入居者{n}", "phone": "000"}, actor=self.actor,
                                        registry=self.registry)["patient_id"] for n in range(1001)]
        self.residence(*people)
        with homecare_store.transaction(self.db):
            made = {visits.create_tx(self.db, self.registry, {"patient_id": pid, "kind": "pharmacy.home_visit",
                                     "visit_date": DAY, "staff_id": self.actor, "planned_minutes": 5},
                                     actor=self.actor)["visit_id"] for pid in people}
        data = homecare_local_route.snapshot(self.db, self.registry, self.settings, DAY, self.actor, self.actor,
                                             "all", None)
        job, = data["jobs"]
        self.assertEqual((set(job["visit_ids"]), len(job["visit_ids"]), data["excluded"]), (made, 1001, []))

    def test_two_visits_of_one_patient_are_both_counted(self):
        self.save(self.a, EAST)
        both = {self.visit(self.a, "10:00", minutes=20), self.visit(self.a, "14:00", minutes=20)}
        plan = self.plan()
        placed = [vid for stop in plan["stops"] for vid in stop["visit_ids"]]
        self.assertEqual((plan["targets"], plan["placed"], len(placed), set(placed)), (2, 2, 2, both))

    def test_no_carer_and_no_visits_are_different_answers(self):
        self.visit(self.a, staff=False)
        for staff in (None, "none"):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.call("route.plan", staff=staff)
        self.assertEqual(sum(item["visits"] for item in self.call(staff="none")["items"]), 1)
        empty = self.plan()
        self.assertEqual((empty["targets"], empty["placed"], empty["stops"], empty["excluded"], empty["ready"]),
                         (0, 0, [], [], False))

    def test_region_is_private_bounded_and_directional(self):
        region = self.settings.region
        matrix = roads.Matrix(region, [tuple(x) for x in (BASE, NORTH, BRANCH)], deadline=float("inf"))
        self.assertEqual(matrix.cost(tuple(BASE), tuple(NORTH)), (720, 2200))
        self.assertEqual(matrix.cost(tuple(NORTH), tuple(BASE)), (600, 1600))
        self.assertIsNone(matrix.cost(tuple(NORTH), tuple(BRANCH)))
        self.assertEqual(matrix.geometry(tuple(BASE), tuple(NORTH), 3), [tuple(BASE), tuple(EAST), tuple(NORTH)])
        self.assertIsNone(matrix.geometry(tuple(BASE), tuple(NORTH), 2))
        self.assertIsNone(region.snap((136.0, 34.0)))
        for edges in ([[0, 3, True, 2000]], [[0, 6, 300, 1000]], [[0, 1, 300, 10]], [[0, 1, 1, 1000]]):
            with self.assertRaises(ValueError):
                roads.Region(dict(synthetic_region(), edges=edges), self.digest)
        for digest in ("a" * 64, None):
            self.assertEqual(self.configure({"mode": "local", "region_sha256": digest}).state, "invalid_region")
        self.region_file.chmod(0o644)
        self.assertEqual(self.configure({"mode": "local", "region_sha256": self.digest}).state, "invalid_region")
        other = self.region_file.rename(self.root / "real.json")
        other.chmod(0o600)
        self.region_file.symlink_to(other)
        self.assertEqual(self.configure({"mode": "local", "region_sha256": self.digest}).state, "invalid_region")

    def test_a_place_between_close_points_of_one_road_is_connected(self):
        def region(*extra, edges=()):
            nodes = [[135 + i / 10000, 34] for i in range(21)]
            return roads.Region(dict(synthetic_region(), nodes=nodes + list(extra), addresses=[],
                                     edges=[[i, i + 1, 2, 10] for i in range(20)] + list(edges)), "synthetic")

        near, far = (135.00104, 34.0002), (135.00104, 34.0006)
        for place in (near, far):  # about 22 m and 67 m from points 9 m apart
            self.assertEqual(region().snap(place), 10)
        parallel = [135.00104, 34.0004]
        self.assertIsNone(region(parallel).snap(near))
        # Joined to the same road, the same point is no longer ambiguous.
        self.assertIsNotNone(region(parallel, edges=[[10, 21, 10, 50]]).snap(near))
        # Two adjacent points are closest, a third one within two metres is not connected.
        self.assertIsNone(region([135.00104, 34.00041]).snap(near))

    def test_search_from_the_start_drops_unreachable_stops_and_keeps_every_other_cost(self):
        nodes = [[135 + i / 1000, 34] for i in range(40)] + [BRANCH]
        edges = [[a, b, 10, 100] for i in range(39) for a, b in ((i, i + 1), (i + 1, i))]
        region = roads.Region(dict(synthetic_region(), nodes=nodes, edges=edges), "synthetic")
        points = [tuple(nodes[i]) for i in (0, 1, 2, 3)]

        def matrix(places, **options):
            return roads.Matrix(region, places, deadline=float("inf"), **options)

        plain, started = matrix(points), matrix(points, start=points[1])
        self.assertEqual((started.costs, started.previous), (plain.costs, plain.previous))
        partial = matrix([*points, tuple(BRANCH)], start=points[1])
        self.assertEqual((partial.costs, partial.previous), (plain.costs, plain.previous))
        self.assertIsNone(partial.cost(points[1], tuple(BRANCH)))
        complete = matrix([*points, tuple(BRANCH)])
        self.assertEqual(complete.cost(tuple(BRANCH), tuple(BRANCH)), (0, 0))

    def test_legacy_settings_and_mixed_settings_never_send(self):
        old = {"openrouteservice_key": "synthetic-0000", "origin_address": "合成住所"}
        self.visit(self.a, "10:00")
        self.save(self.a, EAST)
        args = {"staff": self.actor, "module": "pharmacy"}
        with patch.object(socket, "getaddrinfo", side_effect=AssertionError) as lookup, \
                patch.object(socket, "create_connection", side_effect=AssertionError) as connect, \
                patch.object(socket.socket, "connect", side_effect=AssertionError) as opened:
            self.settings = self.configure(old)
            self.assertFalse(self.settings.local)
            self.assertNotIn("synthetic-0000", str(vars(self.settings)))
            self.assertNotIn("合成住所", str(vars(self.settings)))
            with self.assertRaises(SystemExit):
                self.configure(dict(old, mode="local"))
            self.assertEqual(self.call()["state"], "legacy")
            for op, body in (("route.plan", {"staff": self.actor}), ("route.suggest", args),
                             ("route.apply", {**args, "review": "0", "confirmed": True})):
                with self.subTest(op=op), self.assertRaisesRegex(ValueError, "route_unavailable"):
                    self.call(op, **body)
        for used in (lookup, connect, opened):
            used.assert_not_called()
        self.assertFalse(self.db.execute("SELECT 1 FROM audit_events WHERE kind IN "
                                         "('route.plan','route.suggest','route.apply')").fetchone())
