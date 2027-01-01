"""訪問前の連絡（#1205）: 状態の移り方・巡回の一括記録・取消し・範囲・期限のお知らせ・実施の理由 — 完全合成。"""
from datetime import datetime, timedelta
import json

import pytest

import homecare_api
import homecare_checks as checks
import homecare_contacts as contacts
import homecare_facilities as facilities
import homecare_links as links
import homecare_monthly as monthly
import homecare_notices as notices
import homecare_records as records
import homecare_rounds as rounds
import homecare_testkit as kit
import homecare_visit_batches as batches
import homecare_visits as visits
from homecare_records import InvalidFields
from homecare_store import Conflict

REGISTRY = kit.REGISTRY
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=visits.SITE_TIME)
TODAY, TOMORROW, LATER = "2026-12-21", "2026-12-22", "2026-12-24"
KIND = "pharmacy.home_visit"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The site clock, moved by whole days."""
    now = [NOW]
    monkeypatch.setattr(visits, "site_now", lambda: now[0])
    return lambda days: now.__setitem__(0, NOW + timedelta(days=days))


@pytest.fixture
def world(db):
    actor = kit.first_staff(db)["staff_id"]
    inside, outside = (kit.patient(db, actor, name=name)["patient_id"] for name in ("合成 中", "合成 外"))
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    return db, actor, inside, outside


def _write(db, actor, op, *, allowed=None, **body):
    session = {"staff_id": actor, "auth_method": "session", "resident": True}
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed, actor_context=session)


def _read(db, name, allowed=None, **params):
    return homecare_api.read(db, name, params, registry=REGISTRY, allowed=allowed)


def _visit(db, actor, patient, **values):
    return visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": KIND, "visit_date": TOMORROW,
                                        "start_time": "10:00", **values}, actor=actor)


def _values(patient, result="reached", decision="confirmed", **changed):
    return {"recipient_kind": "patient", "recipient_id": patient, "channel": "phone", "direction": "out",
            "result": result, "decision": decision, "contacted_at": "2026-12-21T09:00", **changed}


def _contact(db, actor, visit, *args, allowed=None, body=None, **changed):
    now = visits.visit(db, visit["visit_id"])
    return _write(db, actor, "visit-contact.record", allowed=allowed, visit=now["visit_id"],
                  expected_version=now["version"], values=_values(now["patient_id"], *args, **changed), **(body or {}))


def _state(db, visit):
    return contacts.visit_contacts(db, [visit["visit_id"]])[visit["visit_id"]]["state"]


def _update(db, visit, actor, **values):
    now = visits.visit(db, visit["visit_id"])
    return visits.update(db, REGISTRY, visit["visit_id"], values, expected_version=now["version"], actor=actor)


def _setting(db, actor, name, value, version=0):
    _write(db, actor, "settings.update", reason="合成の理由",
           changes=[{"key": f"core.visit_contact.{name}", "value": value, "expected_version": version}])


def _round(db, actor, count, day=TOMORROW):
    """A round of ``count`` residents, and the contact of their facility."""
    facility = facilities.create_facility(db, {"name": "合成施設"}, actor=actor)["facility_id"]
    contact = facilities.create_contact(db, {"facility_id": facility, "name": "合成 窓口", "role": "看護", "phone": "003"}, actor=actor)
    people = [kit.patient(db, actor, name=f"合成 入居{number}")["patient_id"] for number in range(count)]
    for patient in people:
        facilities.start_residency(db, {"patient_id": patient, "facility_id": facility, "started_on": "2026-01-01"},
                                   actor=actor)
    rounds.create(db, REGISTRY, {"facility_id": facility, "round_date": day, "staff_id": actor, "start_time": "14:00",
                                 "kind": KIND}, actor=actor)
    return people, contact["contact_id"]


def _shown_round(db, day=TOMORROW):
    (row,) = rounds.for_day(db, day)
    return row


def _call(db, actor, row, recipient, *args, allowed=None, **changed):
    return _write(db, actor, "visit-contact.record", allowed=allowed, round=row["round_id"], expected_version=row["version"],
                  expected_digest=row["visits_digest"],
                  values={**_values(0, *args), "recipient_kind": "facility", "recipient_id": recipient, **changed})


# ---- 1件の訪問 ----

def test_the_state_follows_the_contacts_and_then_the_moved_plan(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    seen = [_state(db, visit)]
    for minute, args in ((1, ("absent", "")), (2, ("callback", "")), (3, ())):
        _contact(db, actor, visit, *args, contacted_at=f"2026-12-21T09:0{minute}")
        seen.append(_state(db, visit))
    assert visits.visit(db, visit["visit_id"])["time_confirmed"] == 1
    _update(db, visit, actor, start_time="11:00")
    seen.append(_state(db, visit))
    assert seen == ["none", "in_progress", "in_progress", "confirmed", "changed"]
    assert len({row[0] for row in db.execute("SELECT thread_id FROM contact_logs")}) == 1, "1件の訪問は1つの用件"
    assert _read(db, "contact-followups")["items"] == []


def test_the_patient_sheet_names_the_same_state_as_the_day_and_the_board(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    for step in (None, ("absent", ""), ("reached", "confirmed")):
        if step:
            _contact(db, actor, visit, *step)
        listed = homecare_api.sheet(db, patient, registry=REGISTRY, today=TODAY)["next_visits"]
        rows = [listed[0], _read(db, "visits", patient=str(patient))["items"][0]]
        rows += [_read(db, "schedule", date=TOMORROW, **view)["visits"][0] for view in ({}, {"view": "board"})]
        assert [row["visit_id"] for row in rows] == [visit["visit_id"]] * 4
        assert len({json.dumps(row["contact"], sort_keys=True) for row in rows}) == 1
    assert listed[0]["contact"]["state"] == "confirmed" and listed[0]["contact"]["recorded"]


def test_another_member_of_staff_also_needs_a_new_contact(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    _contact(db, actor, visit)
    second = kit.staff(db, actor, name="合成 交代", codes=("pharmacy.pharmacist",))["staff_id"]
    moved = _update(db, visit, actor, staff_id=second)
    assert moved["time_confirmed"] == 1 and _state(db, visit) == "changed"


def test_returning_to_the_time_the_patient_agreed_to_needs_no_new_contact(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    _contact(db, actor, visit)
    assert _state(db, visit) == "confirmed"
    _update(db, visit, actor, start_time="11:00")
    assert _state(db, visit) == "changed"
    # 約束した時刻そのものへ戻れば、用件をもう一度起こさない（#1161）
    _update(db, visit, actor, start_time="10:00")
    assert _state(db, visit) == "confirmed"


@pytest.mark.parametrize("mark, state", [(0, "none"), (1, "confirmed")])
def test_a_mark_from_before_the_records_stays_confirmed_without_one(world, mark, state):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient, time_confirmed=mark)
    assert contacts.visit_contacts(db, [visit["visit_id"]])[visit["visit_id"]] == {
        "state": state, "recorded": False, "ask_before_done": state == "none"}


def test_a_visit_without_a_time_is_confirmed_by_its_record_alone(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient, start_time=None)
    _contact(db, actor, visit)
    assert visits.visit(db, visit["visit_id"])["time_confirmed"] == 0 and _state(db, visit) == "confirmed"
    _update(db, visit, actor, start_time="10:00")
    assert _state(db, visit) == "changed"


def test_a_contact_may_move_the_visit_or_let_it_go(world):
    db, actor, patient, _ = world
    moved, dropped = _visit(db, actor, patient), _visit(db, actor, patient, visit_date=LATER)
    answer = _contact(db, actor, moved, decision="changed", visit_date=LATER, start_time="15:30")
    row = visits.visit(db, moved["visit_id"])
    assert (row["visit_date"], row["start_time"], row["time_confirmed"]) == (LATER, "15:30", 1)
    assert _state(db, moved) == "confirmed" and answer["record"]["visits"][0]["version"] == row["version"]
    _contact(db, actor, dropped, "replied", "declined", contacted_at="2026-12-21T09:30")
    assert visits.visit(db, dropped["visit_id"])["status"] == "cancelled"
    with pytest.raises(ValueError, match="visit_not_planned"):
        _contact(db, actor, dropped)


@pytest.mark.parametrize("changed, field", [
    ({"decision": "changed"}, "visit_date"), ({"start_time": "11:00"}, "visit_date"),
    ({"decision": "changed", "start_time": "10:00"}, "visit_date"), ({"result": "absent"}, "decision"),
    ({"recipient_id": 999}, "recipient_id"), ({"purpose": "core.other"}, "values")])
def test_a_refused_contact_leaves_the_visit_as_it_was(world, changed, field):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    with pytest.raises(InvalidFields) as refused:
        _contact(db, actor, visit, **changed)
    assert field in refused.value.fields
    assert visits.visit(db, visit["visit_id"]) == visit and not db.execute("SELECT 1 FROM contact_logs").fetchone()


def test_taking_the_confirmation_back_clears_the_mark(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    _contact(db, actor, visit, "absent", "")
    said = _contact(db, actor, visit, contacted_at="2026-12-21T09:10")["record"]["call_id"]
    _write(db, actor, "contact.reverse", id=said, reason="別の患者への連絡")
    assert visits.visit(db, visit["visit_id"])["time_confirmed"] == 0 and _state(db, visit) == "in_progress"
    # 「未定」を取り消すと、前の確定に戻る
    _contact(db, actor, visit, contacted_at="2026-12-21T09:20")
    open_again = _contact(db, actor, visit, "replied", "undecided", contacted_at="2026-12-21T09:30")["record"]["call_id"]
    assert visits.visit(db, visit["visit_id"])["time_confirmed"] == 0 and _state(db, visit) == "in_progress"
    _write(db, actor, "contact.reverse", id=open_again, reason="誤り")
    assert visits.visit(db, visit["visit_id"])["time_confirmed"] == 1 and _state(db, visit) == "confirmed"


def test_a_stale_screen_or_another_patients_visit_is_refused(world):
    db, actor, patient, outside = world
    visit, other = _visit(db, actor, patient), _visit(db, actor, outside)
    with pytest.raises(Conflict, match="version_conflict"):
        _write(db, actor, "visit-contact.record", visit=visit["visit_id"], expected_version=visit["version"] + 1,
               values=_values(patient))
    # 相手は訪問の患者の台帳からしか選べず、連絡は必ずその患者のものになる
    with pytest.raises(InvalidFields):
        _write(db, actor, "visit-contact.record", visit=other["visit_id"], expected_version=other["version"],
               values=_values(patient))
    with pytest.raises(InvalidFields):
        _write(db, actor, "contact.record", patient=patient,
               values={**_values(patient), "purpose": "core.previsit", "visit_id": other["visit_id"]})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _contact(db, actor, other, allowed={11})
    assert not db.execute("SELECT 1 FROM contact_log_visits").fetchone()


def test_the_next_contact_from_the_patients_page_stays_with_the_visit(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    last = _contact(db, actor, visit, "callback", "")["record"]["call_id"]
    more = {**_values(patient, "replied", "", contacted_at="2026-12-21T09:30")}
    with pytest.raises(InvalidFields):  # 日時の確定は、訪問の今の予定を見ながら記録する
        _write(db, actor, "contact.record", patient=patient, after=last, values={**more, "decision": "confirmed"})
    _write(db, actor, "contact.record", patient=patient, after=last, values=more)
    assert len(contacts._linked(db, [visit["visit_id"]])[visit["visit_id"]]) == 2


def test_a_finished_visit_no_longer_waits_for_an_answer(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    _contact(db, actor, visit, "callback", "")
    assert [row["visit_id"] for row in _read(db, "contact-followups")["items"]] == [visit["visit_id"]]
    _update(db, visit, actor, status="cancelled")
    assert _read(db, "contact-followups")["items"] == []
    (item,) = _read(db, "patient-contacts", patient=str(patient))["items"]
    assert not item["open"] and item["visit_over"]


# ---- 施設の巡回 ----

def test_one_call_covers_every_planned_visit_of_a_round(world):
    db, actor, *_ = world
    people, desk = _round(db, actor, 12)
    row = _shown_round(db)
    _update(db, row["visits"][0], actor, status="cancelled")
    row = _shown_round(db)
    record = _call(db, actor, row, desk)["record"]
    assert len(record["visits"]) == 11 and {visit["contact"]["state"] for visit in record["visits"]} == {"confirmed"}
    first = record["visits"][0]
    _update(db, first, actor, start_time="16:00")
    states = contacts.visit_contacts(db, [visit["visit_id"] for visit in record["visits"]])
    assert [ident for ident, contact in states.items() if contact["state"] == "changed"] == [first["visit_id"]]
    # 各行の患者は、その訪問の患者
    assert not db.execute("SELECT 1 FROM contact_log_visits l JOIN contact_logs c USING(contact_id) "
                          "JOIN visits v ON v.visit_id=l.visit_id WHERE v.patient_id<>c.patient_id").fetchone()


def test_a_round_call_is_recorded_and_taken_back_for_everyone_or_no_one(world):
    db, actor, *_ = world
    people, desk = _round(db, actor, 3)
    links.link(db, people[0], 13, actor=actor)
    row = _shown_round(db)
    # 1人が施設を出ていると、施設の窓口はその人の連絡先ではない
    stay = db.execute("SELECT * FROM patient_residencies WHERE patient_id=?", (people[2],)).fetchone()
    facilities.end_residency(db, stay["residency_id"], "2026-12-20", expected_version=stay["version"], actor=actor)
    row = _shown_round(db)
    with pytest.raises(InvalidFields):
        _call(db, actor, row, desk)
    assert not db.execute("SELECT 1 FROM contact_logs").fetchone()
    assert not db.execute("SELECT 1 FROM visits WHERE time_confirmed=1").fetchone()
    facilities.start_residency(db, {"patient_id": people[2], "facility_id": row["facility_id"],
                                    "started_on": "2026-12-21"}, actor=actor)
    row = _shown_round(db)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _call(db, actor, row, desk, allowed={13})
    with pytest.raises(Conflict, match="version_conflict"):
        _call(db, actor, {**row, "visits_digest": None}, desk)
    call = _call(db, actor, row, desk, "callback", "")["record"]["call_id"]
    (waiting,) = _read(db, "contact-followups")["items"]
    assert waiting["others"] == 2
    for patient in people:
        params = dict(patient=patient, actor=actor, recipient_kind="facility", recipient_id=desk)
        with pytest.raises(ValueError, match="actor_required"):
            _read(db, "contact-topics", **params)
        topics = homecare_api.read(db, "contact-topics", params, registry=REGISTRY, allowed=None,
                                   actor_context={"staff_id": actor, "auth_method": "session", "resident": True})
        assert not topics["items"]  # The group decision remains one round contact.
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, actor, "contact.reverse", allowed={13}, id=call, reason="誤り")
    ids = [visit["visit_id"] for visit in row["visits"]]
    assert all(found["recorded"] for found in contacts.visit_contacts(db, ids).values())
    _write(db, actor, "contact.reverse", id=call, reason="誤り")
    assert not any(found["recorded"] for found in contacts.visit_contacts(db, ids).values())


@pytest.mark.parametrize("decision", ["changed", "declined"])
def test_a_round_is_not_moved_or_dropped_by_one_contact(world, decision):
    db, actor, *_ = world
    _people, desk = _round(db, actor, 2)
    with pytest.raises(InvalidFields):
        _call(db, actor, _shown_round(db), desk, "reached", decision,
              **({"start_time": "16:00"} if decision == "changed" else {}))


def test_a_reassigned_round_needs_a_new_contact(world):
    db, actor, *_ = world
    _people, desk = _round(db, actor, 2)
    _call(db, actor, _shown_round(db), desk)
    second = kit.staff(db, actor, name="合成 交代", codes=("pharmacy.pharmacist",))["staff_id"]
    row = _shown_round(db)
    rounds.update(db, REGISTRY, row["round_id"], {"staff_id": second, "start_time": "14:30"},
                  expected_version=row["version"], actor=actor)
    assert {_state(db, visit) for visit in _shown_round(db)["visits"]} == {"changed"}


@pytest.mark.parametrize("batch, change", [("core.route", "start_time"), ("core.reassign", "start_time"),
                                           ("core.reassign", "staff_id")])
def test_a_plan_moved_by_a_route_or_a_reassignment_needs_a_new_contact(world, batch, change):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    _contact(db, actor, visit)
    second = kit.staff(db, actor, name="合成 交代", codes=("pharmacy.pharmacist",))["staff_id"]
    batches.apply(db, REGISTRY, batch, [{
        "op": "update", "visit_id": visit["visit_id"], "expected_version": visits.visit(db, visit["visit_id"])["version"],
        "values": {change: {"start_time": "10:30", "staff_id": second}[change]}}], actor=actor)
    assert _state(db, visit) == "changed"


# ---- 設定・お知らせ・予定チェック ----

def _noticed(db):
    return [row for row in notices.compute(db, REGISTRY, visits.site_today()) if row["rule"] == "core.visit_contact"]


def _checked(db, day):
    return [row for row in checks.run(db, REGISTRY, day, day)["findings"] if row["rule"] == "visit_contact"]


def test_the_notice_and_the_check_name_the_same_visits_after_the_deadline(world, clock):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    assert _noticed(db) == [] == _checked(db, TOMORROW), "期限は前日まで"
    clock(1)
    (notice,), (finding,) = _noticed(db), _checked(db, TOMORROW)
    assert notice["visit_id"] == visit["visit_id"] and finding["visits"] == [visit["visit_id"]]
    assert notice["detail"] == finding["detail"]["text"] == "訪問前の連絡の記録がありません"
    _contact(db, actor, visit, "absent", "")
    assert [row["notice_id"] for row in _noticed(db)] == [notice["notice_id"]], "不在では片付かない"
    _contact(db, actor, visit)
    assert _noticed(db) == [] == _checked(db, TOMORROW)


def test_the_deadline_and_the_kinds_follow_the_office(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    _setting(db, actor, "due_days", 2)
    assert len(_noticed(db)) == 1
    with pytest.raises(ValueError, match="invalid_fields"):
        _setting(db, actor, "exempt_kinds", "pharmacy.unknown")
    _setting(db, actor, "exempt_kinds", KIND)
    assert _noticed(db) == [] and _state(db, visit) == "not_required"
    assert _read(db, "visit-contacts")["items"] == []


def test_the_today_board_and_the_schedule_show_the_mark_on_an_exempt_visit_alike(world):
    """Both screens word the contact from the same fields; the mark speaks before "not required" (visitContactState)."""
    db, actor, patient, _ = world
    _setting(db, actor, "exempt_kinds", KIND)
    _visit(db, actor, patient, time_confirmed=True)
    day, board = (_read(db, "schedule", date=TOMORROW, **view)["visits"][0] for view in ({}, {"view": "board"}))
    assert (board["time_confirmed"], board["contact"]["state"]) == (1, "not_required")
    for field in ("status", "kind", "start_time", "time_confirmed", "contact"):
        assert board[field] == day[field]


def _matter(db, actor, patient):
    """A matter that waits for a reply, begun from the visit's notice."""
    (notice,) = _noticed(db)
    values = _values(patient, "waiting", "", purpose="core.other", notice_key=notice["notice_id"])
    return _write(db, actor, "contact.record", patient=patient, values=values)["record"]["contact_id"]


