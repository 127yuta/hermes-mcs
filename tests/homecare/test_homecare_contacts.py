"""連絡の記録（#655）: 未解決の残り方・取消し・引継ぎ・文面に入る項目・患者の範囲・照会との連動 — 完全合成。"""
from contextlib import closing
import dataclasses
from datetime import datetime, timedelta
import sqlite3

import pytest

import homecare_api
import homecare_contact_texts as texts
import homecare_contacts as contacts
import homecare_facilities as facilities
import homecare_history
import homecare_keypersons as keypersons
import homecare_links as links
import homecare_notices as notices
import homecare_organizations as organizations
import homecare_store
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_notices
from homecare_contact_texts import ContactPurpose
from homecare_modules import Module, Registry
from homecare_records import InvalidFields
from homecare_store import transaction
from rx_testkit import historical

REGISTRY = kit.REGISTRY
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=visits.SITE_TIME)
CALLED = "2026-12-21T09:00"
OVERDUE = "pharmacy:pharmacy.rx_overdue:patient:1/prescription:1"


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
    family = keypersons.create(db, inside, {"name": "合成 家族", "relation": "長女", "phone": "001"}, actor=actor)
    return db, actor, inside, outside, family["keyperson_id"]


def _office(db, actor, patient, kind="medical", name="合成 医師"):
    """An office related to the patient, with one contact; returns the contact's id."""
    office = organizations.create(db, {"name": "合成の機関", "kind": kind, "phone": "002"}, actor=actor)["organization_id"]
    with transaction(db):
        contact = organizations.add_contact_tx(db, {"organization_id": office, "name": name, "role": "外来"}, actor=actor)
        organizations.link_tx(db, {"patient_id": patient, "organization_id": office, "started_on": "2026-01-01",
                                   "relation": "physician" if kind == "medical" else "other"}, actor=actor)
    return contact["contact_id"]


def _write(db, actor, op, *, allowed=None, **body):
    session = {"staff_id": actor, "auth_method": "session", "resident": True}
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed, actor_context=session)


def _values(family, **changed):
    return {"purpose": "core.other", "recipient_kind": "keyperson", "recipient_id": family, "channel": "phone",
            "direction": "out", "result": "absent", "contacted_at": CALLED, **changed}


def _record(db, actor, patient, family, **changed):
    return _write(db, actor, "contact.record", patient=patient, values=_values(family, **changed))["record"]


def _continue(db, actor, last, family, **changed):
    values = _values(family, **changed)
    del values["purpose"]
    return _write(db, actor, "contact.record", patient=last["patient_id"], after=last["contact_id"], values=values)["record"]


def _open(db, *, allowed=None):
    return [row["contact_id"] for row in
            homecare_api.read(db, "contact-followups", {}, registry=REGISTRY, allowed=allowed)["items"]]


def _threads(db, patient):
    return homecare_api.read(db, "patient-contacts", {"patient": str(patient)}, registry=REGISTRY, allowed=None)["items"]


# ---- 未解決の残り方 ----

def test_an_unanswered_call_stays_open_until_a_reply_and_a_reversal_reopens_it(world, clock):
    db, actor, patient, _outside, family = world
    first = _record(db, actor, patient, family)
    assert _open(db) == [first["contact_id"]]
    clock(365)  # 日がたっただけでは閉じない
    assert _open(db) == [first["contact_id"]]
    second = _continue(db, actor, first, family, result="voicemail")
    assert _open(db) == [second["contact_id"]]
    reply = _continue(db, actor, second, family, direction="in", result="replied", decision="confirmed")
    assert _open(db) == [] and reply["thread_id"] == first["contact_id"]
    undone = _write(db, actor, "contact.reverse", id=reply["contact_id"], reason="別の患者の返事")["record"]
    assert undone["reverses_id"] == reply["contact_id"] and _open(db) == [second["contact_id"]]
    (thread,) = _threads(db, patient)
    assert thread["open"] and thread["last_id"] == second["contact_id"]
    assert [bool(row["reversed"]) for row in thread["rows"]] == [True, False, False]
    assert thread["rows"][0]["reversed"]["reason"] == "別の患者の返事"


@pytest.mark.parametrize(("result", "stays"), [
    ("absent", True), ("voicemail", True), ("callback", True), ("waiting", True), ("reached", False), ("replied", False)])
def test_only_a_contact_without_a_reply_waits(world, result, stays):
    db, actor, patient, _outside, family = world
    assert bool(_open(db)) is False
    _record(db, actor, patient, family, result=result)
    assert bool(_open(db)) is stays


def test_a_record_is_reversed_once_with_a_reason_and_never_changed(world):
    db, actor, patient, _outside, family = world
    row = _record(db, actor, patient, family)
    with pytest.raises(ValueError, match="invalid_fields"):
        _write(db, actor, "contact.reverse", id=row["contact_id"], reason=" ")
    undone = _write(db, actor, "contact.reverse", id=row["contact_id"], reason="誤り")["record"]
    for target, code in ((row, "already_reversed"), (undone, "not_reversible")):
        with pytest.raises(ValueError, match=code):
            _write(db, actor, "contact.reverse", id=target["contact_id"], reason="誤り")
    for statement in ("UPDATE contact_logs SET memo='変更'", "DELETE FROM contact_logs"):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(statement)
    assert _open(db) == [] and _threads(db, patient)[0]["last_id"] is None


