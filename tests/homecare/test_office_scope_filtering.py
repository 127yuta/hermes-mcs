"""#1206: office-wide core reads drop out-of-scope patient rows in a restricted launch,
while the whole office keeps every row — fully synthetic."""
from datetime import date, datetime, timedelta, timezone
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_facilities as facilities
import homecare_links as links
import homecare_meetings as meetings
import homecare_records as records
import homecare_store
import homecare_team
import homecare_testkit
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=9))).date().isoformat()

ROOMS = [{"project_id": 11, "patient_name": "合成 中", "project_type": "patient"},
         {"project_id": 12, "patient_name": "合成 外", "project_type": "patient"},
         {"project_id": 13, "patient_name": None, "project_type": "patient"}]


@pytest.fixture
def world(db):
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    inside = records.create(db, "patient", {"name": "合成 中", "kana": "ゴウセイ ナカ", "phone": "0"},
                            actor=actor, registry=REGISTRY)["patient_id"]
    outside = records.create(db, "patient", {"name": "合成 外", "kana": "ゴウセイ ソト", "phone": "0"},
                             actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    return db, actor, inside, outside


def _read(db, route, params, allowed):
    return homecare_api.read(db, route, params, registry=REGISTRY, allowed=allowed,
                             mcs_patients=lambda: ROOMS)


def _visit(db, actor, pid, day=TODAY):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": day, "start_time": "09:00", "status": "planned"}, actor=actor)


def test_day_visit_lists_drop_out_of_scope_rows(world):
    db, actor, inside, outside = world
    for pid in (inside, outside):
        _visit(db, actor, pid)
    rows = _read(db, "visits", {"date": TODAY}, {11})["items"]
    assert rows and all(row["patient_id"] == inside for row in rows)
    office = _read(db, "visits", {"date": TODAY}, None)["items"]
    assert {row["patient_id"] for row in office} == {inside, outside}
    assert _read(db, "visits", {"date": TODAY}, {13})["items"] == []


def test_days_overview_counts_only_in_scope_visits(world):
    db, actor, inside, outside = world
    for pid in (inside, outside):
        _visit(db, actor, pid)
    days = {row["date"]: row for row in _read(db, "days", {"from": TODAY}, {11})["days"]}
    assert days[TODAY]["planned"] == 1, "件数は範囲内の患者だけを数える"
    office = {row["date"]: row for row in _read(db, "days", {"from": TODAY}, None)["days"]}
    assert office[TODAY]["planned"] == 2
    params = {"from": TODAY, "view": "staff"}
    assert _read(db, "days", params, {11})["days"][0]["by_staff"] == {str(actor): {"planned": 1}}
    assert _read(db, "days", params, {13})["days"][0]["by_staff"] == {}
    assert _read(db, "days", params, None)["days"][0]["by_staff"] == {str(actor): {"planned": 2}}
    assert _read(db, "days", {**params, "view": "badge"}, {11})["days"] == [days[TODAY]]


def test_today_overview_intersects_scopes_before_returning_only_shortcut_fields(world):
    db, actor, inside, outside = world
    homecare_team.assign(db, REGISTRY, inside, actor, "pharmacy.primary_pharmacist",
                         expected_assignments=[], actor=actor)
    for pid in (inside, outside):
        _visit(db, actor, pid)
    for status, kind in (("cancelled", "pharmacy.home_visit"), ("done", "pharmacy.home_visit"),
                         ("planned", "pharmacy.task.collection")):
        visits.create(db, REGISTRY, {"patient_id": inside, "staff_id": actor, "kind": kind, "status": status,
                                     "visit_date": TODAY, "note": "合成の記録"}, actor=actor)
    full = _read(db, "schedule", {"date": TODAY}, None)
    assert "events" in full and len(full["visits"]) == 5 and "caution_note" in full["visits"][0]
    params = {"view": "overview", "date": TODAY}
    queries = []
    db.set_trace_callback(queries.append)
    try:
        all_rows = _read(db, "schedule", params, None)
    finally:
        db.set_trace_callback(None)
    assert len([q for q in queries if q.strip().upper().startswith("SELECT")]) == 1
    assert set(all_rows) == {"visits"}
    fields = ("visit_id", "patient_id", "patient_name", "staff_id", "visit_date", "start_time", "status", "kind", "created_at", "version")
    expected = [{key: row[key] for key in fields} for row in full["visits"] if row["status"] != "cancelled"
                and not visits.is_errand(row["kind"])]
    assert [row["status"] for row in expected] == ["planned", "planned", "done"]
    expected[-1]["patient_name"] = None
    assert all_rows["visits"] == expected
    mine = {**params, "scope": "mine", "actor": str(actor)}
    assert _read(db, "schedule", mine, None)["visits"] == [expected[0], expected[2]]
    assert _read(db, "schedule", params, {12})["visits"] == [expected[1]]
    assert _read(db, "schedule", mine, {12}) == {"visits": []}
    assert _read(db, "schedule", {**params, "scope": f"person:{outside}"}, {11}) == {"visits": []}
    board = {**mine, "view": "board"}
    assert [row["visit_id"] for row in _read(db, "schedule", board, {11})["visits"]] == [expected[0]["visit_id"],
                                                                                          expected[2]["visit_id"]]
    assert _read(db, "schedule", board, {12}) == {"visits": []}
    with pytest.raises(ValueError, match="actor_required"):
        _read(db, "schedule", {**params, "scope": "mine"}, {11})
    with pytest.raises(ValueError, match="bad_request"):
        _read(db, "schedule", {**params, "view": "unknown"}, None)


def test_meetings_on_drop_out_of_scope_rows(world):
    db, actor, inside, outside = world
    colleague = homecare_testkit.staff(db, actor)["staff_id"]
    with homecare_store.transaction(db):
        for pid, staff in ((inside, [actor]), (outside, [colleague]), (inside, [])):
            meetings.create_tx(db, REGISTRY, pid, {"meeting_date": TODAY, "kind": "core.discharge_conference",
                                                   "staff_ids": staff}, actor=actor)

    # Observe the rows actually fetched, including any attendees discarded before the response.
    fetched = []
    row_factory = db.row_factory

    def observe(cursor, values):
        row = row_factory(cursor, values)
        if "staff_id" in row.keys() and "meeting_id" in row.keys():
            fetched.append(row["staff_id"])
        return row

    queries = []
    db.row_factory = observe
    db.set_trace_callback(queries.append)
    try:
        assert _read(db, "meetings-on", {"day": TODAY}, {13})["items"] == []
        assert meetings.on_day(db, TODAY, patients={str(inside)}) == []
        with pytest.raises(ValueError, match="project_not_allowed"):
            _read(db, "meetings", {"patient": outside}, {11})
        assert not any("patient_meeting_staff" in sql.lower() for sql in queries)
        rows = _read(db, "meetings-on", {"day": TODAY}, {11})["items"]
    finally:
        db.set_trace_callback(None)
        db.row_factory = row_factory
    assert sum("patient_meeting_staff" in sql.lower() for sql in queries) == 1
    assert fetched == [actor]
    assert [(row["patient_id"], row["staff_ids"]) for row in rows] == [(inside, [actor]), (inside, [])]
    office = _read(db, "meetings-on", {"day": TODAY}, None)["items"]
    assert [(row["patient_id"], row["staff_ids"]) for row in office] == [
        (inside, [actor]), (outside, [colleague]), (inside, [])]


def test_rounds_meetings_and_candidates_follow_the_selected_scope_of_their_day(world):
    """Both residents arrive tomorrow: a facility scope already holds them for that day, and nobody today."""
    db, actor, inside, outside = world
    tomorrow = (date.fromisoformat(TODAY) + timedelta(days=1)).isoformat()
    facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
    unit = facilities.create_unit(db, {"facility_id": facility, "name": "1階"}, actor=actor)["unit_id"]
    for pid in (inside, outside):
        facilities.start_residency(db, {"patient_id": pid, "facility_id": facility, "unit_id": unit,
                                        "started_on": tomorrow}, actor=actor)
        with homecare_store.transaction(db):
            meetings.create_tx(db, REGISTRY, pid, {"meeting_date": tomorrow, "kind": "core.discharge_conference",
                                                   "staff_ids": [actor]}, actor=actor)
    place = {"facility": str(facility), "unit": str(unit), "date": tomorrow}
    review = _read(db, "round-candidates", place, None)
    _write(db, "round.create", {"actor": actor, "expected_candidates": review["digest"], "values": {
        "facility_id": facility, "unit_id": unit, "round_date": tomorrow, "patient_ids": [inside, outside],
        "kind": "pharmacy.home_visit", "staff_id": actor}})

    def shown(scope, allowed=None):
        rounds = _read(db, "rounds", {"date": tomorrow, "scope": scope}, allowed)["items"]
        met = _read(db, "meetings-on", {"day": tomorrow, "scope": scope}, allowed)["items"]
        listed = _read(db, "round-candidates", {**place, "scope": scope}, allowed)
        assert listed["digest"] == review["digest"], "the digest still covers the whole roster"
        return ([len(row["visits"]) for row in rounds], {row["patient_id"] for row in met},
                {row["patient_id"] for row in listed["items"]})

    both = {inside, outside}
    for scope in ("all", f"facility:{facility}", f"unit:{unit}"):
        assert shown(scope) == ([2], both, both)
    assert shown(f"person:{inside}") == ([1], {inside}, {inside})
    # A round acts on all its visits, so a scope that holds only some of them gets nothing to operate it with.
    split, = _read(db, "rounds", {"date": tomorrow, "scope": f"person:{inside}"}, None)["items"]
    assert split["split"] and split["partial"] and split["visits_digest"] is None
    whole, = _read(db, "rounds", {"date": tomorrow, "scope": f"facility:{facility}"}, None)["items"]
    assert "split" not in whole and whole["visits_digest"]
    assert shown("home") == ([], set(), set())
    # The launch scope still hands back a partial round without its digest, for the residents it reaches.
    assert shown(f"facility:{facility}", {11}) == ([1], {inside}, {inside})
    partial, = _read(db, "rounds", {"date": tomorrow}, {11})["items"]
    assert partial["partial"] and partial["visits_digest"] is None and "split" not in partial


@pytest.mark.parametrize("name,params", [("visits", {"date": "abc"}), ("schedule", {"date": "abc"}),
                                         ("rounds", {"date": "abc"}), ("meetings-on", {"day": "abc"}),
                                         ("round-candidates", {"date": "abc", "facility": "1"})])
def test_an_invalid_day_is_refused_before_its_residents_are_read(world, monkeypatch, name, params):
    db, *_ = world

    def unexpected(*args, **kwargs):
        raise AssertionError("residents were read for an invalid day")
    monkeypatch.setattr(facilities, "residents", unexpected)
    with pytest.raises(ValueError, match="bad_request"):
        _read(db, name, {**params, "scope": "facility:1"}, None)


def test_schedule_checks_accept_every_selected_scope(world):
    """The checks cover a period, so their scope is as of today."""
    db, actor, inside, outside = world
    for pid in (inside, outside):
        visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                     "visit_date": TODAY}, actor=actor)
    facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
    facilities.start_residency(db, {"patient_id": inside, "facility_id": facility, "started_on": TODAY}, actor=actor)
    for scope, count in (("all", 2), (f"facility:{facility}", 1), ("home", 1), (f"person:{inside}", 1)):
        check = _read(db, "schedule-checks", {"start": TODAY, "end": TODAY, "scope": scope}, None)["check"]
        assert check["undecidable"]["no_start_time"] == count, scope


