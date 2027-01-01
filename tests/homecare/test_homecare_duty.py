"""夜間・休日の当番（#695）: 種類・割当・交代の申し出・予定チェック — 完全合成、一時台帳。"""
import pytest

import homecare_catalog
import homecare_duty as duty
import homecare_records as records
import homecare_settings
import homecare_store
from homecare_store import Conflict
import homecare_testkit

REGISTRY = homecare_catalog.registry(["pharmacy"])
NIGHT = {"code": "night", "label": "夜間", "start_time": "17:00", "end_time": "08:30", "sort": 1}


@pytest.fixture
def world(db):
    admin = homecare_testkit.first_staff(db, admin=1)["staff_id"]
    staff = homecare_testkit.staff(db, admin)["staff_id"]
    return db, admin, staff


def create_kind(db, admin, values=NIGHT):
    return duty.create_kind(db, values, actor=admin)


def test_kind_create_update_end_and_history_keeps_the_code(world):
    db, admin, _staff = world
    row = create_kind(db, admin)
    assert row["version"] == 1 and row["label"] == "夜間"
    renamed = duty.update_kind(db, "night", {"label": "夜間当番"}, expected_version=1, actor=admin)
    assert renamed["label"] == "夜間当番" and renamed["version"] == 2
    made = duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                            "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30"}, actor=admin)
    ended = duty.end_kind(db, "night", expected_version=2, actor=admin)
    assert ended["ended_at"] is not None
    # Past rows of an ended kind stay readable; new assignments are refused.
    assert duty.on_duty(db, "2026-03-02T20:00")[0]["kind"] == "night"
    with pytest.raises(records.InvalidFields):
        duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                         "start_at": "2026-03-04T17:00", "end_at": "2026-03-05T08:30"}, actor=admin)
    kinds = [kind["code"] for kind in duty.kinds(db)]
    assert "night" not in kinds and "night" in [kind["code"] for kind in duty.kinds(db, active_only=False)]
    audits = [r[0] for r in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'duty_kind.%' ORDER BY event_id")]
    assert audits == ["duty_kind.create", "duty_kind.update", "duty_kind.end"]
    assert made["kind"] == "night"  # the rename never rewrote the stored code


def test_kind_validation_and_duplicate(world):
    db, admin, _staff = world
    for bad in ({"code": "Night"}, {"code": "夜間"}, {"label": ""}, {"start_time": "25:00"},
                {"start_time": "17:00", "end_time": "17:00"}, {"sort": 0}):
        values = {**NIGHT, **bad}
        with pytest.raises(records.InvalidFields):
            create_kind(db, admin, values)
    create_kind(db, admin)
    with pytest.raises(Conflict):
        create_kind(db, admin)
    with pytest.raises(ValueError, match="not_found"):
        duty.update_kind(db, "unknown", {"label": "x"}, expected_version=1, actor=admin)


def test_create_assignments_and_overlap_rules(world):
    db, admin, staff = world
    create_kind(db, admin)
    row = duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                           "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30", "note": "合成の備考"},
                      actor=admin)
    assert row["version"] == 1 and row["note"] == "合成の備考"
    # The same kind and order cannot overlap; another order or kind can.
    for span in (("2026-03-02T20:00", "2026-03-03T20:00"), ("2026-03-01T20:00", "2026-03-02T18:00")):
        with pytest.raises(Conflict, match="duty_overlap"):
            duty.create(db, {"kind": "night", "staff_id": staff, "seq": 1,
                             "start_at": span[0], "end_at": span[1]}, actor=admin)
    second = duty.create(db, {"kind": "night", "staff_id": staff, "seq": 2,
                              "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30"}, actor=admin)
    assert second["seq"] == 2
    # Touching is not overlapping.
    duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                     "start_at": "2026-03-03T08:30", "end_at": "2026-03-03T17:00"}, actor=admin)
    # Validation: bad stamps, reversed span, inactive staff, unknown kind.
    for values in ({"start_at": "2026-03-02 17:00"}, {"start_at": "2026-03-03T17:00", "end_at": "2026-03-02T08:30"},
                   {"seq": 0}, {"staff_id": 999}, {"kind": "unknown"}):
        with pytest.raises((records.InvalidFields, ValueError)):
            duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                             "start_at": "2026-03-05T17:00", "end_at": "2026-03-06T08:30", **values}, actor=admin)


