"""空きの検索: 稼働の時間帯から予定と訪問以外の予定を引いた窓 — 完全合成。所要時間は60分の目安。"""
import datetime
import hashlib
import json

import pytest

import homecare_api
import homecare_availability
import homecare_catalog
import homecare_external_visits
import homecare_facilities
import homecare_links
import homecare_meetings
import homecare_preferences
import homecare_records
import homecare_schedule
import homecare_slot_travel
import homecare_store
import homecare_testkit
import homecare_visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db, name="合成 職員")


def test_windows_around_visits(world):
    db, actor, pid = world
    monday = datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)
    day = monday.isoformat()
    result = homecare_schedule.free_slots(db, REGISTRY, day, 30)
    assert actor in result["staff"] and result["staff"][actor][0]["start"] == "09:00"
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "10:00", "status": "planned"}, actor=actor)
    windows = homecare_schedule.free_slots(db, REGISTRY, day, 30)["staff"][actor]
    assert windows[0]["start"] == "09:00" and windows[0]["end"] == "10:00"
    assert windows[1]["start"] == "11:00"
    assert actor not in homecare_schedule.free_slots(db, REGISTRY, day, 600)["staff"]


def test_move_frees_only_this_visit_and_checks_the_full_staff_calendar(world):
    db, actor, pid = world
    day = "2026-12-21"
    other = homecare_records.create(db, "patient", {"name": "合成 別人", "phone": "0"},
                                    actor=actor, registry=REGISTRY)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    clerk = homecare_records.create(db, "staff", {"name": "合成 事務", "qualifications": ["core.clerk"]},
                                    actor=actor, registry=REGISTRY)["staff_id"]
    base = {"staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day}
    visit = homecare_visits.create(db, REGISTRY, dict(base, patient_id=pid, start_time="09:30"), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=other, start_time="11:00"), actor=actor)
    done = homecare_visits.create(db, REGISTRY, dict(base, patient_id=other, status="done",
                                  actual_start_time="12:15", actual_end_time="13:30"), actor=actor)

    def read(allowed=None, **params):
        return homecare_api.read(db, "visit-move-slots", {"id": str(visit["visit_id"]), **params},
                                 registry=REGISTRY, allowed=allowed)

    before = db.total_changes
    result = read({11})
    assert (result["version"], result["days"], result["visit_id"]) == (visit["version"], 1, visit["visit_id"])
    assert result["slots"]["minutes"] == 60
    assert clerk not in result["slots"]["staff"]
    assert [(w["start"], w["end"]) for w in result["slots"]["staff"][actor]] == [
        ("09:00", "11:00"), ("13:30", "18:00")]
    assert "合成" not in str(result) and "patient_id" not in str(result)
    week = read({11}, day=day, days="7")
    assert week["days"] == 7
    assert [w for w in week["slots"]["staff"][actor] if w["date"] == day] == result["slots"]["staff"][actor]
    assert [w["date"] for w in week["slots"]["staff"][actor] if w["date"] != day] == [
        "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"]
    for invalid in ({"days": "8"}, {"days": "7", "day": "9999-12-26"}, {"day": ""}, {"id": str(done["visit_id"])}):
        with pytest.raises(ValueError, match="bad_request"):
            read(**invalid)
    with pytest.raises(ValueError, match="project_not_allowed"):
        read({12})
    assert db.total_changes == before
    # The regular search, even immediately after the preview, must still reserve the original hour.
    assert homecare_schedule.free_slots(db, REGISTRY, day, 60)["staff"][actor][0]["start"] == "12:00"