def _open(db):
    return [row["contact_id"] for row in _read(db, "contact-followups")["items"]]


@pytest.mark.parametrize("answer", [{"status": "cancelled"}, {"visit_date": LATER}, {"time_confirmed": 1}])
@pytest.mark.parametrize(("name", "hidden", "back"), [("due_days", 0, 1), ("exempt_kinds", KIND, "")])
def test_a_setting_that_hides_the_notice_ends_no_matter_but_the_ledger_does(world, clock, name, hidden, back, answer):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    clock(1)
    matter = _matter(db, actor, patient)
    _setting(db, actor, name, hidden)
    assert _noticed(db) == [] and _open(db) == [matter]
    _setting(db, actor, name, back, 1)
    assert len(_noticed(db)) == 1 and _open(db) == [matter]
    _setting(db, actor, name, hidden, 2)
    now = visits.visit(db, visit["visit_id"])
    _write(db, actor, "visit.update", id=visit["visit_id"], expected_version=now["version"], values=answer)
    _setting(db, actor, name, back, 3)
    assert _open(db) == []
    assert db.execute("SELECT settles_id FROM contact_logs WHERE settles_id IS NOT NULL").fetchall()[0][0] == matter


def test_a_visit_day_that_passed_ends_no_matter(world, clock):
    db, actor, patient, _ = world
    _visit(db, actor, patient)
    clock(1)
    matter = _matter(db, actor, patient)
    clock(2)
    _setting(db, actor, "due_days", 0)
    assert _noticed(db) == [] and _open(db) == [matter]


