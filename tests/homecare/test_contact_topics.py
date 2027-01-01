"""同じ相手への確認候補と、通話単位の記録を完全合成の台帳で検証する。"""
from contextlib import closing
from datetime import datetime
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from contact_topic_testkit import Calls
import homecare_carryovers
import homecare_contact_topics
import homecare_contacts
import homecare_keypersons
import homecare_organizations
from homecare_store import Conflict, transaction
import homecare_visits
import homecare_write_requests
import homecare_testkit as kit
from homecare_contact_texts import ContactPurpose
from homecare_modules import Module, Registry


@pytest.fixture
def calls(tmp_path, monkeypatch):
    now = datetime(2026, 12, 22, 10, tzinfo=homecare_visits.SITE_TIME)
    monkeypatch.setattr(homecare_visits, "site_now", lambda: now)
    with closing(kit.connect(tmp_path / "topics.db")) as db:
        yield Calls(db)


def test_filter_by_patient_and_current_office_before_paging(calls):
    c = calls
    with transaction(c.db):
        late = c.start(due_date="2026-12-23", due_time="14:00")
        for _ in range(51):
            c.start(recipient=c.another, memo="別機関")
        other = c.start(patient=c.other, memo="同姓の別患者")
        c.start(recipient=c.family, recipient_kind="keyperson", memo="家族用")
        early = c.start(due_date="2026-12-23", due_time="11:00")
        for _ in range(26):
            c.start()
    changes = c.db.total_changes
    first = c.read(allowed={11})
    second = c.read(offset=25, allowed={11}, selected=str(early["thread_id"]))
    assert first["separate_topics"] == second["separate_topics"]
    pages = [first, c.read(separate_offset="25"), c.read(separate_offset=50)]
    assert [page["separate_more"] for page in pages] == [True, True, False]
    separate = [item for page in pages for item in page["separate_topics"]]
    assert len({item["thread_id"] for item in separate}) == len(separate) == 52
    assert other["thread_id"] not in {item["thread_id"] for item in separate}
    assert all(page["items"] == first["items"] for page in pages)
    with pytest.raises(ValueError, match="bad_request"):
        c.read(separate_offset=-1)
    rows = first["items"] + second["items"]
    assert len(first["items"]) == 25 and first["more"] and not second["more"]
    assert [row["thread_id"] for row in rows[:2]] == [early["thread_id"], late["thread_id"]]
    assert second["selected"] == [rows[0]]
    assert len({row["thread_id"] for row in rows}) == len(rows) == 28
    assert not any(word in json.dumps(rows, ensure_ascii=False) for word in ("別機関", "同姓の別患者", "家族用"))
    assert rows[-1]["state"] == "undated"
    with pytest.raises(Conflict):
        c.read(thread=other["thread_id"], after=other["contact_id"])
    with pytest.raises(ValueError, match="project_not_allowed"):
        c.read(patient=c.other, allowed={11})
    with pytest.raises(Conflict):
        c.read(recipient_kind="mcs", recipient_id=999)
    assert c.db.total_changes == changes


def test_renamed_or_removed_recipient_is_not_reused(calls):
    c = calls
    original = c.start()
    prior = c.read()
    with transaction(c.db):
        homecare_organizations.update_contact_tx(c.db, c.office, {"name": "新しい担当"}, expected_version=1, actor=c.actor)
    fresh = c.read()
    assert prior["recipient_version"] != fresh["recipient_version"]
    assert c.read(thread=original["thread_id"], after=original["contact_id"])["contact"]["recipient_name"] == original["recipient_name"]
    c.start(recipient=c.family, recipient_kind="keyperson")
    homecare_keypersons.deactivate(c.db, c.family, expected_version=1, actor=c.actor)
    with pytest.raises(Conflict):
        c.read(recipient_kind="keyperson", recipient_id=c.family)