def test_start_only_actual_carries_over_until_the_recorded_end_replaces_the_estimate(world):
    db, actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 別人", "phone": "0"},
                                    actor=actor, registry=REGISTRY)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    base = {"staff_id": actor, "kind": "pharmacy.home_visit"}
    previous = homecare_visits.create(db, REGISTRY, dict(base, patient_id=other, visit_date="2026-12-21",
        start_time="13:30", planned_minutes=600, status="done", actual_start_time="23:45"), actor=actor)
    day = "2026-12-22"
    visit = homecare_visits.create(db, REGISTRY, dict(base, patient_id=pid, visit_date=day,
        start_time="09:30", planned_minutes=15), actor=actor)
    before = db.total_changes
    reply = homecare_api.read(db, "visit-move-slots", {"id": str(visit["visit_id"])}, registry=REGISTRY, allowed={11})
    assert reply["slots"]["staff"][actor][0]["start"] == "09:45"
    assert "合成" not in str(reply) and "patient_id" not in str(reply)
    warnings = homecare_schedule.planned_visit_warnings(db, REGISTRY, visit)
    assert [row["code"] for row in warnings] == ["staff_visit_overlap"]
    assert "合成" not in str(warnings) and "patient_id" not in str(warnings)
    assert not homecare_schedule.planned_visit_warnings(db, REGISTRY, dict(visit, start_time="09:45"))
    assert homecare_schedule.booked_minutes(db, actor, day, moving_visit=visit["visit_id"]) == []
    assert db.total_changes == before
    homecare_visits.update(db, REGISTRY, previous["visit_id"], {"actual_end_time": "09:30", "actual_end_next_day": 1},
                           expected_version=previous["version"], actor=actor)
    assert not homecare_schedule.planned_visit_warnings(db, REGISTRY, visit)
    assert homecare_schedule.booked_minutes(db, actor, day, include_done=True, moving_visit=visit["visit_id"]) == [(0, 570)]