def test_history_day_drops_out_of_scope_entries(world):
    db, actor, inside, outside = world
    for pid in (inside, outside):
        _visit(db, actor, pid)
    entries = _read(db, "history/day", {"date": TODAY}, {11})["items"]
    assert entries, "entries exist for the day"
    inside_visits = {row[0] for row in db.execute("SELECT visit_id FROM visits WHERE patient_id=?", (inside,))}
    assert all(row["entity_id"] in inside_visits for row in entries)
    office = _read(db, "history/day", {"date": TODAY}, None)["items"]
    all_visits = {row[0] for row in db.execute("SELECT visit_id FROM visits")}
    assert {row["entity_id"] for row in office} == all_visits


def test_notices_drop_out_of_scope_rows(world):
    db, actor, inside, outside = world
    # 次の訪問のない患者は no_next_visit 通知に乗る — 両患者とも何も計画しない
    listed = _read(db, "notices", {}, {11})
    keys = [row["patient_id"] for row in listed["items"]]
    assert inside in keys and outside not in keys
    office = _read(db, "notices", {}, None)
    assert {row["patient_id"] for row in office["items"]} == {inside, outside}
    empty = _read(db, "notices", {}, {13})
    assert empty["items"] == [] and empty["counts"]["high"] == 0


def test_organization_patient_lists_are_filtered(world):
    import homecare_organizations as organizations
    db, actor, inside, outside = world
    org = organizations.create(db, {"name": "合成 病院", "kind": "medical", "phone": "000"}, actor=actor)
    org_id = org["organization_id"]
    for pid in (inside, outside):
        with homecare_store.transaction(db):
            organizations.link_tx(db, {"patient_id": pid, "organization_id": org_id, "relation": "physician",
                                       "started_on": TODAY}, actor=actor)
    rows = _read(db, "organization", {"id": str(org_id)}, {11})["patients"]
    assert [row["patient_id"] for row in rows] == [inside]
    office = _read(db, "organization", {"id": str(org_id)}, None)["patients"]
    assert {row["patient_id"] for row in office} == {inside, outside}


