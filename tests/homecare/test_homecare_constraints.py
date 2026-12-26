"""予定の制約: 空き・会議・担当変更・単日提案・緊急候補・候補日・経路の理由と時刻を、完全合成の一時台帳で固定する。"""
from datetime import datetime
from unittest.mock import patch

import homecare_absences as absences
import homecare_meetings
import homecare_proposals as proposals
import homecare_records as records
import homecare_schedule as schedule
import homecare_store
import homecare_team as team
import homecare_visits as visits
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
from test_homecare_visit_map import DAY, EAST, VisitMapCase


def put(db, table, **values):
    """A synthetic row whose own registration rules are not what is compared here."""
    db.execute(f"INSERT INTO {table}({','.join(values)}) VALUES({','.join('?' * len(values))})", tuple(values.values()))


def away(case, pid):
    absences.create(case.db, {"patient_id": pid, "kind": "hospital", "started_on": DAY}, actor=case.actor)


def people(case):
    """One patient per condition, all with a confirmed place unless the condition is the missing place."""
    out = {name: case.person("合成 " + name, EAST) for name in (
        "ok", "paused", "absent", "wrong_day", "too_early", "booked", "combined")}
    out["no_place"] = records.create(case.db, "patient", {"name": "合成 no_place", "address": "合成住所8", "phone": "000"},
                                     actor=case.actor, registry=case.registry)["patient_id"]
    out["unknown"] = 9999
    db = case.db
    for name in ("absent", "combined"):
        away(case, out[name])
    for name in ("paused", "combined"):
        db.execute("UPDATE patients SET status='suspended' WHERE patient_id=?", (out[name],))
    for name in ("wrong_day", "combined"):
        put(db, "patient_preferences", patient_id=out[name], preferred_weekdays="1,3")
    put(db, "patient_preferences", patient_id=out["too_early"], preferred_start="09:00", preferred_end="09:30")
    return out


def proposal_reasons(case):
    """Every reason a one-day proposal gives, in its order: the patient's, the staff member's and the time's."""
    who = people(case)
    names = {pid: name for name, pid in who.items()}
    case.visit(who["booked"], "15:00", staff=False)
    db, registry = case.db, case.registry
    db.execute("UPDATE staff_qualifications SET code='core.other' WHERE staff_id=?", (case.clerk,))
    put(db, "staff_availability", staff_id=case.clerk, weekdays="1,2", start_time="09:00", end_time="18:00", daily_target=8)

    def shown(staff):
        plan = proposals.propose(db, registry, DAY, list(who.values()), staff, "pharmacy.home_visit")
        return {"placed": {names[row["patient_id"]]: [row["start_time"], row["end_time"]] for row in plan["items"]},
                "left": {names[row["patient_id"]]: [reason["code"] for reason in row["reasons"]]
                         for row in plan["unplaceable"]}}
    return {"pharmacist": shown(case.actor), "unqualified_off_duty": shown(case.clerk)}


def day_and_slots(case):
    """Open slots, a meeting, leave and work past midnight, and the proposal placed around them."""
    db, registry = case.db, case.registry
    schedule.create(db, registry, {"staff_id": case.actor, "title": "合成", "event_date": DAY, "kind": "core.training",
                                   "start_time": "10:00", "end_time": "11:00"}, actor=case.actor)
    with homecare_store.transaction(db):
        homecare_meetings.create_tx(db, registry, case.a, {
            "kind": "core.care_team_meeting", "meeting_date": DAY, "start_time": "13:00", "end_time": "14:00",
            "travel_before": 15, "travel_after": 30, "staff_ids": [case.actor]}, actor=case.actor)
    case.visit(case.b, "16:00", minutes=45)
    slots = {}
    for name, kind, minutes in (("qualified", "pharmacy.home_visit", 60), ("any_staff", "core.other", 60),
                                ("long", "pharmacy.home_visit", 120)):
        found = schedule.free_slots(db, registry, DAY, minutes, kind=kind)["staff"]
        slots[name] = {{case.actor: "pharmacist", case.clerk: "clerk"}[staff]: [[w["start"], w["end"]] for w in windows]
                       for staff, windows in found.items()}
    more = [case.person(f"合成 追加{n}", EAST) for n in range(4)]
    plan = proposals.propose(db, registry, DAY, more, case.actor, "pharmacy.home_visit", depart_time="09:30",
                             origin=(34.0, 135.0))
    put(db, "staff_availability", staff_id=case.clerk, weekdays="0", start_time="00:00", end_time="23:59", daily_target=8)
    visits.create(db, registry, {"visit_date": "2026-12-20", "kind": "core.other", "patient_id": case.a,
                                 "start_time": "23:30", "staff_id": case.clerk}, actor=case.actor)
    night = schedule.free_slots(db, registry, DAY, 1, staff_ids=[case.clerk])["staff"][case.clerk]
    return {"slots": slots, "proposed": [[row["start_time"], row["end_time"]] for row in plan["items"]],
            "left": [[reason["code"] for reason in row["reasons"]] for row in plan["unplaceable"]],
            "after_midnight": [[w["start"], w["end"]] for w in night]}