def test_default_duration_crosses_midnight_but_moving_that_visit_frees_both_days(world):
    db, actor, pid = world
    base = {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": "2026-12-31"}
    homecare_visits.create(db, REGISTRY, dict(base, start_time="23:00"), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(base, start_time="23:59", status="cancelled"), actor=actor)
    late = homecare_visits.create(db, REGISTRY, dict(base, start_time="23:50"), actor=actor)
    assert homecare_schedule.booked_minutes(db, actor, "2027-01-01") == [(0, 50)]
    assert not homecare_schedule.booked_minutes(db, actor, "2027-01-01", moving_visit=late["visit_id"])
    assert not homecare_schedule.booked_minutes(db, actor, "2027-01-02")


def test_week_keeps_work_from_a_day_off_and_matches_separate_day_searches(world):
    db, actor, pid = world
    first = datetime.date(2026, 12, 18)  # Friday. Only the first day's results may use the cutoff.
    base = {"staff_id": actor, "kind": "pharmacy.home_visit", "patient_id": pid}
    homecare_visits.create(db, REGISTRY, dict(base, visit_date="2026-12-20", status="done",
        actual_start_time="23:15", actual_end_time="10:15", actual_end_next_day=1), actor=actor)
    late = homecare_visits.create(db, REGISTRY, dict(base, visit_date="2026-12-21", status="done",
        actual_start_time="23:15", planned_minutes=600), actor=actor)
    lookups = []
    db.set_trace_callback(lambda sql: lookups.append(sql) if "v JOIN patients p USING(patient_id) LEFT JOIN patient_residencies" in sql else None)
    try:
        week = homecare_schedule.free_slots(db, REGISTRY, first.isoformat(), 15, horizon_days=7,
                                             include_done=True, not_before="17:00")["staff"][actor]
    finally:
        db.set_trace_callback(None)
    assert len(lookups) == 1
    assert [w["start"] for w in week] == ["17:00", "10:15", "09:15", "09:00", "09:00"]
    daily = []
    for i in range(7):
        day = (first + datetime.timedelta(days=i)).isoformat()
        daily.extend(homecare_schedule.free_slots(db, REGISTRY, day, 15, include_done=True,
                     not_before=None if i else "17:00")["staff"].get(actor, []))
    assert week == daily
    assert not homecare_schedule.booked_minutes(db, actor, "2026-12-22", include_done=True, moving_visit=late["visit_id"])


def test_week_reads_each_calendar_once_without_mixing_staff_or_meeting_details(world):
    db, actor, pid = world
    day, tomorrow = "2026-12-21", "2026-12-22"
    other = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=actor, registry=REGISTRY)["staff_id"]
    clerk = homecare_records.create(db, "staff", {"name": "合成 事務", "qualifications": ["core.clerk"]},
                                    actor=actor, registry=REGISTRY)["staff_id"]
    with homecare_store.transaction(db):
        homecare_availability.set_tx(db, other, dict(homecare_availability.DEFAULTS, weekdays="0,1", start_time="10:00"),
                                     expected_version=0, actor=actor)
        homecare_meetings.create_tx(db, REGISTRY, pid, {
            "kind": "core.discharge_conference", "meeting_date": day, "staff_ids": [actor, other],
            "start_time": "14:00", "end_time": "15:00", "travel_before": 15, "travel_after": 20,
            "note": "合成 会議の内容"}, actor=actor)
    homecare_schedule.create(db, REGISTRY, {"staff_id": other, "kind": "core.meeting", "event_date": tomorrow,
                                            "all_day": True, "title": "合成 研修"}, actor=actor)
    for member, minutes in ((actor, 30), (other, 60)):
        homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": member, "kind": "pharmacy.home_visit",
                               "visit_date": day, "start_time": "11:00", "planned_minutes": minutes}, actor=actor)
    before = db.total_changes
    reads = []
    db.set_trace_callback(lambda sql: reads.append(sql) if sql.lstrip().upper().startswith("SELECT") else None)
    try:
        result = homecare_schedule.free_slots(db, REGISTRY, day, 15, kind="pharmacy.home_visit", horizon_days=7,
                                              staff_ids={actor, other, clerk}, include_empty=True)
    finally:
        db.set_trace_callback(None)
    assert len(reads) <= 4
    assert "合成" not in str(result) and "patient_id" not in str(result)
    assert set(result["staff"]) == {actor, other}
    assert [(r["start"], r["end"]) for r in result["staff"][actor] if r["date"] == day] == [
        ("09:00", "11:00"), ("11:30", "13:45"), ("15:20", "18:00")]
    assert [(r["date"], r["start"], r["end"]) for r in result["staff"][other]] == [
        (day, "10:00", "11:00"), (day, "12:00", "13:45"), (day, "15:20", "18:00")]
    assert homecare_schedule.free_slots(db, REGISTRY, "2026-12-27", 15, staff_ids=[other],
                                        include_empty=True)["staff"] == {other: []}
    assert db.total_changes == before


def test_blocking_events_close_the_day(world):
    db, actor, pid = world
    monday = datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)
    day = monday.isoformat()
    homecare_schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.leave", "event_date": day,
                                            "all_day": True, "title": "休み"}, actor=actor)
    assert actor not in homecare_schedule.free_slots(db, REGISTRY, day, 30)["staff"]

def test_non_blocking_events_do_not_close_the_day(world):
    """「その他」など不在でない種類の予定は、訪問の警告を塞がないのと同じく、空きの検索でも
    埋まった時間に数えない（緊急訪問の人員提案から実際は動ける職員が落ちないように）。"""
    db, actor, pid = world
    monday = datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)
    day = monday.isoformat()
    homecare_schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.other", "event_date": day,
                                            "all_day": True, "title": "店内の雑務"}, actor=actor)
    assert actor in homecare_schedule.free_slots(db, REGISTRY, day, 30)["staff"]
    homecare_schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.meeting", "event_date": day,
                                            "all_day": True, "title": "会議"}, actor=actor)
    assert actor not in homecare_schedule.free_slots(db, REGISTRY, day, 30)["staff"]