def test_recipient_schedule_patient_mode_is_scope_guarded(world):
    """#1206: recipient_id is the patient key in patient mode, invisible to the central scan."""
    db, actor, inside, outside = world
    month = TODAY[:7]
    _visit(db, actor, inside)
    answer = _read(db, "recipient-schedule", {"recipient_type": "patient", "recipient_id": str(inside),
                                              "month": month}, {11})
    assert answer["schedule"], "範囲内の患者は従来どおり読める"
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "recipient-schedule", {"recipient_type": "patient", "recipient_id": str(outside),
                                         "month": month}, {11})


def test_recipient_schedule_facility_mode_drops_out_of_scope_rows(world):
    import homecare_recipient_schedules as recipient_schedules
    db, actor, inside, outside = world
    month = TODAY[:7]
    facility = _write(db, "facility.create", {"values": {"name": "合成ホーム"}, "actor": actor})["record"]["facility_id"]
    for pid in (inside, outside):
        _write(db, "residency.start", {"values": {"patient_id": pid, "facility_id": facility, "started_on": TODAY},
                                       "actor": actor})
        _visit(db, actor, pid)
    rows = _read(db, "recipient-schedule", {"recipient_type": "facility", "recipient_id": str(facility),
                                            "month": month}, {11})["schedule"]
    assert rows and all(row["resident"] == "合成 中" for row in rows), rows
    office = _read(db, "recipient-schedule", {"recipient_type": "facility", "recipient_id": str(facility),
                                              "month": month}, None)["schedule"]
    assert {row["resident"] for row in office} == {"合成 中", "合成 外"}
    # ハッシュ互換: 事業所全体の出力はフィルタなしのデータ層と一致する（byte 同一の約束）
    unfiltered = recipient_schedules.rows(db, REGISTRY, "facility", facility, month)
    assert office == unfiltered


def test_recipient_schedule_stale_drops_out_of_scope_patient_rows(world):
    db, actor, inside, outside = world
    month = TODAY[:7]
    for pid in (inside, outside):
        _visit(db, actor, pid)
        # ハッシュの合わない要約行を直接置き、両患者を stale に載せる（合成の発行済み状態）
        output_id = db.execute("INSERT INTO output_events(at,actor_staff_id,report,scope_json,format,fieldset,row_count) "
                               "VALUES(0,?,'合成','{}','print','plain',0)", (actor,)).lastrowid
        db.execute("INSERT INTO schedule_output_summaries(recipient_type,recipient_id,month,hash,output_id,at) "
                   "VALUES('patient',?,?,'stale-seed',?,0)", (pid, month, output_id))
    stale = _read(db, "recipient-schedule-stale", {"month": month}, {11})["stale"]
    assert [row["recipient_id"] for row in stale] == [inside]
    office = _read(db, "recipient-schedule-stale", {"month": month}, None)["stale"]
    assert {row["recipient_id"] for row in office} == {inside, outside}


def _write(db, op, body):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=None, mcs_patients=lambda: ROOMS)