def test_update_and_end_with_versions(world):
    db, admin, staff = world
    create_kind(db, admin)
    row = duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                           "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30"}, actor=admin)
    moved = duty.update(db, row["duty_id"], {"staff_id": staff}, expected_version=1, actor=admin)
    assert moved["staff_id"] == staff and moved["version"] == 2
    with pytest.raises(Conflict):
        duty.update(db, row["duty_id"], {"note": "x"}, expected_version=1, actor=admin)
    # The update cannot overlap another row of the same kind and order either.
    other = duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                             "start_at": "2026-03-04T17:00", "end_at": "2026-03-05T08:30"}, actor=admin)
    with pytest.raises(Conflict, match="duty_overlap"):
        duty.update(db, other["duty_id"], {"start_at": "2026-03-02T18:00"}, expected_version=1, actor=admin)
    ended = duty.end(db, row["duty_id"], expected_version=2, actor=admin)
    assert ended["ended_at"] is not None
    # Ended rows never resolve again: no read, no edit, no overlap.
    assert duty.on_duty(db, "2026-03-02T20:00") == []
    with pytest.raises(ValueError, match="not_found"):
        duty.end(db, row["duty_id"], expected_version=3, actor=admin)
    duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                     "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30"}, actor=admin)


def test_on_duty_order_and_no_rounding(world):
    db, admin, staff = world
    create_kind(db, admin)
    create_kind(db, admin, {"code": "holiday", "label": "休日", "start_time": "08:30", "end_time": "17:00", "sort": 2})
    duty.create(db, {"kind": "night", "staff_id": admin, "seq": 2,
                     "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30"}, actor=admin)
    duty.create(db, {"kind": "night", "staff_id": staff, "seq": 1,
                     "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30"}, actor=admin)
    rows = duty.on_duty(db, "2026-03-02T23:30")
    assert [(row["seq"], row["staff_id"]) for row in rows] == [(1, staff), (2, admin)]
    assert rows[0]["staff_name"]
    # Overnight rows end in the morning; a time with no row answers empty, never the nearest person.
    assert duty.on_duty(db, "2026-03-03T08:30") == []
    assert duty.on_duty(db, "2026-03-05T20:00") == []
    upcoming = duty.next_duty(db, "2026-03-01T10:00")
    assert upcoming and upcoming[0]["start_at"] == "2026-03-02T17:00"


def test_repeat_writes_one_row_per_weekday_and_spans_midnight(world):
    db, admin, _staff = world
    create_kind(db, admin)  # 17:00 - 08:30, overnight
    # 2026-03-02 is a Monday; 2,4,6 are Mon/Wed/Fri in the first week of March 2026.
    made = duty.create_repeat(db, {"kind": "night", "staff_id": admin, "seq": 1,
                                   "weekdays": "0,2,4", "start_date": "2026-03-02", "end_date": "2026-03-08"},
                              actor=admin)
    assert len(made) == 3
    first = made[0]
    assert first["start_at"] == "2026-03-02T17:00" and first["end_at"] == "2026-03-03T08:30"
    assert [row["start_at"][:10] for row in made] == ["2026-03-02", "2026-03-04", "2026-03-06"]
    # A repeat that would overlap anywhere writes nothing at all.
    with pytest.raises(Conflict, match="duty_overlap"):
        duty.create_repeat(db, {"kind": "night", "staff_id": admin, "seq": 1,
                                "weekdays": "0", "start_date": "2026-03-02", "end_date": "2026-03-09"}, actor=admin)
    assert db.execute("SELECT COUNT(*) FROM duty_assignments").fetchone()[0] == 3
    with pytest.raises(records.InvalidFields):
        duty.create_repeat(db, {"kind": "night", "staff_id": admin, "seq": 1,
                                "weekdays": "", "start_date": "2026-03-02", "end_date": "2026-03-08"}, actor=admin)


def test_month_and_permissions(world):
    db, admin, staff = world
    create_kind(db, admin)
    duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                     "start_at": "2026-03-31T17:00", "end_at": "2026-04-01T08:30"}, actor=admin)
    assert len(duty.month(db, 2026, 3)) == 1 and len(duty.month(db, 2026, 4)) == 1
    assert duty.month(db, 2026, 5) == []
    # Only an administrator writes duty rows and kinds.
    for write in (lambda: duty.create_kind(db, {"code": "x", "label": "x", "start_time": "17:00", "end_time": "08:00"},
                                           actor=staff),
                  lambda: duty.create(db, {"kind": "night", "staff_id": staff, "seq": 1,
                                           "start_at": "2026-05-01T17:00", "end_at": "2026-05-02T08:30"}, actor=staff)):
        with pytest.raises(ValueError, match="admin_required"):
            write()