def test_inquiry_and_corresponding_contact_are_one_read_only_topic(calls):
    c = calls
    sent = c.inquiry()
    changes = c.db.total_changes
    item, = c.read()["items"]
    detail = c.read(thread=item["thread_id"], after=item["after"])
    assert detail["contact"]["inquiry_id"] == detail["inquiry"]["inquiry_id"] == sent["inquiry_id"]
    assert detail["inquiry"]["content"] == "合成の提案"
    assert c.db.total_changes == changes
    c.write("pharmacy/inquiry.answer", id=sent["inquiry_id"], expected_version=sent["version"],
            answered_at="2026-12-20T09:45", answer="合成の回答", answer_source="合成医")
    assert c.read()["items"] == []
    with pytest.raises(Conflict):
        c.read(thread=item["thread_id"], after=item["after"])


def test_same_numbered_inquiries_are_read_from_their_owning_modules(calls):
    c = calls
    sent = c.inquiry()
    ident = sent["inquiry_id"]
    c.db.execute("CREATE TABLE nursing_inquiries (inquiry_id INTEGER PRIMARY KEY, patient_id INTEGER, kind TEXT,"
                 "version INTEGER, subject TEXT, content TEXT)")
    c.db.execute("INSERT INTO nursing_inquiries VALUES(?,?,?,?,?,?)",
                 (ident, c.patient, "instruction", 4, "合成の看護対象", "合成の看護照会"))
    state = {"fail": False}

    def nursing_inquiries(db, patient_id, refs):
        if state["fail"]:
            raise RuntimeError("合成の読取失敗")
        wanted = {ref["id"] for ref in refs}
        return {(row["kind"], row["inquiry_id"]):
                {**dict(row), "fields": [["照会内容", row["content"]]]}
                for row in db.execute(
            "SELECT * FROM nursing_inquiries WHERE patient_id=? AND inquiry_id IN (SELECT value FROM json_each(?))",
            (patient_id, json.dumps(sorted(wanted))))}

    nursing = Module("nursing", "合成看護", api=SimpleNamespace(inquiries_for_contacts=nursing_inquiries),
                     contact_purposes={"nursing.inquiry": ContactPurpose("合成の看護照会")})
    registry = Registry([kit.REGISTRY.modules[1], nursing])
    c.registry = registry
    inquiry = homecare_contacts.inquiry_reference("nursing", "instruction", ident, 4)
    with transaction(c.db):
        nursing_contact = homecare_contacts.record_tx(c.db, registry, c.patient, {
            "purpose": "nursing.inquiry", "recipient_kind": "organization", "recipient_id": c.office,
            "channel": "phone", "direction": "out", "result": "waiting", "contacted_at": "2026-12-22T09:20"},
            inquiry=inquiry, actor=c.actor)
    threads = dict(c.db.execute("SELECT inquiry_module,thread_id FROM contact_logs WHERE inquiry_id=?", (ident,)))
    pharmacy_thread, nursing_thread = threads["pharmacy"], threads["nursing"]
    assert pharmacy_thread != nursing_thread

    listing = c.read()
    assert listing["state"] == "ok"
    items = {row["thread_id"]: row for row in listing["items"]}
    assert items[pharmacy_thread]["subject"] == "合成薬A"
    assert items[nursing_thread]["subject"] == "合成の看護対象"
    detail = c.read(thread=nursing_thread, after=nursing_contact["contact_id"])
    assert detail["inquiry"]["kind"] == "instruction"
    assert detail["inquiry"]["content"] == "合成の看護照会"

    state["fail"] = True
    failed = c.read()
    found = {row["thread_id"] for row in failed["items"]}
    assert failed["state"] == "partial" and pharmacy_thread in found and nursing_thread not in found


REPLY = {"result": "replied", "answer_kind": "direct", "memo": "発送したと回答"}
CALLBACK = {"result": "callback", "answer_kind": "none", "due_date": "2026-12-22", "due_time": "14:00"}


def _counts(db):
    return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                 for table in ("contact_logs", "contact_topic_links", "write_requests", "audit_events"))