def test_work_items_list_drops_out_of_scope_rows(world):
    import pharmacy_episodes as episodes
    db, actor, inside, outside = world
    for pid in (inside, outside):
        visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                             "visit_date": TODAY, "start_time": "09:00", "status": "planned"},
                              actor=actor)
        episode = episodes.create_episode(db, {"visit_id": visit["visit_id"], "accompanying": "unknown"}, actor=actor)
        episodes.create_work_item(db, {"episode_id": episode["episode_id"], "kind": "entry", "title": "合成の記入"},
                                  actor=actor)
    rows = _read(db, "pharmacy/work-items", {}, {11})["items"]
    assert rows and all(row["patient_id"] == inside for row in rows)
    office = _read(db, "pharmacy/work-items", {}, None)["items"]
    assert {row["patient_id"] for row in office} == {inside, outside}
    assert _read(db, "pharmacy/work-items", {}, {13})["items"] == []
    ordered = {"through": TODAY, "order": "due"}
    db.execute("UPDATE visits SET status='done'")
    db.commit()
    missing = _read(db, "pharmacy/work-items", {"through": TODAY, "unrecorded": "1"}, {11})["items"]
    assert [row["patient_id"] for row in missing] == [inside]
    board = _read(db, "pharmacy/work-items", ordered, {11})
    assert {row["patient_id"] for row in board["items"]} == {inside} and board["totals"]["count"] == 1
    assert _read(db, "pharmacy/work-items", {**ordered, "scope": f"person:{outside}"}, {11})["totals"]["count"] == 0
    for row in office:
        episodes.transition_work_item(db, REGISTRY, row["work_item_id"], "done", reason=None, expected_version=row["version"], actor=actor)
    finished = {"completed_on": visits.site_today()}
    assert [row["patient_id"] for row in _read(db, "pharmacy/work-items", finished, {11})["items"]] == [inside]
    assert _read(db, "pharmacy/work-items", {**finished, "scope": f"person:{outside}"}, {11})["items"] == []
    assert len(_read(db, "pharmacy/work-items", finished, None)["items"]) == 2
    with pytest.raises(ValueError, match="actor_required"):
        _read(db, "pharmacy/work-items", {**finished, "scope": "mine"}, None)


def test_building_candidates_drop_out_of_scope_rows_and_guard_the_pair(world):
    db, actor, inside, outside = world
    for pid in (inside, outside):
        records.update(db, "patient", pid, {"address": "東京都合成区1-2-3"}, expected_version=1,
                       actor=actor, registry=REGISTRY)
    rows = _read(db, "pharmacy/building-candidates", {"patient": str(inside)}, {11})["candidates"]
    assert rows == [], "範囲外の患者は候補に載らない"
    office = _read(db, "pharmacy/building-candidates", {"patient": str(inside)}, None)["candidates"]
    assert [row["patient_id"] for row in office] == [outside]
    # candidate は中央の検査に見えない患者キー — 範囲外なら拒否
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "pharmacy/building-candidates", {"patient": str(inside), "candidate": str(outside)}, {11})
    pair = _read(db, "pharmacy/building-candidates", {"patient": str(inside), "candidate": str(outside)}, None)
    assert pair["pair"]["other"]["patient_id"] == outside
    # requirements の候補一覧も同じ構造で絞られる
    reqs = _read(db, "pharmacy/requirements", {"patient": str(inside), "month": TODAY[:7]}, {11})["requirements"]
    assert reqs["building_candidates"] == []
    office_reqs = _read(db, "pharmacy/requirements", {"patient": str(inside), "month": TODAY[:7]}, None)["requirements"]
    assert [row["patient_id"] for row in office_reqs["building_candidates"]] == [outside]


def test_rounds_drop_out_of_scope_child_visits(world):
    db, actor, inside, outside = world
    facility = _write(db, "facility.create", {"values": {"name": "合成ホーム"}, "actor": actor})["record"]["facility_id"]
    round_id = db.execute("INSERT INTO visit_rounds(facility_id,round_date,created_at,updated_at) "
                          "VALUES(?,?,0,0)", (facility, TODAY)).lastrowid
    for pid in (inside, outside):
        _write(db, "residency.start", {"values": {"patient_id": pid, "facility_id": facility, "started_on": TODAY},
                                       "actor": actor})
        visit = _visit(db, actor, pid)
        db.execute("UPDATE visits SET round_id=? WHERE visit_id=?", (round_id, visit["visit_id"]))
    rows = _read(db, "rounds", {"date": TODAY}, {11})["items"]
    assert len(rows) == 1
    children = rows[0]["visits"]
    assert children and all(row["patient_id"] == inside for row in children), children
    office = _read(db, "rounds", {"date": TODAY}, None)["items"][0]["visits"]
    assert {row["patient_id"] for row in office} == {inside, outside}
    # 範囲内に患者がいない起動では、子行のない回覧ごと落ちる
    assert _read(db, "rounds", {"date": TODAY}, {13})["items"] == []


def test_residency_writes_check_the_launch_scope(world):
    db, actor, inside, outside = world
    facility = _write(db, "facility.create", {"values": {"name": "合成ホーム"}, "actor": actor})["record"]["facility_id"]

    def restricted(op, **body):
        return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed={11})

    values = {"facility_id": facility, "started_on": TODAY, "patient_id": outside}
    with pytest.raises(ValueError, match="project_not_allowed"):
        restricted("residency.start", values=values)
    with pytest.raises(ValueError, match="project_not_allowed"):
        restricted("facility.import", values={"facility": {"name": "合成別館"}, "started_on": TODAY,
                                              "residents": [{"patient_id": inside}, {"patient_id": outside}]})
    assert db.execute("SELECT count(*) FROM patient_residencies").fetchone()[0] == 0
    _write(db, "residency.start", {"actor": actor, "values": values})
    stay = _read(db, "facilities", {}, None)["items"][0]["residencies"][0]
    target = {"id": stay["residency_id"], "expected_version": stay["version"]}
    with pytest.raises(ValueError, match="project_not_allowed"):
        restricted("residency.update", **target, values={"room_label": "101"})
    with pytest.raises(ValueError, match="project_not_allowed"):
        restricted("residency.end", **target, ended_on=TODAY)
    restricted("residency.start", values={**values, "patient_id": inside})
    rows = _read(db, "facilities", {}, {11})["items"][0]["residencies"]
    assert [row["patient_id"] for row in rows] == [inside]


