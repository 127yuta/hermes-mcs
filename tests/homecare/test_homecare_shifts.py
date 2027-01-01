"""職員の勤務の表（#656）: 種類・日ごとの割当・月の表の読取り・予定チェックの規則 — 完全合成、一時台帳。"""
import pytest

import homecare_catalog
import homecare_checks
import homecare_records as records
import homecare_schedule
import homecare_shifts as shifts
import homecare_store
from homecare_store import Conflict
import homecare_testkit
import homecare_visits

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = {"code": "day", "label": "日勤", "start_time": "", "end_time": "", "on_visit": 1, "sort": 1}
OFF = {"code": "off", "label": "休み", "start_time": "", "end_time": "", "on_visit": 0, "sort": 4}


@pytest.fixture
def world(db):
    admin = homecare_testkit.first_staff(db, admin=1)["staff_id"]
    staff = homecare_testkit.staff(db, admin)["staff_id"]
    return db, admin, staff


def setx(db, *args, **kwargs):
    with homecare_store.transaction(db):
        return shifts.set_tx(db, *args, **kwargs)


def clearx(db, *args, **kwargs):
    with homecare_store.transaction(db):
        return shifts.clear_tx(db, *args, **kwargs)


def test_seed_defaults_once_and_kind_validation(world):
    db, admin, staff = world
    made = shifts.seed_default_kinds(db, actor=admin)
    assert [row["code"] for row in made] == ["day", "am", "pm", "off"]
    again = shifts.seed_default_kinds(db, actor=admin)
    assert again == []
    assert [row["code"] for row in shifts.kinds(db)] == ["day", "am", "pm", "off"]
    for bad in ({"label": ""}, {"start_time": "25:00"}, {"start_time": "09:00"}, {"on_visit": 2}, {"sort": 0}):
        with pytest.raises(records.InvalidFields):
            shifts.create_kind(db, {**DAY, "code": "x1", **bad}, actor=admin)
    with pytest.raises(records.InvalidFields):
        shifts.create_kind(db, {**DAY, "code": "Day"}, actor=admin)
    with pytest.raises(Conflict):
        shifts.create_kind(db, DAY, actor=admin)
    # A member who is not an admin cannot write kinds.
    with pytest.raises(Exception):
        shifts.create_kind(db, {**DAY, "code": "x2"}, actor=staff)