def test_windows_never_cross_close_even_with_late_visits(world):
    db, actor, pid = world
    monday = datetime.date.today() + datetime.timedelta(days=(7 - datetime.date.today().weekday()) % 7 or 7)
    day = monday.isoformat()
    # 終業（18:00）より後に始まる予定があっても、窓は終業で閉じる
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "19:00", "status": "planned"}, actor=actor)
    windows = homecare_schedule.free_slots(db, REGISTRY, day, 30)["staff"][actor]
    assert windows and all(window["end"] <= "18:00" for window in windows)
    # 終業をまたぐ予定（17:30開始の60分）の後に窓は出ない
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "17:30", "status": "planned"}, actor=actor)
    windows = homecare_schedule.free_slots(db, REGISTRY, day, 30)["staff"][actor]
    assert all(window["end"] <= "17:30" for window in windows)


def _located_patient(db, actor, name, lat, lon):
    address = "合成市" + name
    pid = homecare_records.create(db, "patient", {"name": name, "phone": "0", "address": address},
                                  actor=actor, registry=REGISTRY)["patient_id"]
    db.execute("INSERT INTO patient_locations(patient_id,address_sha256,lon,lat,located_at) VALUES(?,?,?,?,?)",
               (pid, hashlib.sha256(address.encode()).hexdigest(), lon, lat, 0.0))
    return pid


def _office_settings(db, actor, coefficient=1.0):
    for key, value in (("core.office.lat", 35.0), ("core.office.lon", 135.0),
                       ("core.schedule.travel_seconds_per_meter", coefficient)):
        db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                   "VALUES(?,?,?,?,0,0)", (key, "core", json.dumps(value), actor))


def test_move_slots_narrow_the_window_by_saved_travel_points(world):
    db, actor, _ = world
    day = "2026-12-21"
    target = _located_patient(db, actor, "合成 対象", 35.0, 135.0)
    before_patient = _located_patient(db, actor, "合成 前", 35.0, 135.001)
    after_patient = _located_patient(db, actor, "合成 後", 35.0, 134.999)
    homecare_links.link(db, target, 11, actor=actor)
    _office_settings(db, actor)
    base = {"staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day, "planned_minutes": 30}
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=before_patient, start_time="09:00"), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=after_patient, start_time="11:00"), actor=actor)
    moving = homecare_visits.create(db, REGISTRY, dict(base, patient_id=target, start_time="15:00"), actor=actor)
    other_staff = homecare_records.create(db, "staff", {"name": "合成 別の薬剤師",
                                                         "qualifications": ["pharmacy.pharmacist"]},
                                          actor=actor, registry=REGISTRY)["staff_id"]

    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, moving_visit=moving["visit_id"],
                                          patient_id=target)
    assert other_staff in result["staff"]  # 担当だけを変える候補も、資格のある別担当で返る
    window = next(row for row in result["staff"][actor]
                  if row["original_start"] == "09:30" and row["original_end"] == "11:00")
    target_point = {"lat": 35.0, "lon": 135.0}
    before = homecare_slot_travel.travel_minutes({"lat": 35.0, "lon": 135.001}, target_point, 1.0)
    after = homecare_slot_travel.travel_minutes(target_point, {"lat": 35.0, "lon": 134.999}, 1.0)
    assert (window["travel_before"], window["travel_after"]) == (before, after)
    assert window["start"] == homecare_schedule.clock_text(570 + before)
    assert window["end"] == homecare_schedule.clock_text(660 - after)
    assert window["provisional"] == [] and window["time_only"] is False
    assert result["travel"]["basis"] == "straight_line_estimate"
    assert result["travel"]["coefficient_seconds_per_meter"] == 1.0
    assert "合成" not in str(result) and "patient_id" not in str(result)

    reply = homecare_api.read(db, "visit-move-slots", {"id": str(moving["visit_id"])},
                              registry=REGISTRY, allowed={11})
    assert reply["slots"]["travel"]["note"] == homecare_slot_travel.NOTE
    same = next(row for row in reply["slots"]["staff"][actor] if row.get("original_start") == "09:30")
    # 閲覧範囲外の患者の位置は距離にも feasibility にも使わず、目安なしの暫定に留める。
    assert (same["start"], same["end"]) == ("09:30", "11:00")
    assert same["provisional"] == ["before", "after"]
    assert same["distance_before_m"] is None and same["distance_after_m"] is None


