"""伝達と確認の記録（#1185）: 版の比べ方・打ち消し・操作者・患者の範囲・予定表と文書への確認 — 完全合成。"""
import dataclasses
import json
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_communications as communications
import homecare_document_delivery as delivery
import homecare_document_lifecycle as lifecycle
import homecare_documents as documents
import homecare_facilities as facilities
import homecare_handovers as handovers
import homecare_history
import homecare_links as links
import homecare_organizations as organizations
import homecare_testkit as kit
import homecare_visits as visits
from homecare_document_context import ContextRequest, Recipient
from homecare_document_contract import Field, Schema
from homecare_modules import Module, Registry
from homecare_records import InvalidFields
from homecare_store import Conflict, transaction

LETTER = Schema("nursing.letter", 1, "manual", (Field("memo", "multiline"),), audiences={"physician": ("memo",)})
KIND = "nursing.plan"
NONE, CURRENT, PREVIOUS, UNKNOWN = ("none", "current", "previous", "unknown")


class Plans:
    """The synthetic module's subjects: one plan per patient, whose version the tests raise."""

    def __init__(self):
        self.rows, self.broken, self.asked = {}, False, []

    def communication_subjects(self, db, kind, patient_ids):
        self.asked.append((kind, patient_ids))
        if self.broken:
            raise RuntimeError("合成の失敗")
        return {ident: dict(row) for ident, row in self.rows.items() if row["patient_id"] in patient_ids}

    def add(self, ident, patient_id):
        self.rows[ident] = {"patient_id": patient_id, "label": f"合成の計画{ident}", "version": 1, "digest": "a" * 64}

    def revise(self, ident):
        self.rows[ident].update(version=self.rows[ident]["version"] + 1, digest="b" * 64)


def _registry(plans, *, enabled=True):
    api = SimpleNamespace(WRITES={}, communication_subjects=plans.communication_subjects)
    nursing = Module("nursing", "合成職種", documents=(LETTER,), communication_subjects={KIND: "合成の計画"}, api=api)
    pharmacy = kit.REGISTRY.modules[1:]
    return Registry([*pharmacy, nursing]) if enabled else Registry(list(pharmacy), bundled=(nursing,))


@pytest.fixture
def world(db):
    actor = kit.first_staff(db)["staff_id"]
    inside, outside = (kit.patient(db, actor, name=name)["patient_id"] for name in ("合成 中", "合成 外"))
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
    for patient in (inside, outside):
        facilities.start_residency(db, {"patient_id": patient, "facility_id": facility, "started_on": "2026-01-01"},
                                   actor=actor)
    plans = Plans()
    plans.add(7, inside)
    plans.add(8, outside)
    return SimpleNamespace(db=db, actor=actor, inside=inside, outside=outside, facility=facility, plans=plans,
                           registry=_registry(plans), today=visits.site_today())


def _write(w, op, body, *, allowed=None, registry=None):
    return homecare_api.write(w.db, op, {"actor": w.actor, **body}, registry=registry or w.registry, allowed=allowed)["record"]


def _shown(w, *, patient=None, allowed=None, registry=None):
    return homecare_api.read(w.db, "communications", {"patient": str(patient or w.inside)},
                             registry=registry or w.registry, allowed=allowed)


def _at_facility(w, *, allowed=None, **params):
    return homecare_api.read(w.db, "recipient-communications", {
        "recipient_type": "facility", "recipient_id": str(w.facility), **params}, registry=w.registry, allowed=allowed)


def _now(w, ident=7):
    return {key: w.plans.rows[ident][key] for key in ("version", "digest")}


def _tell(w, *, patient=None, ident=7, expected=None, allowed=None, **changed):
    return _write(w, "communication.record", {"expected": expected or _now(w, ident), "values": {
        "patient_id": patient or w.inside, "recipient_type": "facility", "recipient_id": w.facility, "subject_kind": KIND,
        "subject_id": ident, "method": "phone", "told_on": w.today, "summary": "合成の変更", **changed}}, allowed=allowed)


def _confirm(w, target, ident, expected, *, allowed=None, **changed):
    return _write(w, "communication.confirm", {"target": target, "id": ident, "expected": expected, "values": {
        "confirmed_by": "合成 看護", "confirmed_role": "看護師", "confirmed_on": w.today, **changed}}, allowed=allowed)