def test_swap_request_decide_and_end_refuses_pending(world):
    db, admin, staff = world
    create_kind(db, admin)
    row = duty.create(db, {"kind": "night", "staff_id": staff, "seq": 1,
                           "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30"}, actor=admin)
    # The duty's own staff asks; nothing changes yet.
    asked = duty.request_swap(db, row["duty_id"], admin, note="合成の事情", actor=staff)
    assert asked["state"] == "pending"
    assert duty.on_duty(db, "2026-03-02T20:00")[0]["staff_id"] == staff
    # One pending request per duty.
    with pytest.raises(Conflict):
        duty.request_swap(db, row["duty_id"], admin, actor=staff)
    # Someone else's duty cannot be requested without the administration right.
    other = homecare_testkit.staff(db, admin, name="合成 外部")["staff_id"]
    with pytest.raises(ValueError, match="admin_required"):
        duty.request_swap(db, row["duty_id"], other, actor=other)
    assert len(duty.pending_swaps(db)) == 1
    decided = duty.decide_swap(db, asked["swap_id"], True, actor=admin)
    assert decided["state"] == "approved" and decided["decided_by"] == admin
    assert duty.on_duty(db, "2026-03-02T20:00")[0]["staff_id"] == admin
    # The decision is recorded once and cannot repeat.
    with pytest.raises(ValueError, match="not_found"):
        duty.decide_swap(db, asked["swap_id"], False, actor=admin)
    audits = [r[0] for r in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'duty_swap.%' ORDER BY event_id")]
    assert audits == ["duty_swap.request", "duty_swap.approved"]
    # A refused request leaves the duty as it was.
    row2 = duty.create(db, {"kind": "night", "staff_id": staff, "seq": 1,
                            "start_at": "2026-03-05T17:00", "end_at": "2026-03-06T08:30"}, actor=admin)
    asked2 = duty.request_swap(db, row2["duty_id"], admin, actor=staff)
    duty.decide_swap(db, asked2["swap_id"], False, actor=admin)
    assert duty.on_duty(db, "2026-03-05T20:00")[0]["staff_id"] == staff
    # Ending a duty refuses its pending request.
    row3 = duty.create(db, {"kind": "night", "staff_id": staff, "seq": 1,
                            "start_at": "2026-03-07T17:00", "end_at": "2026-03-08T08:30"}, actor=admin)
    asked3 = duty.request_swap(db, row3["duty_id"], admin, actor=staff)
    duty.end(db, row3["duty_id"], expected_version=1, actor=admin)
    state = db.execute("SELECT state FROM duty_swaps WHERE swap_id=?", (asked3["swap_id"],)).fetchone()[0]
    assert state == "refused"


def test_duty_phone_is_the_office_setting_only(world):
    db, admin, _staff = world
    assert duty.phone(db, REGISTRY) == ""
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, admin, [
            {"key": "core.duty.phone", "value": "06-0000-0000", "expected_version": 0},
            {"key": "core.duty.consecutive_limit", "value": 3, "expected_version": 0}],
            reason="合成の設定", admin=True, resident=False)
    assert duty.phone(db, REGISTRY) == "06-0000-0000" and duty.consecutive_limit(db, REGISTRY) == 3
    # The setting caps the length and never accepts a structure: personal numbers have nowhere to live.
    with pytest.raises(Exception):
        with homecare_store.transaction(db):
            homecare_settings.update_tx(db, REGISTRY, admin, [
                {"key": "core.duty.phone", "value": "0" * 40, "expected_version": 1}],
                reason="合成の設定", admin=True, resident=False)