def test_next_round_skips_hidden_rounds_before_ranking(world, monkeypatch):
    monkeypatch.setattr(visits, "site_today", lambda: TODAY)
    db, actor, inside, outside = world
    facility = _write(db, "facility.create", {"values": {"name": "合成ホーム"}, "actor": actor})["record"]["facility_id"]
    rounds = []
    for pid, start in ((outside, "09:00"), (inside, "10:00")):
        round_id = db.execute("INSERT INTO visit_rounds(facility_id,round_date,start_time,created_at,updated_at) "
                              "VALUES(?,?,?,0,0)", (facility, TODAY, start)).lastrowid
        rounds.append(round_id)
        visit = _visit(db, actor, pid)
        db.execute("UPDATE visits SET round_id=? WHERE visit_id=?", (round_id, visit["visit_id"]))

    def next_round(allowed):
        return _read(db, "facilities", {}, allowed)["items"][0]["next_round"]

    assert next_round(None)["round_id"] == rounds[0]
    assert next_round({11})["round_id"] == rounds[1]
    assert next_round({13}) is None


def test_facilities_drop_out_of_scope_residents(world):
    db, actor, inside, outside = world
    facility = _write(db, "facility.create", {"values": {"name": "合成ホーム"}, "actor": actor})["record"]["facility_id"]
    for pid in (inside, outside):
        _write(db, "residency.start", {"values": {"patient_id": pid, "facility_id": facility, "started_on": TODAY},
                                       "actor": actor})
    rows = _read(db, "facilities", {}, {11})["items"]
    assert len(rows) == 1
    residencies = rows[0]["residencies"]
    assert {row["name"] for row in residencies} == {"合成 中"}, rows[0]
    assert rows[0]["residents"] == 1, "件数も見える行と一致する"
    office = _read(db, "facilities", {}, None)["items"][0]
    assert {row["name"] for row in office["residencies"]} == {"合成 中", "合成 外"}
    assert office["residents"] == 2


def test_facility_counts_use_visible_current_stays_under_sqlite_limit(world):
    db, actor, inside, outside = world
    facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
    for pid, day in ((inside, "2026-01-01"), (outside, "2026-12-01")):
        facilities.start_residency(db, {"patient_id": pid, "facility_id": facility, "started_on": day}, actor=actor)
    db.execute("INSERT INTO patient_absences(patient_id,kind,started_on,created_at,updated_at) "
               "VALUES(?,'hospital','2026-02-01',0,0)", (inside,))
    db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
    patients = {inside, outside, *range(1000, 1498)}
    row, = facilities.list_facilities(db, today="2026-06-01", patients=patients)
    assert len(row["residencies"]) == 2
    assert row["residents"] == row["absent"] == 1
    row, = facilities.list_facilities(db, today="2026-06-01", patients=patients - {inside})
    assert row["residents"] == row["absent"] == 0


def test_visit_proposal_refuses_patients_outside_the_launch_scope(world):
    """#1206: the patients list key is invisible to the central scan; the launch scope is enforced
    on every proposed patient, separately from the display filter."""
    db, actor, inside, outside = world
    for pid in (inside, outside):
        _visit(db, actor, pid)

    def preview(*patients):
        return homecare_api.write(db, "visit-proposal.preview", {
            "actor": actor, "day": TODAY, "patient_ids": list(patients), "kind": "pharmacy.home_visit",
            "staff": actor}, registry=REGISTRY, allowed={11})

    for patients in ((inside, outside), (outside,)):
        with pytest.raises(ValueError, match="project_not_allowed"):
            preview(*patients)
    answer = preview(inside)
    assert "proposal" in answer


def test_partial_rounds_are_read_only_and_carry_no_digest(world):
    """#1206: batch operations confirm every visit of the round, so a partially visible round
    must not offer a filtered confirmation digest that could only fail the round-wide check."""
    db, actor, inside, outside = world
    facility = _write(db, "facility.create", {"values": {"name": "合成ホーム"}, "actor": actor})["record"]["facility_id"]
    round_id = db.execute("INSERT INTO visit_rounds(facility_id,round_date,created_at,updated_at) "
                          "VALUES(?,?,0,0)", (facility, TODAY)).lastrowid
    for pid in (inside, outside):
        _write(db, "residency.start", {"values": {"patient_id": pid, "facility_id": facility, "started_on": TODAY},
                                       "actor": actor})
        visit = _visit(db, actor, pid)
        db.execute("UPDATE visits SET round_id=? WHERE visit_id=?", (round_id, visit["visit_id"]))
    row = _read(db, "rounds", {"date": TODAY}, {11})["items"][0]
    assert row["partial"] is True and row["visits_digest"] is None
    office_row = _read(db, "rounds", {"date": TODAY}, None)["items"][0]
    assert "partial" not in office_row and office_row["visits_digest"], "事業所全体では従来どおり操作できる"

    # 確認値を返さなくても、見える入居者の不在の注記は欠けない（一括操作の確認値だけを失う）
    import homecare_absences
    homecare_absences.create(db, {"patient_id": inside, "kind": "hospital", "started_on": TODAY}, actor=actor)
    row = _read(db, "rounds", {"date": TODAY}, {11})["items"][0]
    visible = [visit for visit in row["visits"] if visit["patient_id"] == inside]
    assert visible[0]["absence_kind"] == "hospital", "見える入居者の不在は表示される"
    assert row["visits_digest"] is None, "確認値は返さないまま"


