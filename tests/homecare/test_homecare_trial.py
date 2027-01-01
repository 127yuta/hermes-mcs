"""新規依頼の電話での試算（#1163）: 初回の候補・継続できない日・確認が必要な条件・台帳への無書込み — 完全合成。"""
from datetime import datetime

import pytest

import homecare_api
import homecare_testkit as kit
import homecare_visits as visits

REGISTRY = kit.REGISTRY
# 2026-12-21 は月曜日
DAY = "2026-12-21"
NOW = datetime(2026, 12, 21, 8, 0, tzinfo=visits.SITE_TIME)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(visits, "site_now", lambda: NOW)


@pytest.fixture
def world(db):
    return db, kit.first_staff(db, name="合成 薬剤師", qualifications=["pharmacy.pharmacist"])["staff_id"]


def trial(db, actor, **body):
    session = {"staff_id": actor, "auth_method": "session", "resident": True}
    base = {"actor": actor, "module": "pharmacy", "date": DAY, "minutes": 60, "position_known": True}
    return homecare_api.write(db, "route.trial", {**base, **body}, registry=REGISTRY, allowed=None, actor_context=session)


def visit(db, actor, pid, day, start, minutes=60):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": day, "start_time": start, "planned_minutes": minutes}, actor=actor)


def mondays(weeks):
    from datetime import date, timedelta
    first = date.fromisoformat(DAY)
    return [(first + timedelta(weeks=w)).isoformat() for w in range(weeks)]


def test_once_offers_the_first_open_day_without_writing_anything(world, db=None):
    db, actor = world
    before = db.total_changes
    result = trial(db, actor, frequency="once")
    assert result["uncomputable"] == []
    assert result["first_candidates"][0]["date"] == DAY
    assert result["impossible_days"] == []
    assert {c["code"] for c in result["conditions"]} == {"travel_not_included", "once_only"}
    for table in ("patients", "visits", "contact_logs", "visit_points"):
        assert not db.execute(f"SELECT 1 FROM {table}").fetchone(), table
    assert db.total_changes == before


def test_weekly_chain_breaks_are_named_and_biweekly_can_hold(world):
    db, actor = world
    pid = kit.patient(db, actor)["patient_id"]
    week1, week2, week3, week4 = mondays(4)
    # 2週目の月曜は終日埋まっている: 毎週は2週目で切れるが、隔週なら持つ
    visit(db, actor, pid, week2, "09:00", minutes=480)
    result = trial(db, actor, frequency="weekly", weekdays=[0], minutes=120)
    assert result["uncomputable"] == []
    assert result["first_candidates"] == []
    broken = result["impossible_days"]
    assert broken and broken[0]["date"] == week1 and broken[0]["breaks_on"] == week2
    switched = trial(db, actor, frequency="biweekly", weekdays=[0], minutes=120)
    assert [c["date"] for c in switched["first_candidates"]][:1] == [week1]
    assert switched["impossible_days"] == []
    # 同じ入力の再試算は同じ版を返し、台帳が変われば失効する
    assert trial(db, actor, frequency="biweekly", weekdays=[0], minutes=120)["inputs_version"] == switched["inputs_version"]
    visit(db, actor, pid, week3, "09:00", minutes=480)
    assert trial(db, actor, frequency="biweekly", weekdays=[0], minutes=120)["inputs_version"] != switched["inputs_version"]


def test_first_week_only_open_is_not_offered_as_weekly(world):
    db, actor = world
    pid = kit.patient(db, actor)["patient_id"]
    week1, week2, week3, week4 = mondays(4)
    for day in (week2, week3, week4):
        visit(db, actor, pid, day, "09:00", minutes=480)
    result = trial(db, actor, frequency="weekly", weekdays=[0], minutes=120)
    assert result["first_candidates"] == []
    assert any(row["date"] == week1 for row in result["impossible_days"])


def test_an_unqualified_actor_is_refused_and_an_uncertain_position_is_uncomputable(world):
    db, actor = world
    clerk = kit.staff(db, actor, name="合成 事務", codes=("core.clerk",))["staff_id"]
    with pytest.raises(ValueError):
        trial(db, clerk)
    unsure = trial(db, actor, position_known=False)
    assert [c["code"] for c in unsure["uncomputable"]] == ["position_uncertain"]
    assert unsure["first_candidates"] == []
    missing = trial(db, actor)
    del missing  # position_known は既定で未確か扱いにしない。明示したときだけ確かとする
    explicit = trial(db, actor, position_known=True)
    assert explicit["uncomputable"] == []


def test_no_qualified_staff_is_uncomputable(db):
    actor = kit.first_staff(db, name="合成 管理者", qualifications=["core.clerk"], admin=True)["staff_id"]
    result = trial(db, actor, position_known=True)
    assert [c["code"] for c in result["uncomputable"]] == ["no_qualified_staff"]
    assert result["first_candidates"] == []


def test_wished_time_span_must_hold_the_whole_visit(world):
    db, actor = world
    pid = kit.patient(db, actor)["patient_id"]
    visit(db, actor, pid, DAY, "09:00", minutes=240)
    wide = trial(db, actor, frequency="once", start="09:00", end="18:00", minutes=120)
    narrow = trial(db, actor, frequency="once", start="09:00", end="14:00", minutes=120)
    assert narrow["first_candidates"] == [] or narrow["first_candidates"][0]["date"] != DAY
    assert wide["first_candidates"]


def test_bad_input_is_refused(world):
    db, actor = world
    for body in ({"frequency": "monthly"}, {"minutes": 0}, {"weekdays": [7]}, {"start": "10:00"},
                 {"start": "12:00", "end": "10:00"}, {"date": "2020-01-01"}, {"unknown": 1}):
        with pytest.raises(ValueError):
            trial(db, actor, **body)