def staff_change(case):
    """Warnings stay warnings: the same facts never refuse a registered visit or a change of its staff member."""
    db, registry = case.db, case.registry
    put(db, "patient_preferences", patient_id=case.a, preferred_weekdays="1", preferred_start="10:00", preferred_end="11:00")
    put(db, "staff_availability", staff_id=case.clerk, weekdays="1", start_time="09:00", end_time="17:00", daily_target=1)
    vid = case.visit(case.a, "17:30", minutes=30)

    def warned():
        return [row["code"] for row in schedule.planned_visit_warnings(db, registry, visits.visit(db, vid))]
    out = {"pharmacist": warned()}
    visits.update(db, registry, vid, {"staff_id": case.clerk}, actor=case.actor, expected_version=1)
    out["clerk"] = warned()
    return out


def confirming(case):
    """A wish or an absence recorded after the proposal stops the entire batch; unchanged input is written."""
    db, registry, out = case.db, case.registry, {}
    def wish(pid, **values):
        put(db, "patient_preferences", patient_id=pid, **values)

    for name, change in (("unchanged", lambda pid: None), ("wish_day", lambda pid: wish(pid, preferred_weekdays="4")),
                         ("wish_time", lambda pid: wish(pid, preferred_start="16:00")),
                         ("absence", lambda pid: away(case, pid))):
        pid = case.person("合成 " + name, EAST)
        plan = proposals.propose(db, registry, DAY, [pid], case.actor, "pharmacy.home_visit", minutes=30)
        change(pid)
        try:
            proposals.confirm(db, registry, plan, actor=case.actor)
            out[name] = "saved"
        except homecare_store.Conflict as refused:
            out[name] = str(refused)
    return out


def _route(case, plan):
    names = dict(case.db.execute("SELECT patient_id,name FROM patients").fetchall())
    return {"stops": [[stop["patient_name"] if stop["patient_id"] else "合同", stop["arrival"], stop["finish"],
                       stop["outside_preference"]] for stop in plan["stops"]],
            "left": sorted([names[row["patient_id"]], row["reason"]] for row in plan["excluded"])}


def route_reasons(case):
    """Reasons and times of a day route: the first reason of a visit, wishes and a time already promised."""
    who, db = people(case), case.db
    for name, start in (("ok", None), ("paused", None), ("absent", "09:30"), ("wrong_day", None), ("too_early", None),
                        ("booked", "14:00"), ("combined", None), ("no_place", None)):
        case.visit(who[name], start, minutes=30)
    promised = case.person("合成 promised", EAST)
    put(db, "patient_preferences", patient_id=promised, preferred_weekdays="1", preferred_end="12:00")
    vid = case.visit(promised, "16:00", minutes=30)
    visits.update(db, case.registry, vid, {"time_confirmed": True}, actor=case.actor, expected_version=1)
    case.errand(case.a)
    out = {"working": _route(case, case.plan())}
    case.residence(case.a, case.b)
    put(db, "patient_preferences", patient_id=case.a, preferred_end="15:00")
    put(db, "patient_preferences", patient_id=case.b, preferred_start="14:00")
    for pid in (case.a, case.b):
        case.visit(pid, "14:30", minutes=20)
    out["shared"] = _route(case, case.plan())
    # A kind of a module that is no longer enabled, then a day off and a lost qualification.
    db.execute("UPDATE visits SET kind='nursing.home_visit' WHERE patient_id=?", (who["ok"],))
    out["unknown_kind"] = _route(case, case.plan())
    put(db, "staff_availability", staff_id=case.actor, weekdays="1", start_time="09:00", end_time="18:00", daily_target=8)
    out["day_off"] = _route(case, case.plan())
    db.execute("UPDATE staff_qualifications SET code='core.clerk' WHERE staff_id=?", (case.actor,))
    out["day_off_unqualified"] = _route(case, case.plan())
    return out