def test_partial_recipient_schedules_refuse_document_operations(world):
    """#1206: issuing or recording a handover confirms every row and the printed document carries
    them all — a partial view must not produce it (a read leak through a write-shaped path)."""
    db, actor, inside, outside = world
    month = TODAY[:7]
    facility = _write(db, "facility.create", {"values": {"name": "合成ホーム"}, "actor": actor})["record"]["facility_id"]
    for pid in (inside, outside):
        _write(db, "residency.start", {"values": {"patient_id": pid, "facility_id": facility, "started_on": TODAY},
                                       "actor": actor})
        _visit(db, actor, pid)

    def write(op, body, allowed):
        return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed,
                                  mcs_patients=lambda: ROOMS)

    preview = _read(db, "recipient-schedule", {"recipient_type": "facility", "recipient_id": str(facility),
                                               "month": month, "preview": "1"}, {11})
    assert preview["partial"] is True
    office_preview = _read(db, "recipient-schedule", {"recipient_type": "facility", "recipient_id": str(facility),
                                                      "month": month, "preview": "1"}, None)
    assert "partial" not in office_preview

    target = {"recipient_type": "facility", "recipient_id": facility, "month": month}
    with pytest.raises(ValueError, match="project_not_allowed"):
        write("recipient-schedule.issue", {**target, "expected_preview": office_preview["revision"]}, {11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        write("handover.record", {"values": {**target, "method": "hand", "handed_on": TODAY},
                                  "expected_preview": office_preview["revision"]}, {11})
    # 事業所全体の起動では従来どおり発行できる
    issued = write("recipient-schedule.issue", {**target, "expected_preview": office_preview["revision"]}, None)
    assert issued["issued"]["rows"], "全行を返す"
    # 発行で確認版は進む — 受け渡し記録は新しい確認版で行う
    office_preview = _read(db, "recipient-schedule", {"recipient_type": "facility", "recipient_id": str(facility),
                                                      "month": month, "preview": "1"}, None)
    # 発行済みの予定表への受け渡し記録とその打ち消しも同じく拒否
    recorded = write("handover.record", {"values": {**target, "method": "hand", "handed_on": TODAY},
                                         "expected_preview": office_preview["revision"]}, None)
    handover_id = recorded["record"]["handover_id"]
    with pytest.raises(ValueError, match="project_not_allowed"):
        write("handover.reverse", {"id": handover_id}, {11})


def test_partial_schedule_change_flags_compare_like_for_like(world):
    """#1206: issue and handover hashes cover every row, so a partial preview must compare against
    all rows — an unchanged schedule is not 'changed', and a real change is still flagged."""
    db, actor, inside, outside = world
    month = TODAY[:7]
    facility = _write(db, "facility.create", {"values": {"name": "合成ホーム"}, "actor": actor})["record"]["facility_id"]
    for pid in (inside, outside):
        _write(db, "residency.start", {"values": {"patient_id": pid, "facility_id": facility, "started_on": TODAY},
                                       "actor": actor})
        _visit(db, actor, pid)

    def preview(allowed):
        return _read(db, "recipient-schedule", {"recipient_type": "facility", "recipient_id": str(facility),
                                                "month": month, "preview": "1"}, allowed)

    target = {"recipient_type": "facility", "recipient_id": facility, "month": month}
    _write(db, "recipient-schedule.issue", {"actor": actor, **target, "expected_preview": preview(None)["revision"]})
    _write(db, "handover.record", {"actor": actor, "values": {**target, "method": "hand", "handed_on": TODAY},
                                   "expected_preview": preview(None)["revision"]})

    # 一部だけ見える確認版でも、変わっていない予定表は「発行後に変わった」と出ない
    restricted = preview({11})
    assert restricted["partial"] is True
    assert restricted["issue_changed"] is False
    assert restricted["handovers"][0]["same_schedule"] is True
    # 範囲外の患者を含む予定表では、渡した方法と記録日時を応答に入れない。全体の起動は従来どおり返す
    (entry,), (full,) = restricted["handovers"], preview(None)["handovers"]
    assert set(full) - set(entry) == {"method", "at"} and full["method"] == "hand" and full["at"]
    assert (entry["date"], entry["reversed"]) == (TODAY, False)

    # 範囲内の訪問が増えれば全行ベースの比較で確かに「変わった」と出る
    _visit(db, actor, inside)
    changed = preview({11})
    assert changed["issue_changed"] is True
    assert changed["handovers"][0]["same_schedule"] is False


def test_round_candidates_filter_rows_but_keep_the_roster_digest(world):
    """#1206: the review's items are scoped, but the digest still covers the whole roster — round
    creation recomputes it without a filter and keeps working exactly as before for every launch."""
    db, actor, inside, outside = world
    facility = _write(db, "facility.create", {"values": {"name": "合成ホーム"}, "actor": actor})["record"]["facility_id"]
    for pid in (inside, outside):
        _write(db, "residency.start", {"values": {"patient_id": pid, "facility_id": facility, "started_on": TODAY},
                                       "actor": actor})
    params = {"facility": str(facility), "unit": "", "date": TODAY}
    restricted = _read(db, "round-candidates", params, {11})
    office = _read(db, "round-candidates", params, None)
    assert {row["patient_id"] for row in restricted["items"]} == {inside}
    assert {row["patient_id"] for row in office["items"]} == {inside, outside}
    # 確認版は全件の名簿を対象にするため、制限した起動でも事業所全体でも同じ値
    assert restricted["digest"] == office["digest"]

    # 制限した起動が読んだ確認版で、範囲内の入居者の巡回を従来どおり作れる
    created = homecare_api.write(db, "round.create", {
        "actor": actor, "expected_candidates": restricted["digest"],
        "values": {"facility_id": facility, "unit_id": None, "round_date": TODAY, "start_time": "10:00",
                   "staff_id": actor, "kind": "pharmacy.home_visit", "patient_ids": [inside], "note": ""}},
        registry=REGISTRY, allowed={11}, mcs_patients=lambda: ROOMS)
    assert [visit["patient_id"] for visit in created["record"]["visits"]] == [inside]


def test_schedule_checks_hide_out_of_scope_findings(world):
    """#1206: the display filter is not the launch scope — findings and their counts only cover
    patients the launch reaches, however the display filter is set."""
    import datetime
    db, actor, inside, outside = world
    day = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    for pid in (inside, outside):
        _visit(db, actor, pid, day=day)
        _visit(db, actor, pid, day=day)  # 同じ患者の同じ日の重複で findings を起こす
    start = datetime.date.today().isoformat()
    end = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()

    def findings(allowed):
        result = _read(db, "schedule-checks", {"start": start, "end": end}, allowed)["check"]
        return result["findings"]

    restricted = findings({11})
    patients = {finding["detail"].get("patient_id") for finding in restricted}
    assert outside not in patients, "範囲外の患者の指摘は出ない"
    assert inside in patients, "範囲内の患者の指摘は出る"
    office = findings(None)
    office_patients = {finding["detail"].get("patient_id") for finding in office}
    assert {inside, outside} <= office_patients, "事業所全体では両患者の指摘が出る"


def test_handover_counts_match_visible_patients_and_visits(world):
    import homecare_handovers as handovers
    import homecare_recipient_schedules as schedules

    db, actor, inside, outside = world
    day = visits.site_today()
    month = day[:7]
    facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
    for pid in (inside, outside):
        _visit(db, actor, pid, day)
        facilities.start_residency(db, {"patient_id": pid, "facility_id": facility, "started_on": day}, actor=actor)
        schedules.issue(db, REGISTRY, "patient", pid, month, actor=actor)

    def changed(allowed):
        return _read(db, "handover-changed", {"month": month}, allowed)["handovers"]

    assert [changed(scope)["unrecorded_count"] for scope in ({11}, {12}, set(), None)] == [1, 1, 0, 2]
    handovers.record(db, REGISTRY, {"recipient_type": "facility", "recipient_id": facility,
                                    "month": month, "method": "hand", "handed_on": day}, actor=actor)
    _visit(db, actor, outside, day)
    assert changed({11})["changed"][0]["differences"]["count"] == 1
    assert changed(None)["changed"][0]["differences"]["count"] == 3


def test_handover_changed_drops_out_of_scope_patient_rows(world):
    """#1206: handover-changed compares office-wide but displays patient rows only in scope,
    like recipient-schedule-stale."""
    db, actor, inside, outside = world
    month = TODAY[:7]
    for pid in (inside, outside):
        _visit(db, actor, pid)

    def write(op, body):
        return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=None,
                                  mcs_patients=lambda: ROOMS)

    def preview(pid):
        return _read(db, "recipient-schedule", {"recipient_type": "patient", "recipient_id": str(pid),
                                                "month": month, "preview": "1"}, None)

    # 両患者の予定表を発行・受け渡ししたあと、両方の予定を増やして差分を起こす
    for pid in (inside, outside):
        target = {"recipient_type": "patient", "recipient_id": pid, "month": month}
        write("recipient-schedule.issue", {**target, "expected_preview": preview(pid)["revision"]})
        write("handover.record", {"values": {**target, "method": "hand", "handed_on": TODAY},
                                  "expected_preview": preview(pid)["revision"]})
    _visit(db, actor, inside)
    _visit(db, actor, outside)

    restricted = _read(db, "handover-changed", {"month": month}, {11})["handovers"]["changed"]
    assert {row["recipient_id"] for row in restricted if row["recipient_type"] == "patient"} == {inside}
    office = _read(db, "handover-changed", {"month": month}, None)["handovers"]["changed"]
    assert {row["recipient_id"] for row in office if row["recipient_type"] == "patient"} == {inside, outside}


def test_visit_batch_items_drop_out_of_scope_rows(world):
    """#1206: a batch's items name their patients — a restricted launch reads only in-scope rows,
    and a partially visible batch carries no revert digest because reverting undoes every item at once."""
    import homecare_visit_batches
    db, actor, inside, outside = world
    operations = [{"op": "create", "values": {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                              "visit_date": TODAY, "start_time": "09:00", "status": "planned"}}
                  for pid in (inside, outside)]
    created = homecare_visit_batches.apply(db, REGISTRY, "core.series", operations, actor=actor)
    batch_id = created["batch"]["batch_id"]

    restricted = _read(db, "visit-batch", {"id": str(batch_id)}, {11})["record"]
    assert {row["patient_id"] for row in restricted["items"]} == {inside}
    office = _read(db, "visit-batch", {"id": str(batch_id)}, None)["record"]
    assert {row["patient_id"] for row in office["items"]} == {inside, outside}

    # 一部だけ見えるまとめ操作の確認版には digest が出ない（元に戻す操作は全件を対象にするため）
    plan = _read(db, "visit-batch", {"id": str(batch_id), "plan": "1"}, {11})
    assert plan["digest"] is None
    assert {row["patient_id"] for row in plan["items"]} == {inside}
    office_plan = _read(db, "visit-batch", {"id": str(batch_id), "plan": "1"}, None)
    assert office_plan["digest"] is not None


def test_batch_history_and_counts_share_the_visit_scope(world):
    import homecare_visit_batches as batches
    db, actor, inside, outside = world

    def create(patients):
        ops = [{"op": "create", "values": {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                           "visit_date": day, "status": "planned"}} for pid, day in patients]
        return batches.apply(db, REGISTRY, "core.series", ops, actor=actor, source={"patients": patients},
                             request_key=f"synthetic-{len(ops)}")["batch"]

    mixed = create([(outside, "2026-01-02"), (inside, "2026-01-03")])
    hidden = create([(outside, "2026-01-02")])
    params = {"id": str(mixed["batch_id"])}
    visible_id = mixed["items"][1]["visit_id"]
    assert _read(db, "visit-batches", {"date": "2026-01-02"}, {11})["items"] == []
    row, = batches.list_batches(db, patients={inside}, limit=1)
    assert row["batch_id"] == mixed["batch_id"] and row["item_count"] == 1
    assert row["source_json"] is None and row["request_key"] is None
    assert len(_read(db, "visit-batches", {}, None)["items"]) == 2
    assert _read(db, "visit-batches", {}, set())["items"] == []
    assert not _read(db, "history/batch", {"id": str(hidden["batch_id"])}, {11})["entries"]
    for batch_id in (hidden["batch_id"], 999999):  # 範囲外と不存在は同じ応答
        with pytest.raises(ValueError, match="not_found"):
            _read(db, "visit-batch", {"id": str(batch_id)}, {11})
    plan = _read(db, "visit-batch", {**params, "plan": "1"}, {11})
    assert plan["digest"] is None and plan["batch"]["source_json"] is None
    assert plan["items"][0]["item_order"] == plan["batch"]["items"][0]["item_order"] == 1
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.write(db, "visit-batch.revert", {"id": mixed["batch_id"], "actor": actor},
                           registry=REGISTRY, allowed={11}, mcs_patients=lambda: ROOMS)
    batches.revert(db, REGISTRY, mixed["batch_id"], actor=actor)
    history = _read(db, "history/batch", params, {11})
    assert history["visits"] == [visible_id]
    fields = {f["field"]: f["after"] for entry in history["entries"] for f in entry["fields"]}
    assert fields["count"] == 1 and fields["visit_ids"] == fields["reverted_items"] == [visible_id]
    assert len(_read(db, "history/batch", params, None)["visits"]) == 2


def test_in_scope_patient_recipient_documents_still_work(world):
    db, actor, inside, outside = world
    month = TODAY[:7]
    _visit(db, actor, inside)
    preview = _read(db, "recipient-schedule", {"recipient_type": "patient", "recipient_id": str(inside),
                                               "month": month, "preview": "1"}, {11})
    assert "partial" not in preview

    def write(op, body, allowed):
        return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed,
                                  mcs_patients=lambda: ROOMS)

    issued = write("recipient-schedule.issue", {"recipient_type": "patient", "recipient_id": inside, "month": month,
                                                "expected_preview": preview["revision"]}, {11})
    assert issued["issued"]["rows"]
    # 範囲外の患者の発行は読取りと同じく拒否
    with pytest.raises(ValueError, match="project_not_allowed"):
        write("recipient-schedule.issue", {"recipient_type": "patient", "recipient_id": outside, "month": month}, {11})