def test_only_the_last_record_of_a_matter_is_taken_back(world):
    db, actor, patient, _outside, family = world
    first = _record(db, actor, patient, family)
    second = _continue(db, actor, first, family)
    with pytest.raises(ValueError, match="version_conflict"):
        _write(db, actor, "contact.reverse", id=first["contact_id"], reason="誤り")
    for row in (second, first):
        _write(db, actor, "contact.reverse", id=row["contact_id"], reason="誤り")
    assert _open(db) == []


def test_the_next_assignee_and_deadline_stay_until_changed_or_settled(world):
    db, actor, patient, _outside, family = world
    other = kit.staff(db, actor)["staff_id"]
    first = _record(db, actor, patient, family, next_staff_id=other, due_date="2026-12-22", due_time="15:00")
    kept = _continue(db, actor, first, family)
    assert [kept[name] for name in ("next_staff_id", "due_date", "due_time")] == [other, "2026-12-22", "15:00"]
    cleared = _continue(db, actor, kept, family, next_staff_id=None, due_date="", due_time="")
    assert [cleared[name] for name in ("next_staff_id", "due_date", "due_time")] == [None, "", ""]
    with pytest.raises(ValueError, match="invalid_fields"):
        _continue(db, actor, cleared, family, result="replied", next_staff_id=other)


def test_a_later_record_by_someone_else_is_not_overwritten(world):
    db, actor, patient, _outside, family = world
    first = _record(db, actor, patient, family)
    _continue(db, actor, first, family)
    with pytest.raises(ValueError, match="version_conflict"):
        _continue(db, actor, first, family, result="replied")


@pytest.mark.parametrize("changed", [
    {"result": "unknown"}, {"channel": "mail"}, {"contacted_at": "2026-12-21T10:01"}, {"contacted_at": "2026-12-21"},
    {"purpose": "care.unknown"}, {"memo": "長" * 201}, {"due_time": "10:00"}, {"next_staff_id": 999}, {"visit_id": 999},
    {"notice_key": "core:core.no_next_visit:patient:999"}, {"recipient_name": "台帳にない相手"}, {"inquiry_id": 1},
    {"recipient_id": 999}, {"direction": "missed"}, {"direction": "missed", "channel": "fax", "result": "callback"}])
def test_a_malformed_record_is_refused(world, changed):
    db, actor, patient, _outside, family = world
    with pytest.raises(ValueError, match="invalid_fields"):
        _record(db, actor, patient, family, **changed)
    assert not db.execute("SELECT 1 FROM contact_logs").fetchone()


def test_a_missed_incoming_call_waits_for_the_call_back(world):
    db, actor, patient, _outside, family = world
    row = _record(db, actor, patient, family, direction="missed", result="callback")
    assert _open(db) == [row["contact_id"]]


# ---- 元のお知らせ ----

def test_a_contact_leaves_its_notice_and_ends_when_the_ledger_answers_the_notice(world):
    db, actor, patient, _outside, family = world
    key = f"core:core.no_next_visit:patient:{patient}"
    row = _record(db, actor, patient, family, notice_key=key)
    assert key in {notice["notice_id"] for notice in notices.listing(db, REGISTRY, visits.site_today())["items"]}
    assert _open(db) == [row["contact_id"]]
    visits.create(db, REGISTRY, {"patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": "2026-12-28",
                                 "start_time": "10:00"}, actor=actor)
    assert _open(db) == []
    assert [(item["open"], item["settled"]) for item in _threads(db, patient)] == [(False, True)]


def _plan(db, actor, patient, day):
    return _write(db, actor, "visit.create", values={"patient_id": patient, "kind": "pharmacy.home_visit",
                                                     "visit_date": day, "start_time": "10:00"})["record"]


@pytest.mark.parametrize("later", ["planned", "cancelled"])
def test_a_matter_its_notice_ended_does_not_come_back_with_the_same_notice(world, clock, later):
    db, actor, patient, _outside, family = world
    key = f"core:core.no_next_visit:patient:{patient}"
    first = _record(db, actor, patient, family, notice_key=key, due_date="2026-12-22")
    second = _continue(db, actor, first, family)
    visit = _plan(db, actor, patient, "2026-12-28")
    if later == "cancelled":
        _write(db, actor, "visit.update", id=visit["visit_id"], expected_version=visit["version"], values={"status": "cancelled"})
    clock(8)  # 訪問の日が過ぎ、次の予定がない
    assert key in {notice["notice_id"] for notice in notices.compute(db, REGISTRY, visits.site_today())}
    assert _open(db) == []
    (thread,) = _threads(db, patient)
    assert (thread["open"], thread["settled"], thread["last_id"]) == (False, True, second["contact_id"])
    assert [row["contact_id"] for row in thread["rows"]] == [second["contact_id"], first["contact_id"]]
    (end,) = db.execute("SELECT * FROM contact_logs WHERE settles_id IS NOT NULL").fetchall()
    assert (end["settles_id"], end["actor"]) == (second["contact_id"], actor)
    with pytest.raises(ValueError, match="not_reversible"):
        _write(db, actor, "contact.reverse", id=end["contact_id"], reason="誤り")
    _write(db, actor, "contact.reverse", id=second["contact_id"], reason="誤り")
    assert _open(db) == []  # 終わる前の記録に戻っても、用件は終わったまま
    again = _record(db, actor, patient, family, notice_key=key)
    assert _open(db) == [again["contact_id"]] and again["thread_id"] != first["thread_id"]
    more = _continue(db, actor, first, family)  # 人が続きを記録すれば、また返事を待つ
    assert _open(db) == [more["contact_id"], again["contact_id"]]