def test_move_slots_keep_unknown_positions_provisional_and_unlocated_patient_time_only(world):
    db, actor, _ = world
    day = "2026-12-21"
    target = _located_patient(db, actor, "合成 対象", 35.0, 135.0)
    before_patient = homecare_records.create(db, "patient", {"name": "合成 前", "phone": "0"},
                                             actor=actor, registry=REGISTRY)["patient_id"]
    after_patient = homecare_records.create(db, "patient", {"name": "合成 後", "phone": "0"},
                                            actor=actor, registry=REGISTRY)["patient_id"]
    _office_settings(db, actor)
    base = {"staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day, "planned_minutes": 30}
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=before_patient, start_time="09:00"), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=after_patient, start_time="11:00"), actor=actor)

    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=target)
    window = next(row for row in result["staff"][actor]
                  if row["original_start"] == "09:30" and row["original_end"] == "11:00")
    assert (window["start"], window["end"]) == ("09:30", "11:00")
    assert window["provisional"] == ["before", "after"]
    assert window["travel_before"] is None and window["travel_after"] is None
    assert homecare_slot_travel.PROVISIONAL in window["reasons"]

    unlocated = homecare_records.create(db, "patient", {"name": "合成 位置なし", "phone": "0"},
                                        actor=actor, registry=REGISTRY)["patient_id"]
    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=unlocated)
    window = next(row for row in result["staff"][actor]
                  if row["original_start"] == "09:30" and row["original_end"] == "11:00")
    assert (window["start"], window["end"]) == ("09:30", "11:00")
    assert window["time_only"] is True and homecare_slot_travel.TIME_ONLY in window["reasons"]





def test_travel_that_cannot_fit_is_reported_with_the_original_window(world):
    db, actor, _ = world
    day = "2026-12-21"
    target = _located_patient(db, actor, "合成 対象", 35.0, 135.0)
    before_patient = _located_patient(db, actor, "合成 前", 35.0, 135.01)
    after_patient = _located_patient(db, actor, "合成 後", 35.0, 134.99)
    _office_settings(db, actor, coefficient=1.0)
    base = {"staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day, "planned_minutes": 20}
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=before_patient, start_time="09:00"), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=after_patient, start_time="09:50"), actor=actor)

    result = homecare_schedule.free_slots(db, REGISTRY, day, 20, patient_id=target)
    row = next(row for row in result["excluded"][actor]
               if row["original_start"] == "09:20" and row["original_end"] == "09:50")
    assert homecare_slot_travel.TOO_TIGHT in row["reasons"]
    assert row["minutes"] < 20


def test_patient_conditions_narrow_the_search_and_keep_untimed_external_visits_uncertain(world):
    db, actor, pid = world
    day = "2026-12-21"  # Monday
    with homecare_store.transaction(db):
        homecare_preferences.set_tx(db, pid, {"preferred_weekdays": "0", "preferred_start": "10:00",
                                              "preferred_end": "16:00", "avoid_note": ""},
                                    expected_version=0, actor=actor)
    homecare_api.write(db, "external-visit.create", {"actor": actor, "values": {
        "patient_id": pid, "kind": "nursing", "start_date": day, "start_time": "12:00", "end_time": "13:00"}},
        registry=REGISTRY, allowed=None)
    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=pid)
    assert [(row["start"], row["end"]) for row in result["staff"][actor]] == [("10:00", "12:00"), ("13:00", "16:00")]
    assert all(row["time_only"] for row in result["staff"][actor])
    assert result["patient"]["days"][day]["reasons"] == ["他の事業所の予定があります", "患者の希望の時間帯ではありません"]

    homecare_api.write(db, "external-visit.create", {"actor": actor, "values": {
        "patient_id": pid, "kind": "house_call", "start_date": day}}, registry=REGISTRY, allowed=None)
    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=pid)
    assert result["staff"][actor][0]["patient_unknown"] == ["他の事業所の予定の時刻が未定です"]
    assert "他の事業所の予定の時刻が未定です" in result["staff"][actor][0]["reasons"]