def test_patient_rows_annotate_launch_scope_only_in_restricted_launches(world):
    db, actor, inside, outside = world
    unlinked = records.create(db, "patient", {"name": "合成 未連携", "phone": "000", "birth_date": "2000-01-01"},
                              actor=actor, registry=REGISTRY)["patient_id"]
    for pid in (inside, outside, unlinked):
        _visit(db, actor, pid, "2099-01-02")
    rows = _read(db, "patients", {}, {11})["items"]
    by_id = {row["patient_id"]: row for row in rows}
    assert by_id[inside]["in_launch_scope"] is True
    assert by_id[outside]["in_launch_scope"] is False
    assert by_id[inside]["phone"] and by_id[inside]["next_visit"]
    for params in ({}, {"directory": "1"}, {"choices": "1"}):
        limited = {row["patient_id"]: row for row in _read(db, "patients", params, {11})["items"]}
        assert ("version" in limited[inside]) is (params != {"choices": "1"})
        for pid in (outside, unlinked):
            row = limited[pid]
            assert row["in_launch_scope"] is False and not row.get("next_visit")
            assert set(row) <= {"patient_id", "name", "kana", "status", "in_launch_scope",
                                "project_id", "next_visit", "mcs_state"}
    assert _read(db, "link-candidates", {}, {11})["patients"][0]["birth_date"] is None
    assert _read(db, "participation", {}, {11})["unlinked"][0]["next_visit"] is None
    office = _read(db, "patients", {}, None)["items"]
    assert all("in_launch_scope" not in row for row in office), "事業所全体の応答は変わらない"
    assert all(row["phone"] and row["next_visit"] for row in office)
    assert _read(db, "link-candidates", {}, None)["patients"][0]["birth_date"] == "2000-01-01"
    assert _read(db, "participation", {}, None)["unlinked"][0]["next_visit"]


def test_patients_clause_stays_under_sqlite_bind_limit():
    """#1206: SQLite's variable limit counts every bind of the whole statement, so splitting IN
    clauses could never help; beyond 500 patients the clause switches to one json array."""
    import homecare_links
    clause, params = homecare_links.patients_clause({3, 5}, "patient_id")
    assert len(params) == 2 and "json_each" not in clause, "小さい範囲は従来の IN 句"
    clause, params = homecare_links.patients_clause(set(range(1, 800)), "patient_id")
    assert len(params) == 1, "範囲がどれだけ大きくてもバインドは1つ"
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t(patient_id INTEGER)")
    db.executemany("INSERT INTO t VALUES(?)", [(1,), (500,), (799,), (900,)])
    rows = sorted(row[0] for row in db.execute("SELECT patient_id FROM t WHERE 1" + clause, params))
    assert rows == [1, 500, 799], "json 経路でも範囲内だけに一致する"