@pytest.mark.parametrize("replied", [False, True])
@pytest.mark.parametrize("kept", [False, True])
def test_what_staff_record_after_the_notice_is_gone_waits_for_a_reply(world, clock, replied, kept):
    db, actor, patient, _outside, family = world
    last = _record(db, actor, patient, family, notice_key=f"core:core.no_next_visit:patient:{patient}")
    if replied:
        last = _continue(db, actor, last, family, result="replied")
    if kept:
        _plan(db, actor, patient, "2026-12-28")
    else:  # 終わりの行がまだ書かれていない
        visits.create(db, REGISTRY, {"patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": "2026-12-28",
                                     "start_time": "10:00"}, actor=actor)
    more = _continue(db, actor, last, family, result="callback", due_date="2026-12-22")  # 決まった時刻を伝える電話
    _write(db, actor, "contact.record", patient=patient, values=_values(family, result="reached"))  # 次の書込みでも閉じない
    assert _open(db) == [more["contact_id"]]
    thread = next(item for item in _threads(db, patient) if item["thread_id"] == more["thread_id"])
    assert (thread["open"], thread["settled"]) == (True, False)
    assert db.execute("SELECT count(*) FROM contact_logs WHERE settles_id IS NOT NULL").fetchone()[0] == 1
    _write(db, actor, "contact.reverse", id=more["contact_id"], reason="誤り")
    assert _open(db) == []


def test_a_notice_that_comes_back_names_the_contact_it_ended(world):
    db, actor, patient, _outside, family = world
    key = f"core:core.no_next_visit:patient:{patient}"

    def ended():
        rows = homecare_api.read(db, "notices", {}, registry=REGISTRY, allowed=None)["items"]
        return next(row.get("ended_contact") for row in rows if row["notice_id"] == key)

    _record(db, actor, patient, family, notice_key=key, result="callback")
    assert ended() is None
    visit = _plan(db, actor, patient, "2026-12-28")
    _write(db, actor, "visit.update", id=visit["visit_id"], expected_version=visit["version"], values={"status": "cancelled"})
    assert _open(db) == [] and ended()["result_label"] == "折り返し待ち" and ended()["contacted_at"] == CALLED
    _record(db, actor, patient, family, notice_key=key)  # 新しい用件が返事を待つ
    assert ended() is None


@pytest.mark.parametrize("visited", [False, True])
def test_enabling_or_disabling_an_occupation_ends_no_matter(world, visited):
    db, actor, patient, _outside, family = world
    several = Registry([*REGISTRY.modules[1:], Module("care", "合成職種", visit_kinds={"care.visit": "合成の訪問"})])

    def waits(registry):
        contacts.settle(db, registry, actor=actor)
        return [row["contact_id"] for row in contacts.open_followups(db, registry)["items"]]

    if visited:
        _plan(db, actor, patient, "2026-12-01")
    alone = _record(db, actor, patient, family, notice_key=f"core:core.no_next_visit:patient:{patient}")["contact_id"]
    assert waits(several) == [alone]
    both = [alone]
    if visited:
        with transaction(db):
            both.append(contacts.record_tx(db, several, patient, _values(
                family, notice_key=f"core:core.no_next_visit:patient:{patient}/pharmacy"), actor=actor)["contact_id"])
    assert waits(several) == both and waits(REGISTRY) == both
    visits.create(db, REGISTRY, {"patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": "2026-12-28",
                                 "start_time": "10:00"}, actor=actor)
    assert waits(several) == []


def test_a_visit_entered_after_the_fact_leaves_the_matter_open(world):
    db, actor, patient, _outside, family = world
    row = _record(db, actor, patient, family, notice_key=f"core:core.no_next_visit:patient:{patient}")
    _plan(db, actor, patient, "2026-12-20")  # 次の訪問は決まらないまま
    assert _open(db) == [row["contact_id"]]


def test_a_restricted_launch_ends_no_matter_outside_its_scope(world):
    db, actor, patient, outside, family = world
    _record(db, actor, outside, family, recipient_kind="patient", recipient_id=outside,
            notice_key=f"core:core.no_next_visit:patient:{outside}")
    visits.create(db, REGISTRY, {"patient_id": outside, "kind": "pharmacy.home_visit", "visit_date": "2026-12-28",
                                 "start_time": "10:00"}, actor=actor)
    _write(db, actor, "contact.record", allowed={11}, patient=patient, values=_values(family))
    assert not db.execute("SELECT 1 FROM contact_logs WHERE settles_id IS NOT NULL").fetchone()