def test_patient_preference_does_not_push_travel_into_the_visit_time(world):
    db, actor, _ = world
    day = "2026-12-21"
    target = _located_patient(db, actor, "合成 対象", 35.0, 135.01)
    _office_settings(db, actor, coefficient=1.0)
    with homecare_store.transaction(db):
        homecare_preferences.set_tx(db, target, {"preferred_weekdays": "", "preferred_start": "10:00",
                                                 "preferred_end": "", "avoid_note": ""},
                                    expected_version=0, actor=actor)

    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=target)
    window = result["staff"][actor][0]
    before = homecare_slot_travel.travel_minutes({"lat": 35.0, "lon": 135.0}, {"lat": 35.0, "lon": 135.01}, 1.0)
    assert before < 60
    assert window["start"] == "10:00"  # 9時台に移動できれば、希望開始後へ移動時間を足さない
    assert window["travel_before"] == before


def test_patient_absence_and_another_visit_close_the_patient_side(world):
    db, actor, pid = world
    day = "2026-12-21"
    other_staff = homecare_records.create(db, "staff", {"name": "合成 別担当", "qualifications": ["core.clerk"]},
                                          actor=actor, registry=REGISTRY)["staff_id"]
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": other_staff, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "10:00", "planned_minutes": 30,
                                          "status": "planned"}, actor=actor)
    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=pid)
    assert [(row["start"], row["end"]) for row in result["staff"][actor]] == [("09:00", "10:00"), ("10:30", "18:00")]
    assert result["patient"]["days"][day]["reasons"] == ["患者の別の訪問があります"]

    db.execute("INSERT INTO patient_absences(patient_id,kind,started_on,created_at,updated_at) VALUES(?,?,?,0,0)",
               (pid, "hospital", day))
    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=pid)
    assert actor not in result["staff"]
    assert "入院などで不在です" in result["patient"]["days"][day]["reasons"]


def test_a_companions_visit_does_not_close_the_patient_twice(world):
    db, actor, pid = world
    day = "2026-12-21"
    lead = homecare_records.create(db, "staff", {"name": "合成 主担当", "qualifications": ["pharmacy.pharmacist"]},
                                   actor=actor, registry=REGISTRY)["staff_id"]
    mate = homecare_records.create(db, "staff", {"name": "合成 同行", "qualifications": ["pharmacy.pharmacist"]},
                                   actor=actor, registry=REGISTRY)["staff_id"]
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": lead, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": "10:00", "planned_minutes": 30,
                                          "companions": [{"staff_id": mate}]}, actor=actor)

    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=pid)
    assert [(row["start"], row["end"]) for row in result["staff"][actor]] == [("09:00", "10:00"), ("10:30", "18:00")]


@pytest.mark.parametrize("kind", ["pharmacy.online", "pharmacy.task.bereavement"])
def test_positionless_visits_do_not_lend_the_patients_home_to_travel_estimates(world, kind):
    db, actor, _ = world
    day = "2026-12-21"
    target = _located_patient(db, actor, "合成 対象", 35.0, 135.0)
    previous = _located_patient(db, actor, "合成 前", 45.0, 145.0)
    following = _located_patient(db, actor, "合成 後", 35.0, 135.0)
    _office_settings(db, actor, coefficient=1.0)
    base = {"staff_id": actor, "visit_date": day, "planned_minutes": 20}
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=previous, kind=kind, start_time="09:00"), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=following, kind="pharmacy.home_visit",
                                              start_time="09:50"), actor=actor)

    result = homecare_schedule.free_slots(db, REGISTRY, day, 20, patient_id=target)
    window = next(row for row in result["staff"][actor]
                  if row["original_start"] == "09:20" and row["original_end"] == "09:50")
    assert window["travel_before"] is None and "before" in window["provisional"]
    assert homecare_slot_travel.PROVISIONAL in window["reasons"]


