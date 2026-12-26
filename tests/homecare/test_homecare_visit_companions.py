"""同行の職員（#1188）: 登録と検査、予定チェック・空き・ルートでの拘束、件数は1件のまま、取消しと退職 — 完全合成。"""
from datetime import date
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_availability
import homecare_catalog
import homecare_checks
import homecare_facilities as facilities
import homecare_history
import homecare_local_route
import homecare_modules
import homecare_records as records
import homecare_rounds
import homecare_route_candidates
import homecare_schedule as schedule
import homecare_stats
import homecare_store
import homecare_testkit as testkit
import homecare_urgent
import homecare_visit_batches as batches
import homecare_visits as visits

REGISTRY = testkit.REGISTRY
KIND = "pharmacy.home_visit"
DAY = "2027-01-05"  # Tuesday


@pytest.fixture
def world(db):
    lead = testkit.first_staff(db, name="合成 主担当")["staff_id"]
    mate = testkit.staff(db, lead, "合成 同行")["staff_id"]
    return db, lead, mate, [testkit.patient(db, lead, name=f"合成 患者{n}")["patient_id"] for n in range(3)]


def _visit(db, actor, patient, start="10:00", *, staff=None, going=(), day=DAY, **values):
    return visits.create(db, REGISTRY, {
        "patient_id": patient, "staff_id": actor if staff is None else staff, "kind": KIND, "visit_date": day,
        "start_time": start, **({"companions": [{"staff_id": member} for member in going]} if going else {}), **values},
        actor=actor)


def _edit(db, actor, visit, **values):
    return visits.update(db, REGISTRY, visit["visit_id"], values, expected_version=visit["version"], actor=actor)


def _windows(db, member, **values):
    found = schedule.free_slots(db, REGISTRY, DAY, 30, staff_ids=[member], include_empty=True, **values)["staff"][member]
    return [(row["start"], row["end"]) for row in found]


def _findings(db, rule, **values):
    return [row for row in homecare_checks.run(db, REGISTRY, DAY, "2027-01-11", **values)["findings"] if row["rule"] == rule]


def _route(db, member):
    return homecare_local_route.snapshot(db, REGISTRY, SimpleNamespace(), DAY, member, member, "all", None)


def test_companions_are_kept_edited_and_removed_without_touching_the_visit_itself(world):
    db, lead, mate, (one, *_rest) = world
    made = visits.create(db, REGISTRY, {"patient_id": one, "staff_id": lead, "kind": KIND, "visit_date": DAY,
        "start_time": "10:00", "companions": [{"staff_id": mate, "role": " 記録 "}]}, actor=lead)
    assert made["companions"] == [{"staff_id": mate, "role": "記録", "name": "合成 同行"}]
    listed = (visits.visit(db, made["visit_id"]), *visits.for_day(db, DAY), *visits.for_patient(db, one),
              *visits.upcoming(db, one, DAY))
    assert len(listed) == 4 and all(row["companions"] == made["companions"] for row in listed)
    # An edit that does not name them leaves them alone.
    noted = _edit(db, lead, made, note="合成")
    assert noted["companions"] == made["companions"]
    alone = _edit(db, lead, noted, status="done", actual_start_time="10:05", actual_end_time="10:40")
    removed = _edit(db, lead, alone, companions=[])
    assert "companions" not in removed and removed["version"] == alone["version"] + 1
    changed = {key for key in alone if key != "companions" and alone[key] != removed[key]}
    assert changed == {"version", "updated_at"}
    last = homecare_history.of_visit(db, made["visit_id"])["items"][0]
    assert last["fields"] == [{"field": "同行の職員", "before": "合成 同行（記録）", "after": None}]


@pytest.mark.parametrize("companions", [
    "2", {"staff_id": 2}, [2], [{}], [{"staff_id": "2"}], [{"staff_id": True}], [{"staff_id": 999}],
    [{"staff_id": 1}], [{"staff_id": 2}, {"staff_id": 2}], [{"staff_id": 2, "name": "合成"}],
    [{"staff_id": 2, "role": "あ" * 51}], [{"staff_id": 2, "role": 1}], [{"staff_id": [2]}]])