def test_a_notice_another_modules_notice_replaces_is_not_gone(world, monkeypatch):
    db, actor, patient, _outside, family = world
    key = f"core:core.no_next_visit:patient:{patient}"
    row = _record(db, actor, patient, family, notice_key=key)
    monkeypatch.setattr(pharmacy_notices, "rows", lambda _db, _today: [{
        "rule": pharmacy_notices.NO_VISIT, "patient_id": patient, "key": f"patient:{patient}/prescription:1",
        "supersedes": "core.no_next_visit", "detail": "合成"}])
    assert key not in {notice["notice_id"] for notice in notices.compute(db, REGISTRY, visits.site_today())}
    _write(db, actor, "contact.record", patient=patient, values=_values(family, result="reached"))
    assert _open(db) == [row["contact_id"]]


def test_a_notice_that_only_ran_out_of_days_or_was_switched_off_settles_nothing(world, monkeypatch, clock):
    db, actor, patient, _outside, family = world
    state = {"until": "2026-12-25", "failed": False}

    def compute(_db, _registry, today, *, unavailable=None):
        if state["failed"] and unavailable is not None:
            unavailable.append({"module": "pharmacy", "label": "薬局"})
        return [{"notice_id": OVERDUE, "patient_id": patient}] if today <= state["until"] else []

    monkeypatch.setattr(notices, "compute", compute)
    row = _record(db, actor, patient, family, notice_key=OVERDUE)
    clock(30)
    state["until"] = ""  # 条件そのものが消えた。ただし規則は無効のまま
    assert _open(db) == [row["contact_id"]]
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
               "VALUES(?,'pharmacy','true',NULL,1,1)", (pharmacy_notices.SWITCHES[pharmacy_notices.OVERDUE],))
    db.commit()
    assert _open(db) == []
    state["failed"] = True  # 読めないときは消えたとみなさない
    assert _open(db) == [row["contact_id"]]
    state.update(failed=False, until="2026-12-25")  # 知らせる日数が過ぎただけ
    assert _open(db) == [row["contact_id"]]


def test_a_longer_grace_ends_no_matter_and_the_next_prescription_does(world):
    db, actor, patient, _outside, family = world

    def setting(key, value, version):
        _write(db, actor, "settings.update", reason="合成の理由",
               changes=[{"key": key, "value": value, "expected_version": version}])

    def issue(day):
        historical(db, {"patient_id": patient, "institution": "合成医院", "issued_on": day, "prescription_kind": "regular",
                        "lines": [{"drug_name": "合成薬", "days": 14, "started_on": None}]}, actor=actor)

    issue("2026-12-05")  # 見込み日は 2026-12-19
    setting(pharmacy_notices.SWITCHES[pharmacy_notices.OVERDUE], True, 0)
    row = _record(db, actor, patient, family, notice_key=OVERDUE)
    setting(pharmacy_notices.GRACE, 5, 0)
    assert OVERDUE not in {item["notice_id"] for item in notices.compute(db, REGISTRY, visits.site_today())}
    assert _open(db) == [row["contact_id"]]
    setting(pharmacy_notices.GRACE, 1, 1)
    assert _open(db) == [row["contact_id"]]
    setting(pharmacy_notices.GRACE, 5, 2)
    issue("2026-12-20")
    assert _open(db) == []


# ---- 文面 ----

def _text(db, actor, patient, kind, ident, purpose, **fields):
    return _write(db, actor, "contact.text", patient=patient, values={
        "purpose": purpose, "recipient_kind": kind, "recipient_id": ident, "fields": fields})["text"]


def test_a_text_for_family_or_a_facility_takes_no_drug_or_free_words(world):
    db, actor, patient, _outside, family = world
    home = facilities.create_facility(db, {"name": "合成ホーム", "kind_code": "group_home"}, actor=actor)["facility_id"]
    desk = db.execute("INSERT INTO facility_contacts(facility_id,role,phone,created_at,updated_at) VALUES(?,'受付','003',1,1)",
                      (home,)).lastrowid
    db.commit()
    facilities.start_residency(db, {"patient_id": patient, "facility_id": home, "started_on": "2026-12-01"}, actor=actor)
    nurse = _office(db, actor, patient, kind="nursing", name="合成 看護")
    days = {"old_date": "2026-12-22", "new_date": "2026-12-24"}
    for kind, ident in (("patient", patient), ("keyperson", family), ("facility", desk), ("organization", nurse)):
        text = _text(db, actor, patient, kind, ident, "core.schedule_change", **days)
        assert "合成 中様" in text and "12月24日" in text and "{" not in text and "時刻" not in text
        for purpose, fields in (("pharmacy.proposal", {"drug": "合成薬A", "proposal": "合成の提案"}),
                                ("pharmacy.rx_missing", {"expected_on": "2026-12-20", "needed_by": "2026-12-24"})):
            with pytest.raises(ValueError, match="invalid_fields"):
                _text(db, actor, patient, kind, ident, purpose, **fields)
        for extra in ({"drug": "合成薬A"}, {"memo": "合成のメモ"}, {"new_time": "合成薬A"}):
            with pytest.raises(ValueError, match="invalid_fields"):
                _text(db, actor, patient, kind, ident, "core.schedule_change", **days, **extra)


