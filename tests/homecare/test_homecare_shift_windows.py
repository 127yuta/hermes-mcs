"""施設の窓口の構造化した勤務帯（#571）: 時間帯の判定・宛先の注記・勤務帯をまたぐ折返しの提示 — 完全合成。"""
from datetime import datetime
import pytest

import homecare_contacts as contacts
import homecare_facilities as facilities
import homecare_testkit as kit
import homecare_visits as visits
from homecare_records import InvalidFields

REGISTRY = kit.REGISTRY
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=visits.SITE_TIME)
TODAY = "2026-12-21"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = [NOW]
    monkeypatch.setattr(visits, "site_now", lambda: now[0])
    return lambda moment: now.__setitem__(0, NOW.replace(hour=moment // 60, minute=moment % 60))


@pytest.fixture
def world(db):
    actor = kit.first_staff(db)["staff_id"]
    patient = kit.patient(db, actor, name="合成 花子")["patient_id"]
    facility = facilities.create_facility(db, {"name": "合成施設"}, actor=actor)["facility_id"]
    facilities.start_residency(db, {"patient_id": patient, "facility_id": facility, "started_on": "2026-01-01"},
                               actor=actor)
    return db, actor, patient, facility


def _contact(db, actor, facility, **values):
    return facilities.create_contact(db, {"facility_id": facility, "role": "看護", "phone": "003", **values},
                                     actor=actor)


def test_structured_hours_are_validated(db):
    actor = kit.first_staff(db)["staff_id"]
    facility = facilities.create_facility(db, {"name": "合成施設"}, actor=actor)["facility_id"]
    for values in ({"starts_at": "09:00"}, {"ends_at": "17:00"},
                   {"starts_at": "09:00", "ends_at": "09:00"},
                   {"starts_at": "25:00", "ends_at": "17:00"}, {"starts_at": "9時", "ends_at": "17:00"}):
        with pytest.raises(InvalidFields):
            facilities.create_contact(db, {"facility_id": facility, "role": "看護", "phone": "003", **values},
                                      actor=actor)
    row = facilities.create_contact(db, {"facility_id": facility, "role": "看護", "phone": "003",
                                         "starts_at": "09:00", "ends_at": "17:00"}, actor=actor)
    assert (row["starts_at"], row["ends_at"]) == ("09:00", "17:00")
    plain = facilities.create_contact(db, {"facility_id": facility, "role": "事務", "phone": "004"}, actor=actor)
    assert (plain["starts_at"], plain["ends_at"]) == ("", "")


def test_in_shift_boundaries_and_overnight():
    day = {"starts_at": "09:00", "ends_at": "17:00"}
    night = {"starts_at": "22:00", "ends_at": "06:00"}
    # 日勤終了ちょうど: 終了時刻は帯に含めない。
    assert facilities.in_shift(day, 16 * 60 + 59) is True
    assert facilities.in_shift(day, 17 * 60) is False
    assert facilities.in_shift(day, 9 * 60) is True
    assert facilities.in_shift(day, 8 * 60 + 59) is False
    # 日跨ぎ夜勤。
    assert facilities.in_shift(night, 23 * 60) is True
    assert facilities.in_shift(night, 5 * 60 + 59) is True
    assert facilities.in_shift(night, 6 * 60) is False
    assert facilities.in_shift(night, 12 * 60) is False
    # 構造化なしは判定しない。
    assert facilities.in_shift({"starts_at": "", "ends_at": ""}, 10 * 60) is None
    assert facilities.in_shift({}, 10 * 60) is None


def test_recipients_carry_the_shift_annotation(world, clock):
    db, actor, patient, facility = world
    _contact(db, actor, facility, name="日勤", starts_at="09:00", ends_at="17:00")
    _contact(db, actor, facility, name="自由記述のみ", time_band="平日の昼")
    clock(10 * 60)
    rows = {row["starts_at"] or "free": row for row in contacts.recipients(db, patient) if row["kind"] == "facility"}
    assert rows["09:00"]["in_shift"] is True
    assert rows["free"]["in_shift"] is None
    assert rows["09:00"]["ends_at"] == "17:00"
    clock(18 * 60)
    rows = {row["starts_at"] or "free": row for row in contacts.recipients(db, patient) if row["kind"] == "facility"}
    assert rows["09:00"]["in_shift"] is False


def test_shift_change_offers_only_the_window_change(world, clock):
    db, actor, patient, facility = world
    day = _contact(db, actor, facility, name="日勤", starts_at="09:00", ends_at="17:00")
    night = _contact(db, actor, facility, name="夜勤", starts_at="17:00", ends_at="09:30")
    other_role = _contact(db, actor, facility, name="夜勤の事務", role="事務", starts_at="17:00", ends_at="09:30")
    recipient = {"kind": "facility", "id": day["contact_id"], "role": "看護",
                 "starts_at": "09:00", "ends_at": "17:00"}
    clock(18 * 60)
    minutes = 18 * 60
    offer = facilities.shift_change(db, patient, recipient, minutes=minutes)
    assert offer["contact_id"] == night["contact_id"]
    assert offer["contact_id"] != other_role["contact_id"], "別の職種の窓口は提示しない"
    # 勤務帯の中なら何も提示しない。
    clock(10 * 60)
    assert facilities.shift_change(db, patient, recipient, minutes=10 * 60) is None
    # 構造化されていない窓口は対象外。
    assert facilities.shift_change(db, patient, {"kind": "facility", "id": day["contact_id"], "role": "看護"},
                                   minutes=18 * 60) is None
    # 施設以外の宛先は対象外。
    assert facilities.shift_change(db, patient, {"kind": "patient", "id": patient}, minutes=18 * 60) is None


def test_shift_change_stops_after_the_residency_ends(world, clock):
    db, actor, patient, facility = world
    day = _contact(db, actor, facility, name="日勤", starts_at="09:00", ends_at="17:00")
    _contact(db, actor, facility, name="夜勤", starts_at="17:00", ends_at="09:30")
    recipient = {"kind": "facility", "id": day["contact_id"], "role": "看護",
                 "starts_at": "09:00", "ends_at": "17:00"}
    residency = db.execute("SELECT residency_id, version FROM patient_residencies WHERE patient_id=?",
                           (patient,)).fetchone()
    # ended_on は最後の入居日。昨日で終わらせると今日は退去済み。
    facilities.end_residency(db, residency["residency_id"], "2026-12-20",
                             expected_version=residency["version"], actor=actor)
    clock(18 * 60)
    # 退去直後: 宛先にも窓口の代わりにも出さない。
    assert facilities.shift_change(db, patient, recipient, minutes=18 * 60) is None
    assert [row for row in contacts.recipients(db, patient) if row["kind"] == "facility"] == []


def test_a_finished_contact_keeps_the_window_it_used(world, clock):
    """連絡記録中に窓口が変わっても、記録は当時選んだ窓口を指したまま（書き換えない）。"""
    import homecare_api
    db, actor, patient, facility = world
    day = _contact(db, actor, facility, name="日勤", starts_at="09:00", ends_at="17:00")
    session = {"staff_id": actor, "auth_method": "session", "resident": True}
    values = {"recipient_kind": "facility", "recipient_id": day["contact_id"], "channel": "phone",
              "direction": "out", "purpose": "core.other", "result": "reached",
              "contacted_at": "2026-12-21T10:00"}
    written = homecare_api.write(db, "contact.record", {"actor": actor, "patient": patient, "values": values},
                                 registry=REGISTRY, allowed=None, actor_context=session)["record"]
    assert written["recipient_name"], "記録した時点の表示名が残る"
    # 窓口の時間帯と名前を編集しても、記録の宛先と表示名は同じまま。
    facilities.update_contact(db, day["contact_id"], {"starts_at": "08:00", "ends_at": "16:00", "name": "日勤 新"},
                              expected_version=1, actor=actor)
    stored = db.execute("SELECT recipient_kind, recipient_id, recipient_name FROM contact_logs").fetchall()
    assert len(stored) == 1
    assert (stored[0]["recipient_kind"], stored[0]["recipient_id"]) == ("facility", day["contact_id"])
    assert stored[0]["recipient_name"] == written["recipient_name"]
    assert "新" not in stored[0]["recipient_name"]