def test_unusable_companions_are_refused_and_nothing_is_written(world, companions):
    db, lead, mate, (one, *_rest) = world
    assert (lead, mate) == (1, 2)
    with pytest.raises(records.InvalidFields) as refused:
        _visit(db, lead, one, companions=companions)
    assert refused.value.fields == ["companions"]
    assert db.execute("SELECT (SELECT count(*) FROM visits)+(SELECT count(*) FROM visit_staff)").fetchone()[0] == 0


def test_a_retired_companion_stays_but_is_not_added_and_the_visit_cannot_pass_to_a_companion(world):
    db, lead, mate, (one, two, _three) = world
    held, other = _visit(db, lead, one, going=[mate]), _visit(db, lead, two, "13:00")
    with pytest.raises(records.InvalidFields) as refused:
        _edit(db, lead, held, staff_id=mate)
    assert refused.value.fields == ["companions"]
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (mate,))
    assert _edit(db, lead, held, note="合成")["companions"][0]["staff_id"] == mate
    with pytest.raises(records.InvalidFields):
        _edit(db, lead, other, companions=[{"staff_id": mate}])


def test_a_companions_other_visit_event_and_meeting_show_in_the_checks_and_warnings(world):
    import homecare_meetings
    db, lead, mate, (one, two, three) = world
    own = _visit(db, lead, two, "10:30", staff=mate)
    event = schedule.create(db, REGISTRY, {"staff_id": mate, "kind": "core.training", "event_date": DAY,
                                           "start_time": "10:15", "end_time": "10:45", "title": "合成研修"}, actor=lead)
    with homecare_store.transaction(db):
        homecare_meetings.create_tx(db, REGISTRY, three, {"kind": "core.discharge_conference", "meeting_date": DAY,
            "staff_ids": [mate], "start_time": "10:50", "end_time": "11:10"}, actor=lead)
    assert _findings(db, "staff_time_overlap") == []
    answer = homecare_api.write(db, "visit.create", {"actor": lead, "values": {
        "patient_id": one, "staff_id": lead, "kind": KIND, "visit_date": DAY, "start_time": "10:00",
        "companions": [{"staff_id": mate}]}}, registry=REGISTRY, allowed=None)
    joint = answer["record"]
    assert [(row["code"], row["staff_id"]) for row in answer["warnings"]] == [
        ("companion_unavailable", mate), ("companion_meeting_overlap", mate), ("companion_visit_overlap", mate)]
    assert all("合成 同行" in row["label"] for row in answer["warnings"]) and "合成 患者" not in str(answer["warnings"])
    overlap, = _findings(db, "staff_time_overlap")
    assert overlap["detail"]["staff_id"] == mate and set(overlap["visits"]) == {joint["visit_id"], own["visit_id"]}
    for rule, prefix in (("staff_event_overlap", "event"), ("staff_meeting_overlap", "meeting")):
        found = {row["target_key"]: row["detail"] for row in _findings(db, rule)}
        assert f"{prefix}:{joint['visit_id']}" not in found, "the visit's own staff member is free"
        assert found[f"{prefix}:{joint['visit_id']}:{mate}"]["staff_id"] == mate
    # The same rule read from the event finds the visit gone along on.
    assert joint["visit_id"] in [row["visit_id"] for row in schedule.event_conflicts(db, REGISTRY, event)]
    # The finding of a companion is accepted and restored like any other.
    target = next(row for row in _findings(db, "staff_event_overlap") if row["target_key"].endswith(f":{mate}"))
    homecare_checks.dismiss(db, target["rule"], target["target_key"], target["fingerprint"], note="", actor=lead)
    assert target["target_key"] not in [row["target_key"] for row in _findings(db, "staff_event_overlap")]