def test_kind_rename_and_end_keep_past_rows(world):
    db, admin, _staff = world
    row = shifts.create_kind(db, DAY, actor=admin)
    shifts.create_kind(db, OFF, actor=admin)
    renamed = shifts.update_kind(db, "day", {"label": "日勤勤務"}, expected_version=1, actor=admin)
    assert renamed["label"] == "日勤勤務" and renamed["version"] == 2
    setx(db, admin, "2026-12-07", {"kind": "day"}, expected_version=0, actor=admin)
    ended = shifts.end_kind(db, "day", expected_version=2, actor=admin)
    assert ended["ended_at"] is not None
    # The stored correction keeps its code; new corrections of an ended kind are refused.
    assert shifts.resolve(db, admin, "2026-12-07")["kind"] == "day"
    with pytest.raises(records.InvalidFields):
        setx(db, admin, "2026-12-08", {"kind": "day"}, expected_version=0, actor=admin)
    audits = [r[0] for r in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'shift_kind.%' ORDER BY event_id")]
    assert audits == ["shift_kind.create", "shift_kind.create", "shift_kind.update", "shift_kind.end"]
    assert row["code"] == "day"


def test_correction_write_clear_and_version(world):
    db, admin, staff = world
    shifts.create_kind(db, DAY, actor=admin)
    shifts.create_kind(db, OFF, actor=admin)
    row = setx(db, staff, "2026-12-07", {"kind": "off", "note": "合成の私用"}, expected_version=0, actor=admin)
    assert row["version"] == 1
    with pytest.raises(Conflict):
        setx(db, staff, "2026-12-07", {"kind": "day"}, expected_version=0, actor=admin)
    changed = setx(db, staff, "2026-12-07", {"kind": "day"}, expected_version=1, actor=admin)
    assert changed["kind"] == "day" and changed["version"] == 2
    for bad in ({"kind": "unknown"}, {"kind": ""}, {"note": "x" * 201}):
        with pytest.raises(records.InvalidFields):
            setx(db, staff, "2026-12-09", bad, expected_version=0, actor=admin)
    with pytest.raises(records.InvalidFields):
        setx(db, staff, "not-a-date", {"kind": "day"}, expected_version=0, actor=admin)
    with pytest.raises(ValueError, match="not_found"):
        setx(db, 9999, "2026-12-09", {"kind": "day"}, expected_version=0, actor=admin)
    clearx(db, staff, "2026-12-07", expected_version=2, actor=admin)
    assert shifts.resolve(db, staff, "2026-12-07")["source"] == "default"
    with pytest.raises(ValueError, match="not_found"):
        clearx(db, staff, "2026-12-07", expected_version=1, actor=admin)


def test_resolution_order_explicit_leave_default(world):
    db, admin, staff = world
    shifts.create_kind(db, DAY, actor=admin)
    shifts.create_kind(db, OFF, actor=admin)
    # 2026-12-07 is a Monday: inside the default working weekdays.
    assert shifts.resolve(db, staff, "2026-12-07") == {"kind": None, "source": "default", "working": True, "version": 0}
    # 2026-12-06 is a Sunday: outside the default.
    assert shifts.resolve(db, staff, "2026-12-06")["working"] is False
    homecare_schedule.create(db, REGISTRY, {"staff_id": staff, "kind": "core.leave", "event_date": "2026-12-07",
                                            "all_day": True, "title": "合成の休み"}, actor=admin)
    assert shifts.resolve(db, staff, "2026-12-07")["source"] == "leave"
    assert shifts.resolve(db, staff, "2026-12-07")["working"] is False
    # The day's correction wins over the leave plan; a leave never rewrites the correction.
    setx(db, staff, "2026-12-07", {"kind": "day"}, expected_version=0, actor=admin)
    state = shifts.resolve(db, staff, "2026-12-07")
    assert state["source"] == "explicit" and state["working"] is True
    setx(db, staff, "2026-12-08", {"kind": "off"}, expected_version=0, actor=admin)
    assert shifts.resolve(db, staff, "2026-12-08")["working"] is False


def test_month_grid_holds_only_corrections_and_tallies(world):
    db, admin, staff = world
    shifts.seed_default_kinds(db, actor=admin)
    kit_patient = homecare_testkit.patient(db, admin, name="合成 患者")
    homecare_visits.create(db, REGISTRY, {"patient_id": kit_patient["patient_id"], "staff_id": staff,
                                          "kind": "pharmacy.home_visit", "visit_date": "2026-12-07",
                                          "start_time": "10:00", "status": "planned"}, actor=admin)
    setx(db, staff, "2026-12-07", {"kind": "am"}, expected_version=0, actor=admin)
    setx(db, staff, "2026-12-08", {"kind": "off"}, expected_version=0, actor=admin)
    grid = shifts.month(db, 2026, 12)
    assert len(grid["corrections"]) == 2  # only corrected days are rows
    assert len(grid["days"]) == 31
    key = f"{staff}:2026-12-07"
    assert grid["cells"][key]["kind"] == "am" and grid["cells"][key]["visits"] == 1
    assert grid["cells"][f"{staff}:2026-12-08"]["working"] is False
    # A weekday without a correction is derived, not stored.
    assert db.execute("SELECT COUNT(*) AS n FROM staff_shifts").fetchone()["n"] == 2
    assert grid["cells"][f"{staff}:2026-12-09"]["source"] == "default"
    # Qualification cover: the clerk qualification the testkit staff holds appears on working days.
    assert grid["cover"].get("2026-12-07:core.clerk", 0) >= 1
    assert "2026-12-08:core.clerk" not in grid["cover"]


def test_plan_check_off_day_and_no_cover(db):
    admin = homecare_testkit.first_staff(db, admin=1, qualifications=["core.clerk"])["staff_id"]
    pharmacist = homecare_testkit.staff(db, admin, name="合成 薬剤師", codes=("pharmacy.pharmacist",))["staff_id"]
    patient = homecare_testkit.patient(db, admin, name="合成 患者")
    shifts.seed_default_kinds(db, actor=admin)
    day = "2027-01-11"  # Monday, inside the default working weekdays
    setx(db, pharmacist, day, {"kind": "off"}, expected_version=0, actor=admin)
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": patient["patient_id"], "staff_id": pharmacist,
                                                  "kind": "pharmacy.home_visit", "visit_date": day,
                                                  "start_time": "10:00", "status": "planned"}, actor=admin)
    result = homecare_checks.run(db, REGISTRY, day, day)
    rules = {f["rule"]: f for f in result["findings"]}
    assert "shift_off_visit" in rules
    assert rules["shift_off_visit"]["visits"] == [visit["visit_id"]]
    assert rules["shift_off_visit"]["detail"]["kind"] == "off"
    # The only pharmacist is off that day: no holder of the required qualification is working.
    assert "shift_no_cover" in rules
    assert rules["shift_no_cover"]["detail"]["codes"] == ["pharmacy.pharmacist"]
    # A working day with the pharmacist present has neither finding.
    result = homecare_checks.run(db, REGISTRY, "2027-01-12", "2027-01-12")
    assert "shift_off_visit" not in {f["rule"] for f in result["findings"]}
    assert "shift_no_cover" not in {f["rule"] for f in result["findings"]}


def test_no_cover_not_raised_when_another_holder_works(db):
    admin = homecare_testkit.first_staff(db, admin=1, qualifications=["core.clerk"])["staff_id"]
    first = homecare_testkit.staff(db, admin, name="合成 薬剤師A", codes=("pharmacy.pharmacist",))["staff_id"]
    second = homecare_testkit.staff(db, admin, name="合成 薬剤師B", codes=("pharmacy.pharmacist",))["staff_id"]
    patient = homecare_testkit.patient(db, admin, name="合成 患者")
    shifts.seed_default_kinds(db, actor=admin)
    day = "2027-01-11"
    setx(db, first, day, {"kind": "off"}, expected_version=0, actor=admin)
    homecare_visits.create(db, REGISTRY, {"patient_id": patient["patient_id"], "staff_id": first,
                                          "kind": "pharmacy.home_visit", "visit_date": day,
                                          "start_time": "10:00", "status": "planned"}, actor=admin)
    result = homecare_checks.run(db, REGISTRY, day, day)
    rules = {f["rule"] for f in result["findings"]}
    assert "shift_off_visit" in rules
    assert "shift_no_cover" not in rules  # the second pharmacist still works that day
    assert second != first


def test_month_bounds_validation(world):
    db, admin, _staff = world
    with pytest.raises(ValueError):
        shifts.month(db, 2026, 13)