def test_another_member_of_staff_brings_an_acknowledged_notice_back_and_ends_no_matter(world, clock):
    db, actor, patient, _ = world
    second, third = (records.create(db, "staff", {"name": name, "qualifications": ["core.clerk"]}, actor=actor,
                                    registry=REGISTRY)["staff_id"] for name in ("合成 乙", "合成 丙"))
    visit = _visit(db, actor, patient)
    clock(1)
    (first,) = _noticed(db)

    def shown():
        rows = notices.listing(db, REGISTRY, visits.site_today())["items"]
        return [row["notice_id"] for row in rows if row["rule"] == "core.visit_contact"]

    def assign(staff_id):
        now = visits.visit(db, visit["visit_id"])
        _write(db, actor, "visit.update", id=visit["visit_id"], expected_version=now["version"], values={"staff_id": staff_id})

    _write(db, actor, "notice.ack", values={"notice_id": first["notice_id"], "note": "合成の確認"})
    _contact(db, actor, visit, "absent", "")
    assert shown() == [], "不在ではキーが変わらない"
    _contact(db, actor, visit)
    assign(second)
    (changed,) = shown()
    assert changed.startswith(first["notice_id"] + "/")
    matter = _matter(db, actor, patient)
    _write(db, actor, "notice.ack", values={"notice_id": changed, "note": "合成の確認"})
    assert shown() == [] and _open(db) == [matter]
    assign(third)
    assert len(shown()) == 1 and shown() != [changed] and _open(db) == [matter]
    _contact(db, actor, visit, "reached", "undecided")  # 元のキーに戻っても、同じ予定の用件は続く
    assert _noticed(db)[0]["notice_id"] == first["notice_id"] and _open(db) == [matter]
    _contact(db, actor, visit)
    assert _noticed(db) == [] == _open(db)
    assert db.execute("SELECT count(*) FROM notice_acks WHERE unacked_at IS NULL").fetchone()[0] == 2