def test_a_new_version_turns_the_confirmation_into_one_of_the_previous_version(world):
    w = world
    told = _tell(w)
    (item,) = _shown(w)["items"]
    assert (item["state"], item["state_label"]) == (NONE, "確認の記録が見つかりません")
    assert item["changed"] is False and item["recipient"] == "合成ホーム" and item["label"] == "合成の計画"
    _confirm(w, "communication", told["communication_id"], item["current"])
    assert [row["state"] for row in _shown(w)["items"]] == [CURRENT]

    w.plans.revise(7)
    (item,) = _shown(w)["items"]
    assert (item["state"], item["state_label"], item["changed"]) == (PREVIOUS, "前の版への確認", True)
    assert [row["confirmed_version"] for row in item["confirmations"]] == [1], "確認の行は残る"
    # 新しい版を伝えた記録は、その記録への確認があるまで確認なしのまま
    _tell(w)
    assert sorted(row["state"] for row in _shown(w)["items"]) == [NONE, PREVIOUS]


def test_the_version_on_screen_is_checked_before_writing(world):
    w = world
    old = _now(w)
    told = _tell(w)
    w.plans.revise(7)
    with pytest.raises(Conflict, match="version_conflict"):
        _tell(w, expected=old)
    with pytest.raises(Conflict, match="version_conflict"):
        _confirm(w, "communication", told["communication_id"], old)
    # 変わったことを見たうえでなら、前に伝えた版への確認として残せる
    saved = _confirm(w, "communication", told["communication_id"], _now(w))
    assert (saved["confirmed_version"], saved["confirmed_digest"]) == (1, "a" * 64)
    assert w.db.execute("SELECT count(*) FROM communications").fetchone()[0] == 1


def test_a_version_that_cannot_be_read_is_not_called_current_or_missing(world):
    w = world
    told = _tell(w)
    _confirm(w, "communication", told["communication_id"], _now(w))
    w.plans.broken = True
    page = _shown(w)
    assert (page["items"][0]["state"], page["items"][0]["changed"]) == (UNKNOWN, None)
    assert page["choices"]["unavailable"] == ["合成の計画"] and page["choices"]["subjects"] == []
    with pytest.raises(Conflict, match="version_conflict"):
        _tell(w)
    # 形の違う行や、尋ねていない患者の行が1つでもあれば、その種類の答えをすべて使わない
    w.plans.broken = False
    w.plans.communication_subjects = lambda db, kind, ids: {7: {"patient_id": w.outside, "label": "x", "version": 1, "digest": "a"}}
    w.registry = _registry(w.plans)
    assert _shown(w)["items"][0]["state"] == UNKNOWN


def test_reversals_keep_the_rows_and_are_made_once(world):
    w = world
    told = _tell(w)
    first = _confirm(w, "communication", told["communication_id"], _now(w))
    undone = _write(w, "communication.confirm-reverse", {"id": first["confirmation_id"]})
    assert undone["reverses"] == first["confirmation_id"]
    (item,) = _shown(w)["items"]
    assert item["state"] == NONE and [row["reversed"] for row in item["confirmations"]] == [True]
    for ident, code in ((first["confirmation_id"], "already_reversed"), (undone["confirmation_id"], "not_reversible")):
        with pytest.raises(Conflict, match=code):
            _write(w, "communication.confirm-reverse", {"id": ident})

    back = _write(w, "communication.reverse", {"id": told["communication_id"]})
    for ident, code in ((told["communication_id"], "already_reversed"), (back["communication_id"], "not_reversible")):
        with pytest.raises(Conflict, match=code):
            _write(w, "communication.reverse", {"id": ident})
        with pytest.raises(Conflict, match="already_reversed"):
            _confirm(w, "communication", ident, _now(w))
    (item,) = _shown(w)["items"]
    assert item["reversed"] and not item["writable"]
    for table in ("communications", "communication_confirmations"):
        for statement in (f"UPDATE {table} SET actor=1", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.IntegrityError, match="append_only"):
                w.db.execute(statement)


def test_only_active_staff_record_and_the_browser_cannot_name_a_source(world):
    w = world
    told = _tell(w)
    for actor in (None, 0, 999, "nursing.job"):
        with pytest.raises(ValueError, match="actor_required"):
            homecare_api.write(w.db, "communication.confirm", {
                "actor": actor, "target": "communication", "id": told["communication_id"], "expected": _now(w),
                "values": {"confirmed_by": "合成 看護", "confirmed_on": w.today}}, registry=w.registry, allowed=None)
    for extra in ({"source": "suggestion"}, {"suggestion_id": 1}, {"confirmed_version": 9}):
        with pytest.raises(InvalidFields) as refused:
            _confirm(w, "communication", told["communication_id"], _now(w), **extra)
        assert refused.value.fields == ["values"]
    with pytest.raises(ValueError, match="bad_request"):
        _confirm(w, "patients", 1, None)
    assert w.db.execute("SELECT count(*) FROM communication_confirmations").fetchone()[0] == 0