def test_an_untimed_visit_collides_with_a_companions_day_off(world):
    db, lead, mate, (one, *_rest) = world
    schedule.create(db, REGISTRY, {"staff_id": mate, "kind": "core.leave", "event_date": DAY, "all_day": True,
                                   "title": "休み"}, actor=lead)
    made = _visit(db, lead, one, None, going=[mate])
    finding, = _findings(db, "staff_event_overlap")
    assert finding["target_key"] == f"event:{made['visit_id']}:{mate}"
    assert homecare_checks.run(db, REGISTRY, DAY, DAY)["undecidable"]["no_start_time"] == 1


def test_free_time_holds_everyone_who_goes(world):
    db, lead, mate, (one, *_rest) = world
    made = _visit(db, lead, one, planned_minutes=45, going=[mate])
    assert _windows(db, lead) == _windows(db, mate) == [("09:00", "10:00"), ("10:45", "18:00")]
    assert _windows(db, mate, moving_visit=made["visit_id"]) == [("09:00", "18:00")]
    done = _edit(db, lead, made, status="done", actual_start_time="10:00", actual_end_time="11:00")
    assert _windows(db, mate, include_done=True) == [("09:00", "10:00"), ("11:00", "18:00")]
    _edit(db, lead, done, companions=[])
    assert _windows(db, mate, include_done=True) == [("09:00", "18:00")]


def test_the_times_offered_for_a_joint_visit_say_when_a_companion_is_taken(world):
    db, lead, mate, (first, second, _) = world
    joint = _visit(db, lead, first, going=[mate])
    alone = _visit(db, lead, second, "15:00")
    _visit(db, mate, second, "13:00", planned_minutes=45)

    def read(visit, **params):
        return homecare_api.read(db, "visit-move-slots", {"id": str(visit["visit_id"]), **params}, registry=REGISTRY)

    reply = read(joint)
    assert reply["companion_busy"] == [[DAY, 13 * 60, 13 * 60 + 45]], "動かす訪問そのものは、重なりに数えない"
    assert reply["slots"]["staff"][lead] and "合成" not in str(reply["companion_busy"])
    assert read(joint, day="2027-01-06")["companion_busy"] == []
    assert read(joint, day="2027-01-04", days="7")["companion_busy"] == reply["companion_busy"]
    assert "companion_busy" not in read(alone), "同行のいない訪問の応答は変えない"


def test_a_joint_visit_is_one_visit_but_loads_both_people(world):
    db, lead, mate, (one, *_rest) = world
    _visit(db, lead, one, going=[mate])
    week = visits.week(db, "2027-01-04", by_staff=True)[1]
    assert (week["planned"], week["by_staff"]) == (1, {str(lead): {"planned": 1}})
    assert len(visits.for_day(db, DAY)) == 1
    assert _findings(db, "staff_time_overlap") == _findings(db, "patient_same_day") == []
    assert [homecare_availability.planned_count(db, member, DAY) for member in (lead, mate)] == [1, 1]
    load = {row["staff_id"]: row["visits_that_day"] for row in homecare_urgent.staffing(db, REGISTRY, DAY)["proposals"]}
    assert load == {lead: 1, mate: 1}
    items = homecare_stats._staff_load(db, REGISTRY, date.fromisoformat(DAY))["items"]
    assert {row["staff_id"]: row["week_count"] for row in items} == {lead: 1, mate: 1}
    left = records.staff_offboarding_summary(db, mate, today=DAY, registry=REGISTRY)
    assert left["upcoming_visits"] == 1