def test_partial_call_replay_and_one_reversal_keep_other_threads(calls):
    c = calls
    first = c.start()
    sent = c.inquiry()
    third = c.start()
    body = c.call(REPLY, dict(CALLBACK, next_staff_id=c.actor))
    initial = _counts(c.db)
    saved = c.write("contact.topics", allowed={11}, **body)
    one, two = saved["items"]
    assert saved["group_id"] == one["contact_id"] and one["thread_id"] == first["thread_id"]
    assert not one["due_date"] and one["next_staff_id"] is None
    assert two["next_staff_id"] == c.actor and two["due_time"] == "14:00"
    assert _counts(c.db) == tuple(n + delta for n, delta in zip(initial, (2, 2, 1, 2)))
    assert c.write("contact.topics", allowed={11}, **body) == saved
    with pytest.raises(ValueError, match="project_not_allowed"):
        c.write("contact.topics", allowed=set(), **body)
    with pytest.raises(ValueError, match="^actor_required$"):
        c.write("contact.topics", allowed={11}, session=dict(c.session, staff_id=999), **body)
    with pytest.raises(ValueError, match="invalid_fields"):
        c.write("contact.topics", allowed={11}, **dict(body, topics=body["topics"][:1]))
    assert _counts(c.db) == tuple(n + delta for n, delta in zip(initial, (2, 2, 1, 2)))
    assert [r["contact_id"] for r in homecare_contacts.open_followups(c.db, kit.REGISTRY)["items"]] == [
        two["contact_id"], third["contact_id"]]
    assert not c.db.execute("SELECT 1 FROM contact_log_visits").fetchone()
    assert tuple(c.db.execute("SELECT status,version,answered_at FROM pharmacy_inquiries").fetchone()) == ("sent", 2, None)
    c.write("contact.reverse", id=one["contact_id"], reason="誤記")
    assert c.write("contact.topics", allowed={11}, **body) == saved
    assert {r["after"] for r in c.read()["items"]} == {first["contact_id"], two["contact_id"], third["contact_id"]}
    c.write("pharmacy/inquiry.answer", id=sent["inquiry_id"], expected_version=2, answered_at="2026-12-20T09:45",
            answer="合成の正式回答", answer_source="合成医")
    assert {r["after"] for r in c.read()["items"]} == {first["contact_id"], third["contact_id"]}


def test_clinical_answer_does_not_repeat_a_direct_phone_reply_or_settle_hearsay(calls):
    c = calls
    sent = c.inquiry()
    c.start()
    c.start()
    body = c.call(REPLY, {"result": "waiting", "answer_kind": "hearsay", "memo": "家族の話"},
                  {"result": "waiting", "answer_kind": "partial", "memo": "一部のみ"})
    c.write("contact.topics", **body)
    before = _counts(c.db)
    c.write("pharmacy/inquiry.answer", id=sent["inquiry_id"], expected_version=2, answered_at="2026-12-20T09:45",
            answer="合成の正式回答", answer_source="合成医")
    assert _counts(c.db)[0] == before[0] and len(c.read()["items"]) == 2


