"""空きの検索: 稼働の時間帯から予定と訪問以外の予定を引いた窓 — 完全合成。所要時間は60分の目安。"""
import datetime

import pytest

import homecare_api
import homecare_catalog
import homecare_links
import homecare_records
import homecare_schedule
import homecare_store
import homecare_visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, pid
    db.close()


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