def test_a_text_is_given_with_its_output_record_and_never_holds_a_memo(world):
    db, actor, patient, _outside, family = world
    doctor = _office(db, actor, patient)
    _record(db, actor, patient, family, recipient_kind="organization", recipient_id=doctor, memo="合成の内緒のメモ")
    text = _text(db, actor, patient, "organization", doctor, "pharmacy.proposal", drug="合成薬A", proposal="合成の提案")
    assert "合成薬A" in text and "合成の提案" in text and "内緒" not in text
    (event,) = db.execute("SELECT report,fieldset,scope_json FROM output_events").fetchall()
    assert event["report"] == "contact-text" and "合成薬A" not in event["scope_json"]
    # メモは変更の履歴にも写さない
    assert "内緒" not in "".join(str(tuple(row)) for row in db.execute("SELECT * FROM audit_events"))


def test_no_declared_text_reaches_a_general_recipient_with_more_than_dates():
    for purpose in REGISTRY.contact_purposes.values():
        if texts.GENERAL in purpose.groups:
            assert {texts.FIELDS[name].kind for name in purpose.fields} <= {"date", "time"}


@pytest.mark.parametrize("template", ["{disease}", "{memo}", "{patient", "{}"])
def test_a_text_with_an_unknown_field_is_refused_at_the_declaration(template):
    with pytest.raises(ValueError, match="unknown field"):
        ContactPurpose("合成", template)


def test_a_purpose_belongs_to_its_module_and_keeps_its_name_when_the_module_is_off(world):
    with pytest.raises(ValueError, match="outside its namespace"):
        Module("care", "合成職種", contact_purposes={"nursing.call": ContactPurpose("合成")})
    with pytest.raises(ValueError, match="malformed contact purpose"):
        Module("care", "合成職種", contact_purposes={"care.call": "合成"})  # pyright: ignore[reportArgumentType]
    db, actor, patient, _outside, family = world
    _record(db, actor, patient, family, purpose="pharmacy.rx_missing")
    alone = Registry([], bundled=REGISTRY.modules[1:])
    (thread,) = contacts.for_patient(db, alone, patient)["items"]
    assert thread["rows"][0]["purpose_label"] == "処方箋の確認" and thread["open"]
    assert "pharmacy.rx_missing" not in alone.describe()["contact_purposes"]


# ---- 相手と患者の範囲 ----

def test_recipients_are_only_the_patients_own_register_entries(world):
    db, actor, patient, outside, family = world
    doctor = _office(db, actor, patient)
    stranger = _office(db, actor, outside)
    assert [(row["kind"], row["id"], row["phone"]) for row in contacts.recipients(db, patient)] == [
        ("patient", patient, "000-0000-0000"), ("keyperson", family, "001"), ("organization", doctor, "002")]
    for kind, ident in (("organization", stranger), ("patient", outside)):
        with pytest.raises(ValueError, match="invalid_fields"):
            _record(db, actor, patient, family, recipient_kind=kind, recipient_id=ident)
    db.execute("UPDATE patient_organizations SET ended_on='2026-12-20' WHERE patient_id=?", (patient,))
    assert "organization" not in {row["kind"] for row in contacts.recipients(db, patient)}


def test_a_patient_outside_the_scope_is_refused_and_left_out_of_the_list(world):
    db, actor, patient, outside, family = world
    row = _record(db, actor, patient, family)
    hidden = _record(db, actor, outside, family, recipient_kind="patient", recipient_id=outside)
    assert _open(db, allowed={11}) == [row["contact_id"]] and _open(db, allowed=set()) == []
    values = _values(family, recipient_kind="patient", recipient_id=outside)
    for op, body in (("contact.record", {"patient": outside, "values": values}),
                     ("contact.text", {"patient": outside, "values": {}}),
                     ("contact.reverse", {"id": hidden["contact_id"], "reason": "合成"})):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, actor, op, allowed={11}, **body)
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, "patient-contacts", {"patient": str(outside)}, registry=REGISTRY, allowed={11})
    with pytest.raises(ValueError, match="not_found"):  # 別の患者の用件へは続けられない
        _write(db, actor, "contact.record", patient=patient, after=hidden["contact_id"],
               values={name: value for name, value in _values(family).items() if name != "purpose"})


# ---- 照会 ----

def _draft(db, actor, patient):
    return _write(db, actor, "pharmacy/inquiry.save", values={
        "patient_id": patient, "kind": "proposal", "category": "residual", "target_drug": "合成薬A", "content": "合成の提案",
        "rationale": "合成の検討", "to_whom": "合成医", "channel": "phone"})["record"]