def test_the_notice_after_another_change_of_staff_names_the_matter_that_ended(world, clock):
    db, actor, patient, _ = world
    staff = [records.create(db, "staff", {"name": name, "qualifications": ["core.clerk"]}, actor=actor,
                            registry=REGISTRY)["staff_id"] for name in ("合成 乙", "合成 丙")]
    visit = _visit(db, actor, patient)
    clock(1)

    def agree_then_assign(staff_id):
        _contact(db, actor, visit)
        now = visits.visit(db, visit["visit_id"])
        _write(db, actor, "visit.update", id=visit["visit_id"], expected_version=now["version"], values={"staff_id": staff_id})
        return _noticed(db)

    agree_then_assign(staff[0])
    _matter(db, actor, patient)
    rows = agree_then_assign(staff[1])
    contacts.mark_ended(db, rows)
    assert _open(db) == [] and rows[0]["ended_contact"]["result_label"] == "返事待ち"


def test_a_contact_about_a_visits_date_needs_its_visit(world):
    db, actor, patient, _ = world
    values, visit = _values(patient, "absent", "", purpose="core.previsit"), _visit(db, actor, patient)
    for named in ({}, {"visit_id": visit["visit_id"]}):  # 訪問の番号だけでは、訪問の連絡の記録にならない
        with pytest.raises(InvalidFields) as refused:
            _write(db, actor, "contact.record", patient=patient, values={**values, **named})
        assert refused.value.fields == ["purpose"] and not db.execute("SELECT 1 FROM contact_logs").fetchone()
    assert _read(db, "patient-contacts", patient=str(patient))["choices"]["visit_purpose"] == "core.previsit"
    _contact(db, actor, visit, "absent", "")
    (thread,) = _read(db, "patient-contacts", patient=str(patient))["items"]
    del values["purpose"]
    _write(db, actor, "contact.record", patient=patient, after=thread["last_id"], values=values)
    assert len(_open(db)) == 1