def test_failed_second_insert_stale_tail_and_recipient_change_leave_no_partial_call(calls):
    c = calls
    c.start()
    tail = c.start()
    body = c.call(REPLY, CALLBACK)
    before = _counts(c.db)
    for bad in ({"thread_id": body["topics"][0]["thread_id"]}, {"next_staff_id": 999}, {"source_stamp": "other"},
                {"answer_kind": "direct"}, {"decision": "confirmed"}, {"visit_id": 99}):
        with pytest.raises(ValueError):
            c.write("contact.topics", **dict(body, topics=[body["topics"][0], dict(body["topics"][1], **bad)]))
        assert _counts(c.db) == before
    c.db.execute("CREATE TEMP TRIGGER second_fails BEFORE INSERT ON contact_topic_links WHEN NEW.group_id<>NEW.contact_id "
                 "BEGIN SELECT RAISE(ABORT,'synthetic_failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic_failure"):
        c.write("contact.topics", **body)
    c.db.execute("DROP TRIGGER second_fails")
    assert _counts(c.db) == before
    with transaction(c.db):
        homecare_organizations.update_contact_tx(c.db, c.office, {"phone": "004"}, expected_version=1, actor=c.actor)
    with pytest.raises(Conflict):
        c.write("contact.topics", **body)
    fresh = c.call(REPLY, CALLBACK)
    newer = c.write("contact.record", patient=c.patient, after=tail["contact_id"],
                    values={"channel": "phone", "direction": "in", "recipient_kind": "organization",
                            "recipient_id": c.office, "result": "replied", "contacted_at": "2026-12-20T09:25"})
    for _ in range(2):
        before = _counts(c.db)
        with pytest.raises(Conflict):
            c.write("contact.topics", **fresh)
        assert _counts(c.db) == before
        if len(c.read()["items"]) == 1:
            c.write("contact.reverse", id=newer["contact_id"], reason="合成の取消し")


def test_call_needs_dated_key_and_expired_receipt_does_not_reopen(calls, monkeypatch):
    c = calls
    c.start()
    body = c.call(REPLY)
    with pytest.raises(ValueError, match="invalid_fields"):
        c.write("contact.topics", **{k: v for k, v in body.items() if k != "request_key"})
    c.write("contact.topics", **body)
    tomorrow = time.time() + homecare_write_requests.RETENTION_S + 1
    assert homecare_write_requests.prune(c.db, now=tomorrow) == 1
    monkeypatch.setattr(homecare_write_requests.time, "time", lambda: tomorrow)
    with pytest.raises(ValueError, match="invalid_fields"):
        c.write("contact.topics", **body)
    assert _counts(c.db)[:3] == (2, 1, 0)


def test_only_current_direct_phone_response_can_satisfy_a_matching_handover(calls):
    c = calls
    visit = homecare_visits.create(c.db, kit.REGISTRY, {"patient_id": c.patient, "staff_id": c.actor,
        "kind": "pharmacy.home_visit", "visit_date": "2026-12-19", "start_time": "10:00", "status": "done"}, actor=c.actor)
    for i in range(3):
        homecare_carryovers.add(c.db, visit["visit_id"], {"body": "合成の確認" + str(i)}, actor=c.actor)
        c.start()
    body = c.call(REPLY, {"result": "waiting", "answer_kind": "hearsay", "memo": "伝聞"}, CALLBACK)
    ids = []
    for entry, carry in zip(body["topics"], c.read()["carryovers"]):
        ids.append(carry["carryover_id"])
        entry.update(carryover_id=carry["carryover_id"], source_version=carry["source_version"])
    saved = c.write("contact.topics", **body)
    answers = homecare_contact_topics.carryover_answers(c.db, c.patient, ids)
    assert [answers[key]["confirmed"] for key in ids] == [True, False, False]
    assert not homecare_contact_topics.carryover_answers(c.db, c.other, ids)
    c.write("contact.reverse", id=saved["items"][0]["contact_id"], reason="合成の取消し")
    current = homecare_contact_topics.carryover_answers(c.db, c.patient, ids)
    assert not current[ids[0]]["valid"] and not current[ids[0]]["memo"] and current[ids[1]]["valid"]
    assert not c.db.execute("SELECT 1 FROM visit_carryover_marks").fetchone()


def test_topic_batch_cannot_include_a_visit_appointment(calls):
    c = calls
    c.start()
    c.start()
    planned = homecare_visits.create(c.db, kit.REGISTRY, {
        "patient_id": c.patient, "staff_id": c.actor, "kind": "pharmacy.home_visit",
        "visit_date": "2026-12-28", "start_time": "10:00"}, actor=c.actor)
    c.write("visit-contact.record", visit=planned["visit_id"], expected_version=planned["version"], values={
        "recipient_kind": "organization", "recipient_id": c.office, "channel": "phone", "direction": "out",
        "result": "callback", "decision": "", "contacted_at": "2026-12-20T09:01"})
    assert len(c.read()["items"]) == 2
    hidden = c.db.execute("SELECT contact_id FROM contact_log_visits").fetchone()[0]
    body = c.call(REPLY, CALLBACK)
    body["topics"][1].update(thread_id=hidden, after=hidden)
    before = _counts(c.db)
    with pytest.raises(Conflict):
        c.write("contact.topics", **body)
    assert _counts(c.db) == before
    assert homecare_visits.visit(c.db, planned["visit_id"])["version"] == planned["version"]