def test_sending_an_inquiry_records_the_contact_once_and_its_answer_closes_it(world):
    db, actor, patient, _outside, _family = world
    doctor = _office(db, actor, patient)
    draft = _draft(db, actor, patient)
    sent = _write(db, actor, "pharmacy/inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at=CALLED,
                  contact={"recipient_kind": "organization", "recipient_id": doctor})["record"]
    assert sent["status"] == "sent" and "contact" not in sent
    (thread,) = _threads(db, patient)
    assert thread["open"] and [row["inquiry_id"] for row in thread["rows"]] == [draft["inquiry_id"]]
    assert [(row["inquiry_module"], row["inquiry_kind"], row["inquiry_version"]) for row in thread["rows"]] == [
        ("pharmacy", "proposal", 2)]
    # 連絡を続けて記録しても、照会は確定しない
    _write(db, actor, "contact.record", patient=patient, after=thread["last_id"], values={
        "recipient_kind": "organization", "recipient_id": doctor, "channel": "phone", "direction": "out",
        "result": "voicemail", "contacted_at": "2026-12-21T09:30"})
    row = db.execute("SELECT status,version,answered_at FROM pharmacy_inquiries").fetchone()
    assert tuple(row) == ("sent", 2, None)
    refs = db.execute("SELECT inquiry_module,inquiry_kind,inquiry_id,inquiry_version FROM contact_logs "
                      "ORDER BY contact_id").fetchall()
    assert [tuple(row) for row in refs] == [("pharmacy", "proposal", draft["inquiry_id"], 2)] * 2
    _write(db, actor, "pharmacy/inquiry.answer", id=draft["inquiry_id"], expected_version=2, answered_at="2026-12-21T09:45",
           answer="合成の回答", answer_source="合成医")
    assert _open(db) == [] and _threads(db, patient)[0]["rows"][0]["result"] == "replied"
    _write(db, actor, "pharmacy/inquiry.answer", id=draft["inquiry_id"], expected_version=3, answered_at="2026-12-21T09:45",
           answer="合成の回答の訂正", answer_source="合成医", reason="誤記")
    assert db.execute("SELECT count(*) FROM contact_logs").fetchone()[0] == 3


def test_an_answer_correction_does_not_close_a_later_callback_in_the_same_thread(world):
    db, actor, patient, _outside, _family = world
    doctor = _office(db, actor, patient)
    draft = _draft(db, actor, patient)
    _write(db, actor, "pharmacy/inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at=CALLED,
           contact={"recipient_kind": "organization", "recipient_id": doctor})
    _write(db, actor, "pharmacy/inquiry.answer", id=draft["inquiry_id"], expected_version=2, answered_at="2026-12-21T09:45",
           answer="合成の回答", answer_source="合成医")
    (thread,) = _threads(db, patient)
    callback = _write(db, actor, "contact.record", patient=patient, after=thread["last_id"], values={
        "recipient_kind": "organization", "recipient_id": doctor, "channel": "phone", "direction": "out",
        "result": "callback", "contacted_at": "2026-12-21T09:50"})["record"]
    assert _open(db) == [callback["contact_id"]]

    _write(db, actor, "pharmacy/inquiry.answer", id=draft["inquiry_id"], expected_version=3, answered_at="2026-12-21T09:45",
           answer="合成の回答の訂正", answer_source="合成医", reason="誤記")

    assert _open(db) == [callback["contact_id"]]
    (thread,) = _threads(db, patient)
    assert thread["open"] and thread["last_id"] == callback["contact_id"]
    assert [row["result"] for row in thread["rows"]] == ["callback", "replied", "waiting"]


def test_a_reopened_inquiry_matter_is_closed_by_a_correction_and_ended_by_withdrawal(world):
    db, actor, patient, _outside, _family = world
    doctor = _office(db, actor, patient)
    draft = _draft(db, actor, patient)
    _write(db, actor, "pharmacy/inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at=CALLED,
           contact={"recipient_kind": "organization", "recipient_id": doctor})
    _write(db, actor, "pharmacy/inquiry.answer", id=draft["inquiry_id"], expected_version=2, answered_at="2026-12-21T09:45",
           answer="合成の回答", answer_source="合成医")
    reply = db.execute("SELECT contact_id FROM contact_logs WHERE result='replied'").fetchone()["contact_id"]
    _write(db, actor, "contact.reverse", id=reply, reason="合成の取り消し")
    assert len(_open(db)) == 1

    _write(db, actor, "pharmacy/inquiry.answer", id=draft["inquiry_id"], expected_version=3, answered_at="2026-12-21T09:45",
           answer="合成の訂正回答", answer_source="合成医", reason="誤記")
    assert _open(db) == []
    corrected = db.execute("SELECT contact_id,inquiry_version FROM contact_logs WHERE result='replied' ORDER BY contact_id DESC").fetchone()
    assert corrected["inquiry_version"] == 2
    _write(db, actor, "contact.reverse", id=corrected["contact_id"], reason="合成の再確認")
    assert len(_open(db)) == 1

    _write(db, actor, "pharmacy/inquiry.withdraw", id=draft["inquiry_id"], expected_version=4, reason="合成の取下げ")
    assert _open(db) == []
    thread = next(item for item in _threads(db, patient) if item["rows"][0]["inquiry_id"])
    assert thread["settled"] and not thread["open"]