def test_moving_an_online_visit_is_not_narrowed_by_the_patients_home(world):
    db, actor, _ = world
    day = "2026-12-21"
    target = _located_patient(db, actor, "合成 対象", 35.0, 135.01)
    _office_settings(db, actor, coefficient=1.0)

    result = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=target, kind="pharmacy.online")
    window = result["staff"][actor][0]
    assert (window["start"], window["end"]) == ("09:00", "18:00")
    assert window["time_only"] is True and homecare_slot_travel.TIME_ONLY in window["reasons"]


def test_bereavement_collection_is_not_closed_by_the_ended_patients_care_conditions(world):
    db, actor, _ = world
    day = "2026-12-21"
    pid = homecare_records.create(db, "patient", {"name": "合成 終了", "phone": "0"},
                                  actor=actor, registry=REGISTRY)["patient_id"]
    with homecare_store.transaction(db):
        homecare_preferences.set_tx(db, pid, {"preferred_weekdays": "", "preferred_start": "10:00",
                                              "preferred_end": "16:00", "avoid_note": ""},
                                    expected_version=0, actor=actor)
    db.execute("UPDATE patients SET status='ended' WHERE patient_id=?", (pid,))

    collection = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=pid,
                                              kind="pharmacy.task.bereavement")
    assert actor in collection["staff"]
    assert collection["staff"][actor][0]["start"] == "09:00"
    care = homecare_schedule.free_slots(db, REGISTRY, day, 30, patient_id=pid, kind="pharmacy.home_visit")
    assert actor not in care["staff"]


def test_manual_time_warns_only_when_saved_travel_proves_the_gap_too_short(world):
    db, actor, _ = world
    day = "2026-12-21"
    target = _located_patient(db, actor, "合成 対象", 35.0, 135.0)
    before_patient = _located_patient(db, actor, "合成 前", 35.0, 135.001)
    after_patient = _located_patient(db, actor, "合成 後", 35.0, 134.999)
    homecare_links.link(db, target, 11, actor=actor)
    homecare_links.link(db, before_patient, 12, actor=actor)
    homecare_links.link(db, after_patient, 13, actor=actor)
    _office_settings(db, actor)
    base = {"staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": day, "planned_minutes": 20}
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=before_patient, start_time="09:00"), actor=actor)
    homecare_visits.create(db, REGISTRY, dict(base, patient_id=after_patient, start_time="09:50"), actor=actor)
    moving = homecare_visits.create(db, REGISTRY, dict(base, patient_id=target, start_time="15:00"), actor=actor)

    def preview(start_time, allowed={11, 12, 13}):
        return homecare_api.read(db, "visit-move-preview", {"id": str(moving["visit_id"]), "start_time": start_time},
                                 registry=REGISTRY, allowed=allowed)

    assert not [row for row in preview("09:21", allowed={11})["warnings"] if row["code"] == "staff_travel_tight"]
    tight = preview("09:21")
    tight_travel = [row for row in tight["warnings"] if row["code"] == "staff_travel_tight"]
    assert len(tight_travel) == 1
    assert "前の予定または出発" in tight_travel[0]["label"]
    assert tight_travel[0]["basis"] == "straight_line_estimate"
    assert "patient_id" not in str(tight_travel) and "合成" not in str(tight_travel)
    assert not [row for row in preview("09:22")["warnings"] if row["code"] == "staff_travel_tight"]

    unlocated = homecare_records.create(db, "patient", {"name": "合成 位置なし", "phone": "0"},
                                        actor=actor, registry=REGISTRY)["patient_id"]
    homecare_links.link(db, unlocated, 14, actor=actor)
    other = homecare_visits.create(db, REGISTRY, dict(base, patient_id=unlocated, start_time="15:00"), actor=actor)
    unsure = homecare_api.read(db, "visit-move-preview", {"id": str(other["visit_id"]), "start_time": "09:21"},
                               registry=REGISTRY, allowed={14})
    assert not [row for row in unsure["warnings"] if row["code"] == "staff_travel_tight"]