def test_same_reception_number_does_not_follow_a_patient_to_a_new_facility(calls):
    import homecare_facilities as homes

    c = calls

    def enroll(name, started):
        home = homes.create_facility(c.db, {"name": name}, actor=c.actor)["facility_id"]
        desk = homes.create_contact(c.db, {"facility_id": home, "role": "受付", "phone": "003"},
                                    actor=c.actor)["contact_id"]
        stay = homes.start_residency(c.db, {"patient_id": c.patient, "facility_id": home, "started_on": started},
                                     actor=c.actor)
        return desk, stay

    previous, stay = enroll("合成の前の施設", "2026-12-01")
    c.start(recipient_kind="facility", recipient=previous)
    before = c.read(recipient_kind="facility", recipient_id=previous)
    assert len(before["items"]) == 1
    homes.end_residency(c.db, stay["residency_id"], "2026-12-21", expected_version=1, actor=c.actor)
    current, _ = enroll("合成の次の施設", "2026-12-22")
    with pytest.raises(Conflict):
        c.read(recipient_kind="facility", recipient_id=previous)
    assert not c.read(recipient_kind="facility", recipient_id=current)["items"]


def test_read_rechecks_staff_at_the_time_of_the_recipient_change(calls):
    c = calls
    c.start()
    assert c.read(actor=str(c.actor))["items"]
    with pytest.raises(ValueError, match="actor_required"):
        c.read(actor=999)
    c.db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (c.actor,))
    c.db.commit()
    with pytest.raises(ValueError, match="actor_required"):
        c.read()


def test_signed_in_role_required_for_rows_evidence_and_replay(calls):
    import homecare_api

    c = calls
    start = c.start()
    body = c.call(CALLBACK)
    result = c.write("contact.topics", **body)
    assert result == c.write("contact.topics", **body)
    params = dict(patient=c.patient, recipient_kind="organization", recipient_id=c.office)
    detail = dict(thread=start["thread_id"], after=result["items"][0]["contact_id"])

    def read(context, **fields):
        return homecare_api.read(c.db, "contact-topics", params | fields, allowed={11}, registry=kit.REGISTRY,
                                 actor_context=context)

    for context in (None, {}, dict(c.session, auth_method="network")):
        for extra in ({}, {"actor": c.actor}, detail):
            with pytest.raises(ValueError, match="actor_required"):
                read(context, **extra)
    clerk = kit.staff(c.db, c.actor)["staff_id"]
    assert read(dict(c.session, staff_id=clerk), **detail)["contact"]["thread_id"] == start["thread_id"]
    c.db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (c.actor,))
    c.db.commit()
    before = _counts(c.db)
    with pytest.raises(ValueError, match="not_qualified"):
        read(c.session, **detail)
    with pytest.raises(ValueError, match="not_qualified"):
        c.write("contact.topics", **body)
    assert _counts(c.db) == before