def test_findings_gap_consecutive_and_leave(world):
    db, admin, staff = world
    create_kind(db, admin)
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, admin, [
            {"key": "core.duty.consecutive_limit", "value": 2, "expected_version": 0}],
            reason="合成の設定", admin=True, resident=False)
    # 2026-03-02 (Mon) has a duty, 03-03 none, 03-04..06 three consecutive days for the same staff.
    duty.create(db, {"kind": "night", "staff_id": admin, "seq": 1,
                     "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30"}, actor=admin)
    for day in ("04", "05", "06"):
        duty.create(db, {"kind": "night", "staff_id": staff, "seq": 1,
                         "start_at": f"2026-03-{day}T17:00", "end_at": f"2026-03-{int(day) + 1:02d}T08:30"}, actor=admin)
    # The staff member is off all day on 2026-03-05.
    import homecare_schedule
    homecare_schedule.create(db, REGISTRY, {"staff_id": staff, "kind": "core.leave", "event_date": "2026-03-05",
                                            "all_day": True, "title": "合成の休み"}, actor=admin)
    found = duty.findings(db, REGISTRY, "2026-03-02", "2026-03-08")
    by_rule = {}
    for item in found:
        by_rule.setdefault(item["rule"], []).append(item)
    gaps = {item["detail"]["day"] for item in by_rule.get("duty_gap", [])}
    assert "2026-03-03" in gaps and "2026-03-02" not in gaps and "2026-03-04" not in gaps
    consecutive = by_rule.get("duty_consecutive", [])
    assert consecutive and consecutive[0]["detail"]["staff_id"] == staff and consecutive[0]["detail"]["days"] == 3
    overlap = by_rule.get("duty_overlaps_leave", [])
    assert overlap and overlap[0]["detail"]["day"] == "2026-03-05"
    # Without a consecutive limit the rule stays silent.
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, admin, [
            {"key": "core.duty.consecutive_limit", "value": 0, "expected_version": 1}],
            reason="合成の設定", admin=True, resident=False)
    quiet = duty.findings(db, REGISTRY, "2026-03-02", "2026-03-08")
    assert not [item for item in quiet if item["rule"] == "duty_consecutive"]


def test_checks_run_integrates_duty_findings(db):
    import homecare_checks
    admin = homecare_testkit.first_staff(db, admin=1)["staff_id"]
    create_kind(db, admin)
    report = homecare_checks.run(db, REGISTRY, "2026-03-02", "2026-03-04")
    rules = [item["rule"] for item in report["findings"]]
    assert "duty_gap" in rules
def test_api_reads_and_writes_carry_the_operations(world):
    import homecare_api
    db, admin, staff = world
    def write(op, body):
        return homecare_api.write(db, op, {"actor": admin, **body}, registry=REGISTRY, allowed=None)
    kind = write("duty-kind.create", {"values": NIGHT})["record"]
    assert kind["code"] == "night"
    made = write("duty-assignment.create", {"values": {"kind": "night", "staff_id": staff, "seq": 1,
                                            "start_at": "2026-03-02T17:00", "end_at": "2026-03-03T08:30"}})["record"]
    def read(route, params):
        return homecare_api.read(db, route, params, registry=REGISTRY)
    grid = read("duties", {"month": "2026-03"})
    assert [row["duty_id"] for row in grid["items"]] == [made["duty_id"]]
    assert grid["kinds"][0]["code"] == "night" and grid["month"] == "2026-03"
    now = read("duty-now", {"at": "2026-03-02T20:00"})
    assert now["now"][0]["staff_id"] == staff and now["now"][0]["staff_name"]
    assert read("duty-now", {"at": "2026-03-06T20:00"})["now"] == []
    # The write level is the ledger's ordinary non-clinical one; an operator without it cannot write.
    clerk = homecare_testkit.staff(db, admin, name="合成 参照", codes=("core.clerk",))["staff_id"]
    with pytest.raises(ValueError, match="admin_required"):
        homecare_api.write(db, "duty-assignment.create", {"actor": clerk, "values": {
            "kind": "night", "staff_id": clerk, "seq": 1, "start_at": "2026-04-01T17:00", "end_at": "2026-04-02T08:30"}},
            registry=REGISTRY, allowed=None)
    asked = write("duty-swap.request", {"duty_id": made["duty_id"], "replacement_id": admin, "note": ""})["record"]
    write("duty-swap.decide", {"id": asked["swap_id"], "approve": True})
    assert read("duty-now", {"at": "2026-03-02T20:00"})["now"][0]["staff_id"] == admin
    ended = write("duty-assignment.end", {"id": made["duty_id"], "expected_version": 2})["record"]
    assert ended["ended_at"] is not None and read("duty-now", {"at": "2026-03-02T20:00"})["now"] == []
