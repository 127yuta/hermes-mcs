"""所要時間の決め方（個別 → 施設の式 → 事業所の既定 → 60分の目安）を全入口で照合する。完全合成。"""
from datetime import datetime
import hashlib
import json
from unittest.mock import patch

import homecare_api
import homecare_availability as availability
import homecare_checks
import homecare_facilities as facilities
import homecare_proposals as proposals
import homecare_records as records
import homecare_rounds as rounds
import homecare_schedule as schedule
import homecare_store as store
import homecare_visits as visits
import pharmacy_prescriptions
import pharmacy_visit_candidates
import pytest
from rx_testkit import line
from test_homecare_visit_map import BASE, DAY, EAST, NORTH, VisitMapCase, synthetic_region

KIND = "pharmacy.home_visit"


def rows(*visits_of):
    return [{"patient_id": pid, "planned_minutes": minutes} for pid, minutes in visits_of]


def test_facility_minutes_count_people_once_and_keep_individual_minutes():
    three = rows((1, None), (2, None), (3, None))
    stop = schedule.stop_minutes(three, 10, 5)
    assert (stop.total, stop.shares, stop.source, stop.repeated) == (25, (15, 5, 5), "facility", False)
    twice = schedule.stop_minutes(rows((1, None), (1, None), (2, None)), 10, 5)
    assert (twice.shares, twice.repeated) == ((15, 0, 5), True)
    mixed = schedule.stop_minutes(rows((1, 40), (2, None)), 10, 5)
    assert (mixed.shares, mixed.source) == ((40, 15), "facility")
    # Someone whose own minutes already count adds nothing for another task, whatever the order.
    for order, shares in ((((1, 40), (1, None)), (40, 0)), (((1, None), (1, 40)), (0, 40)),
                          (((1, None), (2, None), (1, 40)), (0, 15, 40))):
        same = schedule.stop_minutes(rows(*order), 10, 5)
        assert (same.shares, same.source, same.repeated) == (shares, "facility", True)
    own = schedule.stop_minutes(rows((1, 40), (2, 20)), 10, 5)
    assert (own.total, own.source) == (60, "individual")
    assert schedule.stop_minutes([], 10, 5).total == 0


def test_one_or_no_facility_value_leaves_the_sum_of_visits():
    two = rows((1, None), (2, 25))
    for values in ((), (10, None), (None, 5)):
        stop = schedule.stop_minutes(two, *values)
        assert (stop.shares, stop.source) == ((60, 25), "provisional")
    stop = schedule.stop_minutes(two, default=schedule.Minutes(35, "office"))
    assert (stop.shares, stop.source) == ((35, 25), "office")


@pytest.mark.parametrize("bad", [0, -1, True, 601, 1.5, "60"])
def test_minutes_outside_one_to_six_hundred_are_refused(bad):
    with pytest.raises(ValueError, match="bad_request"):
        schedule.check_minutes(bad)
    for pair in ((bad, 5), (10, bad)):
        with pytest.raises(ValueError, match="bad_request"):
            schedule.stop_minutes(rows((1, None)), *pair)