def test_the_weekly_load_counts_a_round_once_and_the_forty_visit_check_only_the_lead(world):
    db, lead, mate, (one, two, three) = world
    home = facilities.create_facility(db, {"name": "合成ホーム"}, actor=lead)["facility_id"]
    for patient in (one, two):
        facilities.start_residency(db, {"patient_id": patient, "facility_id": home, "started_on": "2027-01-01"}, actor=lead)
    made = homecare_rounds.create(db, REGISTRY, {"facility_id": home, "staff_id": lead, "round_date": DAY, "start_time": "10:00",
                                                 "kind": KIND}, actor=lead)
    for visit in made["visits"]:
        _edit(db, lead, visit, companions=[{"staff_id": mate}])
    # The companion's own visit in the same round is still the one round.
    db.execute("UPDATE visits SET staff_id=? WHERE visit_id=?", (mate, made["visits"][0]["visit_id"]))
    db.execute("DELETE FROM visit_staff WHERE visit_id=?", (made["visits"][0]["visit_id"],))
    db.commit()
    _visit(db, lead, three, "14:00", going=[mate])
    week = ("2027-01-04", "2027-01-10")
    assert homecare_stats._staff_counts(db, week, joined=True) == {lead: 2, mate: 2}
    assert homecare_stats._staff_counts(db, week) == {lead: 2, mate: 1}
    assert homecare_stats._staff_counts(db, week, {KIND}) == {lead: 2, mate: 1}


def test_a_route_keeps_the_time_of_a_visit_gone_along_on(world):
    db, lead, mate, (one, two, _three) = world
    second = testkit.staff(db, lead, "合成 別の薬剤師", ("pharmacy.pharmacist",))["staff_id"]
    before = _route(db, second)
    made = _visit(db, lead, one, planned_minutes=30, going=[second])
    after = _route(db, second)
    assert (before["busy"], after["busy"]) == ([], [(36000, 37800)])
    assert after["jobs"] == [] and made["visit_id"] not in after["sources"]
    assert before["version"] != after["version"]


def _preview(db, **params):
    return homecare_api.read(db, "visit-move-preview", {name: str(value) for name, value in params.items()},
                             registry=REGISTRY, mcs_patients=[])


def _tokens(shown):
    return {"expected_day_token": shown["day_token"], "expected_warning_token": shown["warning_token"]}


def test_the_check_before_saving_knows_who_would_go_along(world):
    db, lead, mate, (one, two, _three) = world
    _visit(db, lead, two, "10:10", staff=mate)
    slot = {"patient": one, "visit_date": DAY, "staff_id": lead, "start_time": "10:00"}
    alone, joint = _preview(db, **slot), _preview(db, **slot, companions=mate)
    assert "companion_visit_overlap" not in [row["code"] for row in alone["warnings"]]
    assert "companion_visit_overlap" in [row["code"] for row in joint["warnings"]]
    body = {"actor": lead, "values": {"patient_id": one, "staff_id": lead, "kind": KIND, "visit_date": DAY,
                                      "start_time": "10:00", "companions": [{"staff_id": mate}]}}
    with pytest.raises(records.Conflict):
        homecare_api.write(db, "visit.create", {**body, **_tokens(alone)}, registry=REGISTRY, allowed=None)
    made = homecare_api.write(db, "visit.create", {**body, **_tokens(joint)}, registry=REGISTRY, allowed=None)["record"]
    # Left out, those already on the visit stay; "none" is the visit without them.
    assert "companion_visit_overlap" in [row["code"] for row in _preview(db, id=made["visit_id"])["warnings"]]
    cleared = _preview(db, id=made["visit_id"], companions="none")
    assert "companion_visit_overlap" not in [row["code"] for row in cleared["warnings"]]
    with pytest.raises(records.InvalidFields) as refused:
        _preview(db, id=made["visit_id"], staff_id=mate)
    assert refused.value.fields == ["companions"]
    for unusable in (f"{mate},{mate}", lead, 999, "", "x", f"{mate},"):
        with pytest.raises(ValueError):
            _preview(db, id=made["visit_id"], companions=unusable)
    assert visits.visit(db, made["visit_id"])["version"] == made["version"]