def test_the_panel_lists_today_and_tomorrow_inside_the_scope(world):
    db, actor, patient, outside = world
    done = _visit(db, actor, patient, visit_date=TODAY)
    shown = _visit(db, actor, patient)
    hidden = _visit(db, actor, outside)
    _visit(db, actor, patient, visit_date=LATER)
    _contact(db, actor, done)
    assert {row["visit_id"] for row in _read(db, "visit-contacts")["items"]} == {shown["visit_id"], hidden["visit_id"]}
    assert [row["visit_id"] for row in _read(db, "visit-contacts", allowed={11})["items"]] == [shown["visit_id"]]


# ---- 実施・月の実績 ----

def test_completing_without_a_confirmed_contact_is_never_refused_and_keeps_the_reason(world):
    db, actor, patient, _ = world
    silent, told = _visit(db, actor, patient, visit_date=TODAY), _visit(db, actor, patient, visit_date=TODAY, start_time="13:00")
    for visit, extra in ((silent, {}), (told, {"contact_skip": "urgent"})):
        done = _write(db, actor, "visit.update", id=visit["visit_id"], expected_version=visit["version"],
                      values={"status": "done"}, **extra)["record"]
        assert done["status"] == "done"
    (row,) = db.execute("SELECT entity_id,after_json FROM audit_events WHERE kind='visit_contact.skip'").fetchall()
    assert row["entity_id"] == told["visit_id"] and json.loads(row["after_json"])["reason"] == "急な訪問"