def test_notice_window_does_not_resolve_the_underlying_call(calls, monkeypatch):
    from datetime import timedelta
    import homecare_notices
    import pharmacy_notices

    c = calls
    today = datetime.now(homecare_visits.SITE_TIME)
    key = f"pharmacy:pharmacy.rx_overdue:patient:{c.patient}/prescription:1"
    state = {"available": True, "open": True}

    def compute(db, registry, day, *, unavailable=None):
        if not state["available"]:
            if unavailable is not None:
                unavailable.append({"module": "pharmacy"})
            return []
        if state["open"] and day <= today.date().isoformat():
            return [{"patient_id": c.patient, "notice_id": key, "label": "合成の通知"}]
        return []

    monkeypatch.setattr(homecare_notices, "compute", compute)
    c.db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                 "VALUES(?,'pharmacy','true',NULL,1,1)", (pharmacy_notices.SWITCHES[pharmacy_notices.OVERDUE],))
    c.db.commit()
    monkeypatch.setattr(homecare_visits, "site_now", lambda: today)
    original = c.start(notice_key=key)
    monkeypatch.setattr(homecare_visits, "site_now", lambda: today + timedelta(days=30))
    before = _counts(c.db)
    row, = c.read()["items"]
    assert row["thread_id"] == original["thread_id"] and row["notice_unlisted"]
    assert c.read(thread=row["thread_id"], after=row["after"])["notice"] is None
    body = c.call(CALLBACK)
    state["available"] = False
    assert c.read()["state"] == "partial" and not c.read()["items"]
    state.update(available=True, open=False)
    assert not c.read()["items"] and c.read()["state"] == "ok"
    with pytest.raises(Conflict):
        c.write("contact.topics", **body)
    assert _counts(c.db) == before


def test_separate_topics_isolates_family_previsit_and_other_recipients_from_call_candidates(calls):
    c = calls
    with transaction(c.db):
        visit = homecare_visits.create_tx(c.db, kit.REGISTRY, {
            "patient_id": c.patient, "staff_id": c.actor, "visit_date": "2026-12-23",
            "kind": "pharmacy.home_visit", "start_time": "10:00", "status": "planned",
        }, actor=c.actor)
        target = c.start(memo="選択した相手への用件")
        family = c.start(recipient=c.family, recipient_kind="keyperson", memo="家族向けの確認")
        other_org = c.start(recipient=c.another, memo="別機関向けの確認")
        c.start(patient=c.other, memo="別患者の用件")
        call_id, _ = homecare_contacts.record_visits_tx(
            c.db, kit.REGISTRY, {"visit": visit["visit_id"], "expected_version": visit["version"]}, {
                "recipient_kind": "organization", "recipient_id": c.office,
                "direction": "out", "channel": "phone", "result": "callback",
                "contacted_at": "2026-12-21T10:00", "next_staff_id": c.actor,
                "due_date": "2026-12-22", "due_time": "13:00", "memo": "訪問日時の確認",
            }, actor=c.actor)
        previsit = dict(c.db.execute("SELECT * FROM contact_logs WHERE contact_id=?", (call_id,)).fetchone())
    page = c.read(allowed={11})
    assert [row["thread_id"] for row in page["items"]] == [target["thread_id"]]
    sep = {row["thread_id"]: row for row in page["separate_topics"]}
    assert set(sep) == {family["thread_id"], other_org["thread_id"], previsit["thread_id"]}
    assert sep[family["thread_id"]]["category"] == "family"
    assert sep[other_org["thread_id"]]["category"] == "other_recipient"
    assert sep[previsit["thread_id"]]["category"] == "previsit"
    assert sep[previsit["thread_id"]]["visit_id"] == visit["visit_id"]
    assert "別患者の用件" not in json.dumps(page, ensure_ascii=False)
    # 別枠の用件を通話一括保存へ混ぜようとしても拒否される
    for bad in (family, other_org, previsit):
        with pytest.raises(Conflict):
            c.write("contact.topics", allowed={11}, patient=c.patient,
                    request_key=f"{int(time.time() * 1000)}-separate-topic-{bad['thread_id']:04d}",
                    common={"recipient_kind": "organization", "recipient_id": c.office,
                            "recipient_version": page["recipient_version"],
                            "contacted_at": "2026-12-22T09:00", "direction": "out", "channel": "phone"},
                    topics=[{"thread_id": bad["thread_id"], "after": bad["contact_id"],
                             "source_stamp": "x", "result": "replied", "answer_kind": "direct", "memo": "不可"}])