class VisitMinutesTest(VisitMapCase):
    def setUp(self):
        super().setUp()
        region = synthetic_region()
        region["edges"] = [[a, b, 600, 1600] for a, b in ((0, 1), (1, 2), (2, 0), (0, 2))]
        self.region_file.write_text(json.dumps(region), encoding="utf-8")
        self.digest = hashlib.sha256(self.region_file.read_bytes()).hexdigest()
        self.settings = self.configure({"mode": "local", "origin": BASE, "region_sha256": self.digest})
        with store.transaction(self.db):
            availability.set_tx(self.db, self.actor, dict(availability.DEFAULTS, start_time="07:30"),
                                expected_version=0, actor=self.actor)

    def set_minutes(self, version=0, **values):
        self.call("settings.update", reason="合成の所要時間", changes=[
            {"key": f"core.schedule.{key}", "value": value, "expected_version": version} for key, value in values.items()])

    def read(self, kind, **params):
        return homecare_api.read(self.db, kind, params, registry=self.registry, allowed=None)

    def overlaps(self):
        findings = homecare_checks.run(self.db, self.registry, DAY, DAY)["findings"]
        return sum(row["rule"] == "staff_time_overlap" for row in findings)

    def test_every_entry_uses_the_office_default(self):
        self.set_minutes(default_visit_minutes=35)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        first = self.visit(self.a, "08:00")
        visits.update(self.db, self.registry, first, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        self.visit(self.b)
        plan = self.plan(depart_time="07:50")
        self.assertEqual([(s["arrival"], s["finish"], s["minutes_source"]) for s in plan["stops"]],
                         [("08:00", "08:35", "office"), ("08:45", "09:20", "office")])
        found = self.read("free-slots", day=DAY)
        self.assertEqual(found["visit_default"], {"minutes": 35, "source": "office"})
        self.assertEqual([w["start"] for w in found["slots"]["staff"][self.actor]], ["07:30", "08:35"])
        urgent = self.read("urgent-staffing", day=DAY, not_before="08:00")
        self.assertEqual((urgent["minutes"], urgent["minutes_source"]), (35, "office"))
        self.assertEqual([p["free_from"] for p in urgent["proposals"] if p["staff_id"] == self.actor], ["08:35"])
        moving = self.read("visit-move-slots", id=str(first))
        self.assertEqual((moving["visit_minutes"], moving["slots"]["minutes"]), ({"minutes": 35, "source": "office"}, 35))
        self.assertEqual(self.read("schedule-checks", start=DAY, end=DAY)["check"]["overlap_minutes"], 35)
        row = visits.visit(self.db, first)
        for start, blocked in (("08:45", False), ("08:44", True)):
            meeting = self.call("meeting.create", patient=self.a, values={
                "kind": "core.care_team_meeting", "meeting_date": DAY, "staff_ids": [self.actor],
                "start_time": start, "end_time": "09:30", "travel_before": 10})["record"]
            codes = [w["code"] for w in schedule.event_warnings(self.db, self.registry, row)]
            self.assertEqual("staff_meeting_overlap" in codes, blocked, start)
            self.db.execute("DELETE FROM patient_meeting_staff WHERE meeting_id=?", (meeting["meeting_id"],))
        other = self.person("合成 三郎", EAST)
        self.visit(other, "08:35")
        self.assertEqual(self.overlaps(), 0)
        self.visit(self.person("合成 四郎", EAST), "09:09")
        self.assertEqual(self.overlaps(), 1)

    def test_proposal_uses_the_default_and_stops_when_it_changes(self):
        self.set_minutes(default_visit_minutes=35)
        near, far = self.person("合成 近", EAST), self.person("合成 遠", [135.01, 34.045])
        args = {"day": DAY, "patient_ids": [near, far], "staff": self.actor, "kind": KIND, "depart_time": "08:00",
                "origin_lat": EAST[1], "origin_lon": EAST[0]}
        made = self.call("visit-proposal.preview", **args)["proposal"]
        self.assertEqual((made["visit_minutes"], made["minutes_source"]), (35, "office"))
        self.assertEqual([row["start_time"] for row in made["items"]], ["08:05", "08:50"])
        named = self.call("visit-proposal.preview", **args, minutes=300)["proposal"]
        self.assertEqual((named["visit_minutes"], named["minutes_source"]), (300, "individual"))
        for bad in (0, True, 601):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.call("visit-proposal.preview", **args, minutes=bad)
            with self.assertRaises(records.InvalidFields):
                proposals.confirm(self.db, self.registry, dict(made, visit_minutes=bad), actor=self.actor)
        self.set_minutes(version=1, default_visit_minutes=30)
        with self.assertRaises(store.Conflict):
            proposals.confirm(self.db, self.registry, made, actor=self.actor)
        self.assertFalse(self.db.execute("SELECT 1 FROM visits").fetchone())
        self.set_minutes(version=2, default_visit_minutes=35)
        self.assertEqual(len(proposals.confirm(self.db, self.registry, made, actor=self.actor)["visits"]), 2)

    def test_facility_formula_reaches_calendar_checks_and_route(self):
        third = records.create(self.db, "patient", {"name": "合成 三", "address": "合成住所3", "phone": "000"},
                               actor=self.actor, registry=self.registry)["patient_id"]
        self.facility(self.a, self.b, third)
        held = [self.visit(pid, "09:00") for pid in (self.a, self.b, third)]
        before = [visits.visit(self.db, vid) for vid in held]
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, DAY), [(540, 720)])
        old = self.plan()
        self.set_minutes(facility_fixed_minutes=10)
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, DAY), [(540, 720)])
        self.set_minutes(facility_person_minutes=5)
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, DAY), [(540, 565)])
        with self.assertRaises(store.Conflict):
            self.plan(order=[held[0]], version=old["version"])
        stop, = self.plan()["stops"]
        self.assertEqual((stop["service_seconds"], stop["minutes_source"], stop["visits"]), (25 * 60, "facility", 3))
        # A limited view counts everyone met there, with the fixed minutes once.
        limited, = self.call("route.plan", staff=self.actor, allowed={11})["stops"]
        self.assertEqual((limited["service_seconds"], limited["visits"]), (25 * 60, 1))
        self.assertNotIn("minutes_review", stop)
        self.assertEqual(self.read("visit-move-slots", id=str(held[0]))["visit_minutes"], {"minutes": 15, "source": "facility"})
        self.assertEqual(self.read("meta")["visit_default"], {"minutes": 60, "source": "provisional", "facility": True})
        # A second task for the same resident adds no person, and asks for a check.
        visits.create(self.db, self.registry, {"patient_id": self.a, "kind": "pharmacy.delivery", "visit_date": DAY,
                                               "start_time": "09:00", "staff_id": self.actor}, actor=self.actor)
        stop, = self.plan()["stops"]
        self.assertEqual((stop["service_seconds"], stop["visits"], stop["minutes_review"]), (25 * 60, 4, True))
        self.visit(self.person("合成 別宅", NORTH), "09:25", minutes=10)
        self.assertEqual(self.overlaps(), 0)
        self.assertEqual([visits.visit(self.db, vid) for vid in held], before)

    def test_route_suggestion_and_candidates_use_the_office_default(self):
        self.set_minutes(default_visit_minutes=35)
        self.save(self.a, EAST)
        self.save(self.b, NORTH)
        first = self.visit(self.a, "08:00")
        visits.update(self.db, self.registry, first, {"time_confirmed": True}, actor=self.actor, expected_version=1)
        args = {"staff": self.actor, "module": "pharmacy"}
        with patch.object(visits, "site_now", return_value=datetime.fromisoformat(DAY + "T07:30:00+09:00")):
            found = self.call("route.candidates", **args)
            self.assertEqual((found["minutes"], found["minutes_source"]), (35, "office"))
            named = self.call("route.candidates", **args, minutes=20)
            self.assertEqual((named["minutes"], named["minutes_source"]), (20, "individual"))
            plan = self.call("route.suggest", **args, urgent_patient_id=self.b, buffer=0,
                             options={"depart_time": "07:50"})
        self.assertEqual(plan["visit_default"], {"minutes": 35, "source": "office"})
        self.assertEqual([(s["arrival"], s["finish"]) for s in plan["stops"]], [("08:00", "08:35"), ("08:45", "09:20")])

    def test_minutes_continue_past_midnight(self):
        self.set_minutes(default_visit_minutes=35)
        self.visit(self.a, "23:50")
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, DAY), [(1430, 1440)])
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, "2026-12-22"), [(0, 25)])

    def test_only_one_staff_time_and_round_share_the_fixed_minutes(self):
        self.set_minutes(facility_fixed_minutes=10, facility_person_minutes=5)
        fid = facilities.create_facility(self.db, {"name": "合成施設", "address": "合成施設住所"},
                                         actor=self.actor)["facility_id"]
        units = [facilities.create_unit(self.db, {"facility_id": fid, "name": name}, actor=self.actor)["unit_id"]
                 for name in ("合成1階", "合成2階")]
        people = [records.create(self.db, "patient", {"name": f"合成 入居{n}", "address": "合成住所", "phone": "000"},
                                 actor=self.actor, registry=self.registry)["patient_id"] for n in range(4)]
        for n, pid in enumerate(people):
            facilities.start_residency(self.db, {"patient_id": pid, "facility_id": fid, "unit_id": units[n // 2],
                                                 "started_on": DAY}, actor=self.actor)

        def book(pid, start, staff):
            visits.create(self.db, self.registry, {"patient_id": pid, "kind": KIND, "visit_date": DAY, "start_time": start,
                                                   "staff_id": staff}, actor=self.actor)
        book(people[0], "09:00", self.actor)
        book(people[1], "09:00", self.clerk)
        book(people[2], "09:00", None)
        book(people[3], "10:00", self.actor)
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, DAY), [(540, 555), (600, 615)])
        self.assertEqual(schedule.booked_minutes(self.db, self.clerk, DAY), [(540, 555)])
        # Two units at the same time are two rounds, each with its own fixed minutes.
        next_day = "2026-12-22"
        made = [rounds.create(self.db, self.registry, {"facility_id": fid, "unit_id": unit, "staff_id": self.actor,
                              "round_date": next_day, "start_time": "09:00", "kind": KIND}, actor=self.actor)
                for unit in units]
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, next_day), [(540, 560), (540, 560)])
        # A round with nobody left takes no time, so the fixed minutes alone never cause a warning.
        header = {"round_id": made[0]["round_id"], "staff_id": self.actor, "visit_date": next_day,
                  "start_time": "09:00", "status": "planned"}
        schedule.create(self.db, self.registry, {"staff_id": self.actor, "title": "合成", "event_date": next_day,
                        "kind": "core.training", "start_time": "09:19", "end_time": "09:30"}, actor=self.actor)
        self.assertEqual([w["code"] for w in schedule.event_warnings(self.db, self.registry, header)], ["staff_unavailable"])
        self.db.execute("UPDATE visits SET status='cancelled' WHERE round_id=?", (made[0]["round_id"],))
        self.assertEqual(schedule.event_warnings(self.db, self.registry, header), [])

    def test_unset_office_keeps_the_provisional_hour(self):
        self.visit(self.a, "09:00")
        self.assertEqual(schedule.booked_minutes(self.db, self.actor, DAY), [(540, 600)])
        self.assertNotIn("visit_default", self.read("meta"))
        self.assertNotIn("visit_default", self.read("settings"))
        self.assertEqual(self.read("free-slots", day=DAY)["visit_default"], {"minutes": 60, "source": "provisional"})
        self.assertEqual(self.read("urgent-staffing", day=DAY)["minutes_source"], "provisional")
        for key in ("default_visit_minutes", "facility_fixed_minutes", "facility_person_minutes"):
            for bad in (0, -1, True, 601, 1.5):
                with self.assertRaisesRegex(ValueError, "invalid_fields"):
                    self.set_minutes(**{key: bad})
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.read("urgent-staffing", day=DAY, minutes="601")

    def test_prescription_candidates_use_the_minutes_of_the_patients_home(self):
        self.set_minutes(facility_fixed_minutes=10, facility_person_minutes=5)
        facilities.start_residency(self.db, {"patient_id": self.a, "started_on": DAY, "facility_id": facilities.create_facility(
            self.db, {"name": "合成施設", "address": "合成施設住所"}, actor=self.actor)["facility_id"]}, actor=self.actor)
        made = pharmacy_prescriptions.create(self.db, {"patient_id": self.a, "issued_on": DAY, "lines": [
            line(days=4, started_on="2026-12-22")]}, actor=self.actor)
        # Only 20 minutes are free on the first day: enough for 15, not for an hour.
        with store.transaction(self.db):
            availability.set_tx(self.db, self.actor, dict(availability.DEFAULTS, start_time="09:00", end_time="09:20"),
                                expected_version=1, actor=self.actor)
        with patch.object(visits, "site_now", return_value=datetime.fromisoformat(DAY + "T07:00:00+09:00")):
            found = pharmacy_visit_candidates.candidates(self.db, self.registry, made["prescription_id"])
        self.assertEqual([row["start"] for row in found["candidates"]], ["09:00"])