@pytest.mark.parametrize("changed, field", [
    ({"recipient_type": "patient"}, "recipient_type"), ({"recipient_id": 999}, "recipient_id"),
    ({"subject_kind": "nursing.other"}, "subject_kind"), ({"subject_id": 8}, "subject_id"), ({"method": "board"}, "method"),
    ({"told_on": "2999-01-01"}, "told_on"), ({"summary": " "}, "summary"), ({"summary": "あ" * 201}, "summary"),
    ({"recipient_contact_id": 999}, "recipient_contact_id")])
def test_a_communication_names_the_patients_own_place_and_subject(world, changed, field):
    with pytest.raises(InvalidFields) as refused:
        _tell(world, **changed)
    assert refused.value.fields == [field]


def test_a_confirmation_names_someone_and_a_day_after_the_record(world):
    w = world
    told = _tell(w)["communication_id"]
    other = facilities.create_facility(w.db, {"name": "別の合成ホーム"}, actor=w.actor)["facility_id"]
    here, there = (facilities.create_contact(w.db, {"facility_id": place, "role": "看護", "phone": "001"},
                                          actor=w.actor)["contact_id"] for place in (w.facility, other))
    for changed, field in (({"confirmed_by": "", "confirmed_role": ""}, "confirmed_by"),
                           ({"confirmed_on": "2026-01-01"}, "confirmed_on"), ({"confirmed_on": "2999-01-01"}, "confirmed_on"),
                           ({"recipient_contact_id": there}, "recipient_contact_id")):
        with pytest.raises(InvalidFields) as refused:
            _confirm(w, "communication", told, _now(w), **changed)
        assert refused.value.fields == [field]
    # 氏名が分からないときは役職だけで残せる
    saved = _confirm(w, "communication", told, _now(w), confirmed_by="", recipient_contact_id=here)
    assert saved["confirmed_role"] == "看護師" and saved["recipient_contact_id"] == here
    assert _shown(w)["contacts"] == {f"facility/{w.facility}": [{"id": here, "name": "", "role": "看護"}]}


def test_names_and_summaries_stay_out_of_the_audit_log(world):
    w = world
    told = _tell(w, summary="合成の要約目印")
    saved = _confirm(w, "communication", told["communication_id"], _now(w), confirmed_by="合成 確認者目印")
    _write(w, "communication.confirm-reverse", {"id": saved["confirmation_id"]})
    _write(w, "communication.reverse", {"id": told["communication_id"]})
    logged = [dict(row) for row in w.db.execute("SELECT * FROM audit_events WHERE kind LIKE 'communication.%'")]
    assert len(logged) == 4 and "目印" not in json.dumps(logged, ensure_ascii=False)
    assert homecare_history.kind_label("communication.confirm") == "相手の確認の記録"


def test_a_restricted_launch_neither_reads_nor_writes_the_outside_patient(world):
    w = world
    mine, theirs = _tell(w), _tell(w, patient=w.outside, ident=8, summary="範囲外目印")
    held = _confirm(w, "communication", theirs["communication_id"], _now(w, 8))
    with pytest.raises(ValueError, match="project_not_allowed"):
        _shown(w, patient=w.outside, allowed={11})
    page = _at_facility(w, allowed={11})
    assert [row["id"] for row in page["items"]] == [mine["communication_id"]]
    assert {row["patient_id"] for row in page["choices"]["subjects"]} == {w.inside}
    assert len(_at_facility(w)["items"]) == 2
    with pytest.raises(ValueError, match="project_not_allowed"):
        _tell(w, patient=w.outside, ident=8, allowed={11})
    for ident in (theirs["communication_id"], 999):  # 範囲外の行と無い行を同じ答えで拒む
        with pytest.raises(ValueError, match="project_not_allowed"):
            _confirm(w, "communication", ident, _now(w, 8), allowed={11})
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(w, "communication.reverse", {"id": ident}, allowed={11})
    for ident in (held["confirmation_id"], 999):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(w, "communication.confirm-reverse", {"id": ident}, allowed={11})
    _confirm(w, "communication", mine["communication_id"], _now(w), allowed={11})


def _visit(w, patient, time="10:00"):
    return visits.create(w.db, w.registry, {"patient_id": patient, "staff_id": w.actor, "kind": "pharmacy.home_visit",
                                            "visit_date": w.today, "start_time": time, "status": "planned"}, actor=w.actor)