def test_an_unknown_reason_leaves_the_visit_planned(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient, visit_date=TODAY)
    with pytest.raises(InvalidFields):
        _write(db, actor, "visit.update", id=visit["visit_id"], expected_version=visit["version"],
               values={"status": "done"}, contact_skip="合成")
    assert visits.visit(db, visit["visit_id"])["status"] == "planned"


def test_the_office_can_switch_the_question_off(world):
    db, actor, patient, _ = world
    visit = _visit(db, actor, patient)
    _setting(db, actor, "confirm_before_done", False)
    assert contacts.visit_contacts(db, [visit["visit_id"]])[visit["visit_id"]]["ask_before_done"] is False


def test_the_month_says_which_visits_have_a_record_without_reopening_its_review(world):
    db, actor, patient, _ = world
    recorded, bare = _visit(db, actor, patient), _visit(db, actor, patient, visit_date=LATER)
    before = monthly.review(db, REGISTRY, "2026-12")["hash"]
    _contact(db, actor, recorded, "absent", "")
    after = monthly.review(db, REGISTRY, "2026-12")
    assert after["hash"] == before
    (person,) = after["patients"]
    assert {row["visit_id"]: row["contact_recorded"] for row in person["visits"]} == {
        recorded["visit_id"]: True, bare["visit_id"]: False}


def test_the_month_does_not_ask_for_a_contact_of_a_kind_that_needs_none(world):
    db, actor, patient, _ = world
    asked = _visit(db, actor, patient)
    delivery, called = (_visit(db, actor, patient, kind="pharmacy.delivery", visit_date=day) for day in (TOMORROW, LATER))
    errand = _visit(db, actor, patient, kind="pharmacy.task.collection")
    _contact(db, actor, called, "absent", "")
    before = monthly.review(db, REGISTRY, "2026-12")["hash"]
    _setting(db, actor, "exempt_kinds", "pharmacy.delivery")
    after = monthly.review(db, REGISTRY, "2026-12")
    assert after["hash"] == before, "設定を変えても、月の確認はやり直しにならない"
    (person,) = after["patients"]
    assert {row["visit_id"]: (row["contact_recorded"], row["contact_required"]) for row in person["visits"]} == {
        asked["visit_id"]: (False, True), delivery["visit_id"]: (False, False), called["visit_id"]: (True, False),
        errand["visit_id"]: (False, False)}