@pytest.mark.parametrize("kind", ["pharmacy.online", "pharmacy.task.bereavement"])
def test_manual_time_does_not_warn_about_a_positionless_visit_to_the_patients_home(world, kind):
    db, actor, _ = world
    day = "2026-12-21"
    target = _located_patient(db, actor, "合成 対象", 35.0, 135.001)
    before_patient = _located_patient(db, actor, "合成 前", 45.0, 145.0)
    _office_settings(db, actor, coefficient=1.0)
    homecare_visits.create(db, REGISTRY, {"patient_id": before_patient, "staff_id": actor,
                                          "kind": "pharmacy.home_visit", "visit_date": day,
                                          "start_time": "09:00", "planned_minutes": 20}, actor=actor)
    draft = {"patient_id": target, "staff_id": actor, "kind": kind, "visit_date": day,
             "start_time": "09:21", "planned_minutes": 20}

    assert [row["code"] for row in homecare_schedule.travel_warning(db, REGISTRY, draft)] == []
    assert [row["code"] for row in homecare_schedule.travel_warning(
        db, REGISTRY, dict(draft, kind="pharmacy.home_visit"))] == ["staff_travel_tight"]


def test_visit_move_preview_binds_travel_warnings_to_the_requested_kind(world):
    db, actor, _ = world
    day = "2026-12-21"
    target = _located_patient(db, actor, "合成 対象", 35.0, 135.001)
    before_patient = _located_patient(db, actor, "合成 前", 45.0, 145.0)
    _office_settings(db, actor, coefficient=1.0)
    homecare_visits.create(db, REGISTRY, {"patient_id": before_patient, "staff_id": actor,
                                          "kind": "pharmacy.home_visit", "visit_date": day,
                                          "start_time": "09:00", "planned_minutes": 20}, actor=actor)

    def preview(kind):
        params = {"patient": str(target), "visit_date": day, "staff_id": str(actor),
                  "start_time": "09:21", "planned_minutes": "20"}
        if kind is not None:
            params["kind"] = kind
        return homecare_api.read(db, "visit-move-preview", params, registry=REGISTRY)

    online = preview("pharmacy.online")
    assert online["preview"]["kind"] == "pharmacy.online"
    assert not [row for row in online["warnings"] if row["code"] == "staff_travel_tight"]
    home = preview("pharmacy.home_visit")
    assert home["preview"]["kind"] == "pharmacy.home_visit"
    assert [row["code"] for row in home["warnings"] if row["code"] == "staff_travel_tight"] == ["staff_travel_tight"]
    with pytest.raises(homecare_records.InvalidFields) as error:
        preview("unknown.kind")
    assert error.value.fields == ["kind"]


def test_facility_external_visit_applies_only_while_the_patient_is_resident(world):
    db, actor, pid = world
    first, second = "2026-12-21", "2026-12-22"
    facility = homecare_facilities.create_facility(db, {"name": "合成施設", "address": "合成市1-1"}, actor=actor)
    with homecare_store.transaction(db):
        homecare_external_visits.create_tx(db, REGISTRY, {"facility_id": facility["facility_id"], "kind": "house_call",
                                                          "start_date": second, "start_time": "12:00", "end_time": "13:00"},
                                           actor=actor)
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on,ended_on) VALUES(?,?,?,?)",
               (pid, facility["facility_id"], second, second))

    result = homecare_schedule.free_slots(db, REGISTRY, first, 30, horizon_days=2, patient_id=pid)
    windows = result["staff"][actor]
    assert [(row["date"], row["start"], row["end"]) for row in windows] == [
        (first, "09:00", "18:00"), (second, "09:00", "12:00"), (second, "13:00", "18:00")]
    assert result["patient"]["days"][second]["reasons"] == ["他の事業所の予定があります"]
    assert first not in result["patient"]["days"]