def test_withdrawing_an_inquiry_ends_its_matter_without_a_reply(world):
    db, actor, patient, _outside, family = world
    doctor = _office(db, actor, patient)
    other = _record(db, actor, patient, family)
    draft = _draft(db, actor, patient)
    _write(db, actor, "pharmacy/inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at=CALLED,
           contact={"recipient_kind": "organization", "recipient_id": doctor})
    assert len(_open(db)) == 2
    with pytest.raises(InvalidFields):
        _write(db, actor, "pharmacy/inquiry.withdraw", id=draft["inquiry_id"], expected_version=2, reason="")
    assert len(_open(db)) == 2
    record = _write(db, actor, "pharmacy/inquiry.withdraw", id=draft["inquiry_id"], expected_version=2, reason="合成の理由")["record"]
    assert record["status"] == "withdrawn" and _open(db) == [other["contact_id"]]
    thread = next(item for item in _threads(db, patient) if item["rows"][0]["inquiry_id"])
    assert (thread["open"], thread["settled"], [row["result"] for row in thread["rows"]]) == (False, True, ["waiting"])
    kinds = [row[0] for row in db.execute("SELECT kind FROM audit_events WHERE kind GLOB 'contact.*' ORDER BY event_id")]
    assert kinds == ["contact.record", "contact.record", "contact.withdraw"]
    assert homecare_history.kind_label("contact.withdraw") == "照会の取下げによる連絡の終了"


def test_an_inquiry_without_a_recipient_is_sent_as_before_and_a_wrong_one_saves_neither(world):
    db, actor, patient, _outside, family = world
    draft = _draft(db, actor, patient)
    for contact in ({"recipient_kind": "keyperson", "recipient_id": 999}, {"recipient_id": family}, "合成"):
        with pytest.raises(ValueError, match="invalid_fields"):
            _write(db, actor, "pharmacy/inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at=CALLED,
                   contact=contact)
    with pytest.raises(InvalidFields) as refused:  # 時計が進んだ端末。照会の入力欄の名前で返す
        _write(db, actor, "pharmacy/inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at="2026-12-21T10:01",
               contact={"recipient_kind": "keyperson", "recipient_id": family})
    assert refused.value.fields == ["sent_at"]
    assert db.execute("SELECT status FROM pharmacy_inquiries").fetchone()[0] == "draft"
    _write(db, actor, "pharmacy/inquiry.send", id=draft["inquiry_id"], expected_version=1, sent_at=CALLED)
    assert not db.execute("SELECT 1 FROM contact_logs").fetchone()


# ---- 照会の複合参照（#1990） ----

def _inquiry_registry():
    purposes = {"inquiry": ContactPurpose("合成の照会")}
    clinic = Module("clinic", "合成診療", contact_purposes={"clinic.inquiry": purposes["inquiry"]})
    nursing = Module("nursing", "合成看護", contact_purposes={"nursing.inquiry": purposes["inquiry"]})
    return Registry([clinic, nursing])


def _inquiry_contact(db, actor, patient, family, registry, module, *, kind="instruction", ident=100, version=1):
    return contacts.record_tx(db, registry, patient, _values(
        family, purpose=f"{module}.inquiry", result="waiting", recipient_kind="keyperson", recipient_id=family),
        inquiry=contacts.inquiry_reference(module, kind, ident, version), actor=actor)


def _contact_results(db, patient):
    return {row["thread_id"]: row for row in db.execute(
        "SELECT thread_id,result,inquiry_module,inquiry_kind,inquiry_version FROM contact_logs WHERE patient_id=?",
        (patient,))}


@pytest.mark.parametrize("clinic_first", [True, False])
def test_the_same_inquiry_number_in_two_professions_closes_only_the_matching_matter(world, clinic_first):
    db, actor, patient, _outside, family = world
    registry = _inquiry_registry()
    pair = [("clinic", "instruction"), ("nursing", "instruction")]
    if not clinic_first:
        pair.reverse()
    with transaction(db):
        rows = {module: _inquiry_contact(db, actor, patient, family, registry, module, kind=kind)
                for module, kind in pair}
        contacts.record_reply_tx(db, patient, contacts.inquiry_reference("clinic", "instruction", 100, 1),
                                 "2026-12-21T09:30", actor=actor)
    found = _contact_results(db, patient)
    assert found[rows["clinic"]["thread_id"]]["result"] == "replied"
    assert found[rows["nursing"]["thread_id"]]["result"] == "waiting"
    reply = db.execute("SELECT inquiry_module,inquiry_kind,inquiry_id,inquiry_version FROM contact_logs "
                       "WHERE result='replied'").fetchone()
    assert tuple(reply) == ("clinic", "instruction", 100, 1)


@pytest.mark.parametrize(("part", "value"), [
    ("patient", "other"), ("module", "nursing"), ("kind", "order"), ("id", 101), ("version", 2)])
def test_an_inquiry_reply_needs_the_patient_owner_kind_id_and_version(world, part, value):
    db, actor, patient, outside, family = world
    registry = _inquiry_registry()
    with transaction(db):
        row = _inquiry_contact(db, actor, patient, family, registry, "clinic")
        inquiry = {"patient": patient, "module": "clinic", "kind": "instruction", "id": 100, "version": 1,
                   part: outside if value == "other" else value}
        contacts.record_reply_tx(db, inquiry.pop("patient"), contacts.inquiry_reference(
            inquiry["module"], inquiry["kind"], inquiry["id"], inquiry["version"]), "2026-12-21T09:30", actor=actor)
        assert _contact_results(db, patient)[row["thread_id"]]["result"] == "waiting"
        contacts.record_reply_tx(db, patient, contacts.inquiry_reference("clinic", "instruction", 100, 1),
                                 "2026-12-21T09:30", actor=actor)
    assert _contact_results(db, patient)[row["thread_id"]]["result"] == "replied"