def candidate_days(case):
    """Candidate days, their reasons and the substitute, and an urgent visit added to the same day."""
    db, registry = case.db, case.registry
    other = records.create(db, "staff", {"name": "合成 代行", "qualifications": ["pharmacy.pharmacist"]},
                           actor=case.actor, registry=registry)["staff_id"]
    put(db, "staff_availability", staff_id=case.actor, weekdays="0,1,2", start_time="09:00", end_time="12:00", daily_target=8)
    who = {}
    for name, days, wish in (("free", 6, {}), ("wish_day", 6, {"preferred_weekdays": "1"}),
                             ("wish_time", 6, {"preferred_start": "10:30", "preferred_end": "11:35"}),
                             ("substitute", 6, {"preferred_start": "14:00"}), ("never", 6, {"preferred_weekdays": "6"}),
                             ("absent", 6, {}), ("due", 0, {})):
        pid = who[name] = case.person("合成 " + name, EAST)
        team.assign(db, registry, pid, case.actor, "pharmacy.primary_pharmacist", expected_assignments=[], actor=case.actor)
        prescriptions.create(db, {"patient_id": pid, "issued_on": DAY, "lines": [
            line(days=days or 1, started_on=DAY if days else "2026-12-20")]}, actor=case.actor)
        if wish:
            put(db, "patient_preferences", patient_id=pid, **wish)
    away(case, who["absent"])
    names = {pid: name for name, pid in who.items()}
    body = {"staff": case.actor, "module": "pharmacy", "minutes": 60}
    found = case.call("route.candidates", **body)
    out = {"days": {names[row["patient_id"]]: [row["day"], row["reason"], row.get("short_notice"),
                                                row.get("alternative", {}).get("day")] for row in found["items"]},
           "substitute_is_other": {
               row["alternative"]["staff_id"] for row in found["items"] if "alternative" in row} == {other}}
    case.visit(who["wish_day"], "09:30", minutes=30)
    for name in ("free", "never", "absent"):
        plan = case.call("route.suggest", **body, urgent_patient_id=who[name], urgent_minutes=30,
                         options={"mode": "estimate"})
        out["urgent_" + name] = {**_route(case, plan), "can_apply": plan["can_apply"]}
    return out