def test_a_schedule_already_handed_over_can_be_confirmed_in_full_only(world):
    w = world
    month = w.today[:7]
    visit = _visit(w, w.inside)
    _visit(w, w.outside)
    values = {"recipient_type": "facility", "recipient_id": w.facility, "month": month, "method": "fax",
              "handed_on": w.today, "note": "範囲外目印"}
    handed = handovers.record(w.db, w.registry, values, actor=w.actor)["handover_id"]
    (item,) = _at_facility(w, month=month)["items"]
    assert (item["target"], item["state"], item["writable"]) == ("handover", NONE, True)
    # 複数の患者にまたがる予定表は、範囲を限った起動では確認できず、渡した日と確認の状態だけが返る
    outline = {"target": "handover", "id": handed, "done_on": w.today, "reversed": False, "partial": True, "writable": False,
               "label": f"{int(month[:4])}年{int(month[5:])}月の予定表", "state": NONE, "state_label": communications.STATES[NONE]}
    assert _at_facility(w, month=month, allowed={11})["items"] == [outline]
    with pytest.raises(ValueError, match="project_not_allowed"):
        _confirm(w, "handover", handed, item["current"], allowed={11})
    before = [tuple(row) for row in w.db.execute("SELECT * FROM schedule_handovers")]
    facilities.create_contact(w.db, {"facility_id": w.facility, "name": "合成 窓口目印", "role": "看護", "phone": "001"}, actor=w.actor)
    saved = _confirm(w, "handover", handed, item["current"], confirmed_by="確認者目印", confirmed_role="役職目印")
    assert saved["confirmed_version"] is None and saved["communication_id"] is None
    assert [tuple(row) for row in w.db.execute("SELECT * FROM schedule_handovers")] == before, "渡した記録は写さず変えない"
    # 確かめた人・方法・記録した職員・確認日は、月を指定しても施設ごとに読んでも、範囲を限った起動には返さない
    for params in ({"month": month}, {}):
        limited = _at_facility(w, allowed={11}, **params)
        assert limited["items"] == [{**outline, "state": CURRENT, "state_label": communications.STATES[CURRENT]}]
        assert limited["contacts"] == {} and "目印" not in json.dumps(limited, ensure_ascii=False)
        (full,) = _at_facility(w, **params)["items"]
        assert [row["confirmed_by"] for row in full["confirmations"]] == ["確認者目印"]
        assert (full["method_label"], full["note"], full["note_withheld"]) == ("FAX", "範囲外目印", False)
    assert _at_facility(w)["items"][0]["state"] == CURRENT
    visits.update(w.db, w.registry, visit["visit_id"], {"start_time": "15:00"}, expected_version=visit["version"],
                  actor=w.actor)
    assert _at_facility(w)["items"][0]["state"] == PREVIOUS
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(w, "communication.confirm-reverse", {"id": saved["confirmation_id"]}, allowed={11})


@pytest.mark.parametrize("visited", [True, False], ids=["only-the-inside-patient", "no-visit-at-all"])
def test_a_restricted_launch_never_reads_the_note_of_a_place(world, visited):
    """範囲外の患者にその月の訪問が無くても、施設・関係機関の予定表のメモには、その人のことが書かれうる。"""
    w = world
    if visited:
        _visit(w, w.inside)
    office = organizations.create(w.db, {"name": "合成医院", "kind": "medical", "phone": "002"}, actor=w.actor)["organization_id"]
    month = w.today[:7]
    for kind, ident, seen in (("facility", w.facility, ""), ("organization", office, ""), ("patient", w.inside, "範囲外目印")):
        handovers.record(w.db, w.registry, {"recipient_type": kind, "recipient_id": ident, "month": month, "method": "fax",
                                            "handed_on": w.today, "note": "範囲外目印"}, actor=w.actor)
        params = {"recipient_type": kind, "recipient_id": str(ident), "month": month}
        (full,) = _at_facility(w, **params)["items"]
        (limited,) = _at_facility(w, allowed={11}, **params)["items"]
        assert (full["note"], limited["note"]) == ("範囲外目印", seen), kind
        assert (full["note_withheld"], limited["note_withheld"]) == (False, kind != "patient")
        assert limited["writable"] is True, "メモを伏せても、確認を書ける条件は変えない"
    # 伏せた印は、メモの無い記録でも同じにする（メモがあることを伝えない）
    handovers.record(w.db, w.registry, {"recipient_type": "organization", "recipient_id": office, "month": month,
                                        "method": "fax", "handed_on": w.today, "note": ""}, actor=w.actor)
    pair = _at_facility(w, allowed={11}, recipient_type="organization", recipient_id=str(office), month=month)["items"]
    assert [row["note_withheld"] for row in pair] == [True, True]
    assert "範囲外目印" not in json.dumps(_at_facility(w, allowed={11}), ensure_ascii=False)