def test_duplicate_open_threads_for_one_inquiry_are_left_for_confirmation(world):
    db, actor, patient, _outside, family = world
    registry = _inquiry_registry()
    inquiry = contacts.inquiry_reference("clinic", "instruction", 100, 1)
    with transaction(db):
        first = _inquiry_contact(db, actor, patient, family, registry, "clinic")
        second = _inquiry_contact(db, actor, patient, family, registry, "clinic")
        contacts.record_reply_tx(db, patient, inquiry, "2026-12-21T09:30", actor=actor)
    found = _contact_results(db, patient)
    assert [found[row["thread_id"]]["result"] for row in (first, second)] == ["waiting", "waiting"]


def test_new_inquiry_contacts_must_carry_their_composite_reference(world):
    db, actor, patient, _outside, family = world
    registry = _inquiry_registry()
    inquiry = contacts.inquiry_reference("clinic", "instruction", 100, 1)
    for change in ({"inquiry_module": ""}, {"inquiry_kind": ""}, {"inquiry_id": 0}, {"inquiry_version": 0}):
        with transaction(db), pytest.raises(ValueError, match="bad_inquiry"):
            contacts.record_tx(db, registry, patient, _values(family, purpose="clinic.inquiry"),
                               inquiry={**inquiry, **change}, actor=actor)


# ---- 履歴の名前と更新 ----

def test_the_audit_kinds_have_names():
    assert homecare_history.kind_label("contact.record") == "連絡の記録"
    assert homecare_history.kind_label("contact.reverse") == "連絡の記録の取消し"
    assert homecare_history.kind_label("contact.settle") == "お知らせが消えた連絡の終了"


def test_a_ledger_before_the_contacts_upgrades_with_its_rows(tmp_path):
    core, pharmacy = REGISTRY.modules[0], kit.pharmacy_before_core_coverages(tmp_path)
    entries = homecare_store._compiled_migrations(core.migrations)
    (number,) = [entry[0] for entry in entries if entry[1].endswith("_contact_logs.sql")]
    folder = tmp_path / "before"
    folder.mkdir()
    for _number, name, sql, _digest in entries[:number - 1]:
        (folder / name).write_text(sql, encoding="utf-8")
    path = tmp_path / "homecare.db"
    with closing(homecare_store.connect(path, [dataclasses.replace(core, migrations=folder), pharmacy])) as db:
        actor = kit.first_staff(db)["staff_id"]
        patient = kit.old_row(db, "patients", name="合成 患者", phone="0")
    with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
        row = _record(db, actor, patient, None, recipient_kind="patient", recipient_id=patient)
        assert row["thread_id"] == row["contact_id"] == 1


def test_a_legacy_pharmacy_inquiry_contact_keeps_its_owner_and_can_be_closed(tmp_path):
    core = kit.through(REGISTRY.modules[0], "contact_inquiry_references", tmp_path / "core", before=True)
    path = tmp_path / "homecare.db"
    with closing(homecare_store.connect(path, [core, REGISTRY.modules[1]])) as db:
        actor = kit.first_staff(db)["staff_id"]
        patient = kit.patient(db, actor)["patient_id"]
        db.execute(
            "INSERT INTO contact_logs(contact_id,thread_id,patient_id,visit_id,purpose,recipient_kind,recipient_id,"
            "recipient_name,channel,direction,result,decision,contacted_at,next_staff_id,due_date,due_time,notice_key,"
            "inquiry_id,memo,reverses_id,settles_id,actor,created_at) "
            "VALUES(1,1,?,NULL,'pharmacy.proposal','patient',?,'合成 患者','phone','out','waiting','',"
            "'2026-12-20T09:00',NULL,'','','',100,'',NULL,NULL,?,0)", (patient, patient, actor))
    with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
        row = db.execute("SELECT inquiry_module,inquiry_kind,inquiry_version FROM contact_logs").fetchone()
        assert tuple(row) == ("pharmacy", "", None)
        with transaction(db):
            contacts.record_reply_tx(db, patient, contacts.inquiry_reference("pharmacy", "proposal", 100, 2),
                                     "2026-12-21T09:30", actor=actor)
        row = db.execute("SELECT result,inquiry_module FROM contact_logs ORDER BY contact_id DESC LIMIT 1").fetchone()
        assert tuple(row) == ("replied", "pharmacy")


def test_change_list_refers_to_one_waiting_thread_even_after_reversal(world):
    db, actor, patient, _, family = world
    first = _record(db, actor, patient, family, result="callback", due_date=visits.site_today(), due_time="14:00")

    def pending():
        return homecare_api.read(db, "pharmacy/change-worklist", {"actor": actor, "date": visits.site_today()},
                                 registry=REGISTRY, allowed={11}, actor_context={
                                     "staff_id": actor, "auth_method": "session", "resident": True})["items"]

    row, = pending()
    assert row["id"] == first["thread_id"] and row["version"] == _open(db)[0]
    answer = _continue(db, actor, first, family, direction="in", result="replied")
    assert pending() == []
    _write(db, actor, "contact.reverse", id=answer["contact_id"], reason="合成の取り消し")
    assert pending() == [row] and _open(db) == [first["contact_id"]]