def test_the_map_shows_a_companions_visits_and_still_matches_their_route(world):
    db, lead, mate, (one, two, _three) = world
    _visit(db, lead, one, going=[mate])

    def shown(member):
        answer = homecare_api.write(db, "route.map", {"actor": lead, "date": DAY, "staff": member}, registry=REGISTRY,
                                    allowed=None, route_settings=SimpleNamespace())
        return [(item["visits"], item.get("joined")) for item in answer["items"]], answer["map_version"]

    def routed(member):
        return homecare_local_route.snapshot(db, REGISTRY, SimpleNamespace(), DAY, lead, member, "all", None)["map_version"]
    assert shown(mate) == ([(1, 1)], routed(mate)) and shown(lead) == ([(1, None)], routed(lead))
    _visit(db, lead, two, "13:00", staff=mate)
    places, version = shown(mate)
    assert sorted(places, key=str) == [(1, 1), (1, None)] and version == routed(mate)
    # In one building the places are one: the resident only gone along to must not change what the route compares.
    home = facilities.create_facility(db, {"name": "合成施設", "address": "合成市1"}, actor=lead)["facility_id"]
    for resident in (one, two):
        facilities.start_residency(db, {"patient_id": resident, "facility_id": home, "started_on": "2026-01-01"}, actor=lead)
    assert shown(mate) == ([(2, 1)], routed(mate)) and shown(lead) == ([(1, None)], routed(lead))


def test_one_persons_printed_day_holds_the_visits_they_go_along_on(world):
    db, lead, mate, (one, two, _three) = world
    joint, own = _visit(db, lead, one, going=[mate]), _visit(db, lead, two, "13:00", staff=mate)

    def printed(expected, **scope):
        body = {"actor": lead, "report": "daily-visits", "format": "print", "scope": {"date": DAY, **scope},
                "expected_visits": [{"visit_id": row["visit_id"], "version": row["version"]} for row in expected]}
        return [row[4] for row in homecare_api.write(db, "output", body, registry=REGISTRY, allowed=None)["rows"]]
    assert printed([joint, own], staff_id=mate) == ["合成 主担当（同行 合成 同行）", "合成 同行"]
    assert printed([joint], staff_id=lead) == ["合成 主担当（同行 合成 同行）"]
    assert printed([joint, own]) == ["合成 主担当（同行 合成 同行）", "合成 同行"], "one row for a joint visit"
    with pytest.raises(records.Conflict):
        printed([own], staff_id=mate)


def test_a_proposal_neither_assigns_nor_moves_a_visit_others_go_along_on(world):
    db, lead, mate, (one, two, _three) = world
    for patient, going in ((one, [mate]), (two, [])):
        visits.create(db, REGISTRY, {"patient_id": patient, "kind": KIND, "visit_date": DAY,
                                     "companions": [{"staff_id": member} for member in going]}, actor=lead)
    offered = homecare_route_candidates.unassigned(db, None, DAY, REGISTRY)
    assert [row["patient_id"] for row in offered] == [two]
    row, item = visits.for_day(db, DAY)[1], {"key": "p-1", "facility_id": None, "position": None, "walk_minutes": 0}
    draft = {"flexible": True, "joint": "合成", "urgent": (), "buffer": 5}
    rules = schedule.VisitRules(db)
    for going, locked in ((None, False), ([{"staff_id": mate, "role": "", "name": "合成 同行"}], True)):
        planned = {**row, "start_time": "10:00", **({"companions": going} if going else {})}
        assert homecare_local_route._job(db, [(planned, item)], 1, draft, (), rules, set())["locked"] is locked


def test_undoing_a_batch_restores_who_went_and_checks_that_they_are_still_here(world):
    db, lead, mate, (one, *_rest) = world
    made = _visit(db, lead, one, going=[mate])

    def drop(visit):
        return batches.apply(db, REGISTRY, "core.reassign", [{"op": "update", "visit_id": visit["visit_id"],
            "expected_version": visit["version"], "values": {"companions": []}}], actor=lead)["batch"]["batch_id"]
    batches.revert(db, REGISTRY, drop(made), actor=lead)
    restored = visits.visit(db, made["visit_id"])
    assert [row["staff_id"] for row in restored["companions"]] == [mate]
    batch_id = drop(restored)
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (mate,))
    assert [row["skip_reason"] for row in batches.revert_plan(db, REGISTRY, batch_id)["items"]] == [
        "restore_staff_unavailable"]