def test_a_provided_document_can_be_confirmed_and_a_correction_makes_it_the_previous_version(world):
    w = world
    office = organizations.create(w.db, {"name": "合成医院", "kind": "medical", "phone": "002"}, actor=w.actor)["organization_id"]
    with transaction(w.db):
        organizations.link_tx(w.db, {"patient_id": w.inside, "organization_id": office, "relation": "physician",
                                     "started_on": "2026-01-01"}, actor=w.actor)
        letter = documents.open_draft_tx(w.db, w.registry, ContextRequest(
            w.inside, "nursing.letter", 1, recipient=Recipient(office, relation="physician")), actor=w.actor)
        key = letter["document_id"]

        def confirmed(letter, memo):
            letter = documents.save_draft_tx(w.db, w.registry, key, {"memo": memo}, expected_version=letter["version"],
                                             actor=w.actor)
            return lifecycle.confirm_tx(w.db, w.registry, key, expected_version=letter["version"],
                                        expected_digest=letter["digest"], actor=w.actor)

        letter = confirmed(letter, "合成の本文")
        provided = delivery.provide_tx(w.db, w.registry, key, 1, {"method": "fax", "provided_on": w.today, "note": ""},
                                       expected_version=letter["version"], actor=w.actor)["provision_id"]
    (item,) = _shown(w)["items"]
    assert (item["target"], item["state"], item["recipient"], item["current"]["version"]) == ("provision", NONE, "合成医院", 1)
    _confirm(w, "provision", provided, item["current"])
    assert _shown(w)["items"][0]["state"] == CURRENT
    with transaction(w.db):
        letter = lifecycle.start_correction_tx(w.db, w.registry, key, "合成の訂正", expected_version=letter["version"],
                                               actor=w.actor)
        confirmed(letter, "直した合成の本文")
    assert _shown(w)["items"][0]["state"] == PREVIOUS


def test_the_answers_never_claim_that_nobody_confirmed(world):
    assert set(communications.STATES) == {NONE, CURRENT, PREVIOUS, UNKNOWN}
    _tell(world)
    text = json.dumps(_shown(world), ensure_ascii=False)
    for phrase in ("届いた", "読んだ", "確認されなかった", "未確認"):
        assert phrase not in text


def test_a_disabled_module_keeps_its_records_readable_and_refuses_new_ones(world):
    w = world
    told = _tell(w)
    off = _registry(w.plans, enabled=False)
    page = _shown(w, registry=off)
    assert page["items"][0]["label"] == "合成の計画" and page["items"][0]["writable"] is False
    assert page["choices"]["offered"] is False
    w.registry = off
    with pytest.raises(ValueError, match="module_disabled"):
        _tell(w)
    with pytest.raises(ValueError, match="module_disabled"):
        _confirm(w, "communication", told["communication_id"], None)


def test_the_pharmacy_alone_declares_no_subject_and_a_declaration_needs_its_reader(world):
    page = _shown(world, registry=kit.REGISTRY)
    assert page["choices"]["offered"] is False and page["items"] == []
    module = Module("nursing", "合成職種", communication_subjects={KIND: "合成の計画"}, api=SimpleNamespace(WRITES={}))
    with pytest.raises(ValueError, match="without api.communication_subjects"):
        Registry([module])
    for declared in ({"other.plan": "合成"}, {KIND: ""}, {"nursing." + "a" * 60: "合成"}):
        with pytest.raises(ValueError):
            dataclasses.replace(module, communication_subjects=declared)


def test_a_resent_request_is_recorded_once_and_subjects_are_read_together(world):
    w = world
    body = {"request_key": "synthetic-request-0001", "expected": _now(w), "values": {
        "patient_id": w.inside, "recipient_type": "facility", "recipient_id": w.facility, "subject_kind": KIND,
        "subject_id": 7, "method": "phone", "told_on": w.today, "summary": "合成の変更"}}
    assert _write(w, "communication.record", body) == _write(w, "communication.record", body)
    _tell(w, patient=w.outside, ident=8)
    w.plans.asked.clear()
    assert len(_at_facility(w)["items"]) == 2
    # 一覧の版の比較と、伝える内容の選択肢で1回ずつ。行や患者の数では増えない
    assert w.plans.asked == [(KIND, tuple(sorted((w.inside, w.outside))))] * 2