class PlacementRecordTest(VisitMapCase):
    """The recorded answers of every planner for the same synthetic day, taken before they shared one evaluator."""
    maxDiff = None

    def setUp(self):
        super().setUp()
        clock = patch.object(visits, "site_now", side_effect=lambda: datetime.fromisoformat(DAY + "T07:30:00+09:00"))
        clock.start()
        self.addCleanup(clock.stop)

    def test_proposal_reasons(self):
        self.assertEqual(proposal_reasons(self),
            {"pharmacist": {"placed": {"ok": ["09:00", "10:00"]},
                            "left": {"paused": ["patient_inactive"],
                                     "absent": ["patient_absent"],
                                     "wrong_day": ["preference_day"],
                                     "booked": ["already_planned"],
                                     "combined": ["patient_inactive", "patient_absent", "preference_day"],
                                     "no_place": ["no_location"],
                                     "unknown": ["patient_inactive"],
                                     "too_early": ["time_insufficient"]}},
             "unqualified_off_duty": {"placed": {},
                                      "left": {"ok": ["staff_unavailable", "staff_unqualified"],
                                               "paused": ["patient_inactive", "staff_unavailable", "staff_unqualified"],
                                               "absent": ["patient_absent", "staff_unavailable", "staff_unqualified"],
                                               "wrong_day": ["preference_day", "staff_unavailable", "staff_unqualified"],
                                               "too_early": ["staff_unavailable", "staff_unqualified"],
                                               "booked": ["already_planned", "staff_unavailable", "staff_unqualified"],
                                               "combined": ["patient_inactive", "patient_absent", "preference_day",
                                                            "staff_unavailable", "staff_unqualified"],
                                               "no_place": ["no_location", "staff_unavailable", "staff_unqualified"],
                                               "unknown": ["patient_inactive"]}}})

    def test_day_and_slots(self):
        self.assertEqual(day_and_slots(self),
            {"slots": {"qualified": {"pharmacist": [["09:00", "10:00"], ["11:00", "12:45"], ["14:30", "16:00"],
                                                    ["16:45", "18:00"]]},
                       "any_staff": {"pharmacist": [["09:00", "10:00"], ["11:00", "12:45"], ["14:30", "16:00"],
                                                    ["16:45", "18:00"]],
                                     "clerk": [["09:00", "18:00"]]},
                       "long": {}},
             "proposed": [["11:00", "12:00"], ["14:30", "15:30"], ["16:45", "17:45"]],
             "left": [["time_insufficient"]],
             "after_midnight": [["00:30", "23:59"]]})

    def test_staff_change(self):
        self.assertEqual(staff_change(self),
            {"pharmacist": ["outside_preferred_day", "after_preferred_hours"],
             "clerk": ["outside_working_day", "outside_working_hours", "outside_preferred_day", "after_preferred_hours"]})

    def test_confirming(self):
        self.assertEqual(confirming(self),
            {"unchanged": "saved", "wish_day": "batch_stale", "wish_time": "batch_stale", "absence": "batch_stale"})

    def test_route_reasons(self):
        self.assertEqual(route_reasons(self),
            {"working": {"stops": [["合成 booked", "13:45", "14:15", False], ["合成 ok", "14:15", "14:45", False],
                                   ["合成 promised", "16:00", "16:30", True]],
                         "left": [["合成 <患者> 1", "manual_destination"], ["合成 absent", "absent"], ["合成 combined", "absent"],
                                  ["合成 no_place", "missing"], ["合成 paused", "inactive"], ["合成 too_early", "availability"],
                                  ["合成 wrong_day", "availability"]]},
             "shared": {"stops": [["合成 booked", "13:45", "14:15", False], ["合同", "14:15", "14:55", False],
                                  ["合成 ok", "14:55", "15:25", False], ["合成 promised", "16:00", "16:30", True]],
                        "left": [["合成 <患者> 1", "manual_destination"], ["合成 absent", "absent"], ["合成 combined", "absent"],
                                 ["合成 no_place", "missing"], ["合成 paused", "inactive"], ["合成 too_early", "availability"],
                                 ["合成 wrong_day", "availability"]]},
             "unknown_kind": {"stops": [["合成 booked", "13:45", "14:15", False], ["合同", "14:15", "14:55", False],
                                        ["合成 promised", "16:00", "16:30", True]],
                              "left": [["合成 <患者> 1", "manual_destination"], ["合成 absent", "absent"],
                                       ["合成 combined", "absent"], ["合成 no_place", "missing"], ["合成 ok", "unqualified"],
                                       ["合成 paused", "inactive"], ["合成 too_early", "availability"],
                                       ["合成 wrong_day", "availability"]]},
             "day_off": {"stops": [],
                         "left": [["合成 <患者> 1", "manual_destination"], ["合成 <患者> 1", "outside_work"],
                                  ["合成 <患者> 2", "outside_work"], ["合成 absent", "absent"], ["合成 booked", "outside_work"],
                                  ["合成 combined", "absent"], ["合成 no_place", "outside_work"], ["合成 ok", "unqualified"],
                                  ["合成 paused", "inactive"], ["合成 promised", "outside_work"],
                                  ["合成 too_early", "outside_work"], ["合成 wrong_day", "outside_work"]]},
             "day_off_unqualified": {"stops": [],
                                     "left": [["合成 <患者> 1", "manual_destination"], ["合成 <患者> 1", "unqualified"],
                                              ["合成 <患者> 2", "unqualified"], ["合成 absent", "absent"],
                                              ["合成 booked", "unqualified"], ["合成 combined", "absent"],
                                              ["合成 no_place", "unqualified"], ["合成 ok", "unqualified"],
                                              ["合成 paused", "inactive"], ["合成 promised", "unqualified"],
                                              ["合成 too_early", "unqualified"], ["合成 wrong_day", "unqualified"]]}})

    def test_candidate_days(self):
        self.assertEqual(candidate_days(self),
            {"days": {"due": [None, "due", None, None],
                      "wish_time": ["2026-12-23", None, False, None],
                      "free": ["2026-12-23", None, False, None],
                      "wish_day": ["2026-12-22", None, False, None],
                      "substitute": [None, "no_slot", None, "2026-12-25"],
                      "never": [None, "no_slot", None, None],
                      "absent": [None, "no_slot", None, None]},
             "substitute_is_other": True,
             "urgent_free": {"stops": [["合成 free", "10:05", "10:35", False]],
                             "left": [["合成 wish_day", "window"]],
                             "can_apply": False},
             "urgent_never": {"stops": [],
                              "left": [["合成 never", "availability"], ["合成 wish_day", "window"]],
                              "can_apply": False},
             "urgent_absent": {"stops": [],
                               "left": [["合成 absent", "absent"], ["合成 wish_day", "window"]],
                               "can_apply": False}})