def test_a_round_does_not_carry_the_companions_of_another_visit(world):
    import homecare_facilities as facilities
    import homecare_rounds as rounds
    db, lead, mate, (one, *_rest) = world
    _visit(db, lead, one, "08:00", going=[mate])
    facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=lead)["facility_id"]
    facilities.start_residency(db, {"patient_id": one, "facility_id": facility, "started_on": "2026-12-01"}, actor=lead)
    rounds.create(db, REGISTRY, {"facility_id": facility, "round_date": DAY, "kind": KIND, "staff_id": lead,
                                 "start_time": "14:00"}, actor=lead)
    made, = [row for row in visits.for_day(db, DAY) if row["round_id"]]
    assert "companions" not in made
    _edit(db, lead, made, companions=[{"staff_id": mate}])
    parent = rounds.round_row(db, made["round_id"])
    with pytest.raises(records.InvalidFields) as refused:
        rounds.update(db, REGISTRY, made["round_id"], {"staff_id": mate}, expected_version=parent["version"], actor=lead)
    assert refused.value.fields == [f"patient:{one}", "staff_companion"]
    assert rounds.round_row(db, made["round_id"]) == parent
    moved = rounds.update(db, REGISTRY, made["round_id"], {"start_time": "15:00"},
                          expected_version=parent["version"], actor=lead)
    assert (moved["staff_id"], moved["start_time"]) == (lead, "15:00")


def test_a_ledger_from_before_the_table_still_reads_and_other_failures_do_not_pass_for_it(world):
    db, lead, _mate, (one, *_rest) = world
    _visit(db, lead, one)
    db.execute("ALTER TABLE visit_staff RENAME COLUMN role TO former")
    with pytest.raises(sqlite3.OperationalError):
        visits.for_day(db, DAY)
    db.execute("DROP TABLE visit_staff")
    row, = visits.for_day(db, DAY)
    assert "companions" not in row


# --- a second profession that asks for a qualification of those who go along ----------------------------------------

def _nursing(**slots):
    return homecare_modules.Module("nursing", "合成職種", qualifications={"nursing.nurse": "合成看護職", "nursing.aide": "合成補助"},
                                   visit_kinds={"nursing.visit": "合成の訪問", "nursing.other": "合成の別の訪問"}, **slots)


def test_companion_requires_applies_to_done_visits_of_the_declared_kind_only(world, monkeypatch):
    db, lead, mate, (one, *_rest) = world
    registry = homecare_modules.Registry([homecare_catalog.AVAILABLE["pharmacy"], _nursing(
        companion_requires={"nursing.visit": ("nursing.aide", "nursing.nurse")})])

    def save(kind, status="done"):
        return visits.create(db, registry, {"patient_id": one, "staff_id": lead, "kind": kind, "visit_date": DAY,
                                            "status": status, "companions": [{"staff_id": mate}]}, actor=lead)
    planned = save("nursing.visit", "planned")
    save("nursing.other")
    with pytest.raises(ValueError, match="visit_not_qualified"):
        save("nursing.visit")
    with pytest.raises(ValueError, match="visit_not_qualified"):
        visits.update(db, registry, planned["visit_id"], {"status": "done"}, expected_version=1, actor=lead)
    aide = records.create(db, "staff", {"name": "合成 補助", "qualifications": ["nursing.aide"]}, actor=lead,
                          registry=registry)["staff_id"]
    done = visits.update(db, registry, planned["visit_id"], {"status": "done", "companions": [{"staff_id": aide}]},
                         expected_version=1, actor=lead)
    assert done["status"] == "done"


def test_companion_requires_names_its_own_kinds_and_employed_qualifications():
    assert homecare_modules.Registry([_nursing()]).companion_requires == {}
    with pytest.raises(ValueError, match="does not declare"):
        _nursing(companion_requires={"core.other": ("nursing.aide",)})
    with pytest.raises(ValueError, match="unknown qualification"):
        homecare_modules.Registry([_nursing(companion_requires={"nursing.visit": ("pharmacy.pharmacist",)})])
