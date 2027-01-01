"""合成の看護モジュール1つで、職種モジュール契約の口を通して使う仕上げの確認（#1011） — 完全合成。

口ごとの細かい条件は、それぞれの試験が持つ。ここでは1つのモジュールがすべての口を同時に宣言し、設定から
バックアップまでを画面と同じ経路で一巡できることだけを確かめる。core のファイルには手を入れない。
"""
import hashlib
from contextlib import closing
from datetime import date, datetime
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import backup_evidence
import homecare_api
import homecare_backup_tables
import homecare_catalog
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_links
import homecare_notices
import homecare_outlook
import homecare_outputs
import homecare_post_imports
import homecare_received_documents as received
import homecare_registry
import homecare_schema_contract as contract
import homecare_search
import homecare_statistics
import homecare_store
import homecare_visits
import homecare_write_requests
import ledger as mcs_ledger
import local_backup
import office_report
import office_report_homecare
import run_derive
from homecare_contact_texts import ContactPurpose
from homecare_document_context import CORE_VISIT, ContextRequest, Recipient
from homecare_document_contract import Confirmation, Field, Schema
from homecare_modules import (CountRule, DueRule, MeetingField, MeetingForm, Module, ReceivedKind, RecordRetention, Role,
                              SystemActor, Workflow)
from homecare_report_contract import Report
from homecare_store import audit, in_values, transaction
from test_homecare_post_imports import SPEC, SQL as POSTS_SQL

NOW = datetime(2026, 6, 10, 9, 0, tzinfo=homecare_visits.SITE_TIME)  # 水曜日
TODAY, JUNE, ROOM = "2026-06-10", ("2026-06-01", "2026-06-30"), 22
SQL = """
CREATE TABLE nursing_visit_notes (
  note_id INTEGER PRIMARY KEY,
  visit_id INTEGER NOT NULL UNIQUE REFERENCES visits(visit_id),
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  note TEXT NOT NULL CHECK (length(note) <= 500),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE nursing_order_items (
  receipt_id INTEGER PRIMARY KEY REFERENCES received_orders(receipt_id),
  devices TEXT NOT NULL CHECK (length(devices) > 0)
);
CREATE TABLE nursing_meeting_replies (
  meeting_id INTEGER PRIMARY KEY REFERENCES patient_meetings(meeting_id),
  reply TEXT NOT NULL
);
"""
MONTHLY = Schema("nursing.monthly_report", 1, "manual",
                 (Field("visit_days", "lines", generation="rule"), Field("summary", "multiline")),
                 confirmation=Confirmation("core.nurse"), subjects=("patient", "period"),
                 audiences={"physician": ("visit_days", "summary")})


# ---- モジュールの中身: 自分の表だけを読み書きする ----

def _notes(db, patient_ids):
    """The module's records of these patients; nothing while its table is absent."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='nursing_visit_notes'").fetchone():
        return []
    marks, params = in_values(patient_ids)
    return db.execute("SELECT n.*,v.visit_date FROM nursing_visit_notes n JOIN visits v USING(visit_id) "
                      f"WHERE n.patient_id IN ({marks}) ORDER BY note_id", params).fetchall()


def _write(db, op, body, *, actor, registry, staff_id, allowed, care_events):
    def create_note(clean):
        with transaction(db):
            visit = homecare_visits.visit(db, clean["visit"])
            now = time.time()
            note_id = db.execute(
                "INSERT INTO nursing_visit_notes(visit_id,patient_id,note,created_at,updated_at) VALUES(?,?,?,?,?)",
                (visit["visit_id"], visit["patient_id"], clean["note"], now, now)).lastrowid
            audit(db, actor, "nursing.visit_note.create", note_id, None, {"visit_id": visit["visit_id"]})
        return {"record": {"note_id": note_id}}

    def correct_note(clean):
        with transaction(db):
            row = db.execute("SELECT * FROM nursing_visit_notes WHERE note_id=?", (clean["note_id"],)).fetchone()
            if row is None or row["version"] != clean["expected_version"]:
                raise ValueError("stale note")
            now = time.time()
            db.execute("UPDATE nursing_visit_notes SET note=?,version=version+1,updated_at=? WHERE note_id=?",
                       (clean["note"], now, clean["note_id"]))
            audit(db, actor, "nursing.visit_note.correct", clean["note_id"], None, {"reason": clean["reason"]})
        return {"record": {"note_id": clean["note_id"], "version": row["version"] + 1}}

    if op == "note.create":
        return homecare_write_requests.once(db, "nursing/" + op, body, create_note, staff_id=staff_id, allowed=allowed,
                                            registry=registry)
    if op == "note.correct":
        return homecare_write_requests.once(db, "nursing/" + op, body, correct_note, staff_id=staff_id, allowed=allowed,
                                            registry=registry)
    with transaction(db):
        if op == "order.record":  # 受領・指示した医師・職種の項目を1つの取引で書く
            row = received.record_tx(db, registry, body["values"], actor=actor)
            db.execute("INSERT INTO nursing_order_items VALUES(?,?)", (row["receipt_id"], body["devices"]))
            audit(db, actor, "nursing.order.sign", row["receipt_id"], None, {"receipt_id": row["receipt_id"]})
            return {"record": row}
        request = ContextRequest(body["patient"], MONTHLY.kind, 1, period=JUNE,
                                 recipient=Recipient(body["office"], relation="physician"))
        return {"record": documents.open_draft_tx(db, registry, request, actor=actor, allowed=allowed)}


def _subjects(db, kind, patient_ids):
    return {row["note_id"]: {"patient_id": row["patient_id"], "label": "合成の訪問記録", "version": row["version"],
                             "digest": hashlib.sha256(row["note"].encode()).hexdigest()}
            for row in _notes(db, patient_ids)}


def _facility_sheet(db, patient_ids, day):
    return {row["patient_id"]: [{"label": "合成の申し送り", "value": row["note"], "started_on": row["visit_date"],
                                 "caution": "", "basis": [{"kind": "nursing.visit_note", "id": row["note_id"]}]}]
            for row in _notes(db, patient_ids)}


def _collect_days(db, reading):
    rows = db.execute("SELECT visit_id,visit_date FROM visits WHERE patient_id=? AND kind='nursing.regular' AND "
                      "status='done' AND visit_date BETWEEN ? AND ?", (reading.patient_id, *reading.period)).fetchall()
    for row in rows:
        reading.pin(CORE_VISIT, row["visit_id"], items=("visit_days",))
    return [row["visit_date"] for row in rows]


def _report_rows(db, registry, scope, *, actor, allowed):
    patients = homecare_outputs.scoped_patients(db, scope, actor=actor, allowed=allowed)
    return [{"standard": [row["name"], registry.visit_kinds[row["kind"]]]} for row in db.execute(
        "SELECT v.patient_id,v.kind,p.name FROM visits v JOIN patients p USING(patient_id) "
        "WHERE v.visit_date=? AND v.kind LIKE 'nursing.%'", (scope["date"],))
        if patients is None or row["patient_id"] in patients]


def _save_reply(db, meeting_id, row, *, actor):
    db.execute("INSERT INTO nursing_meeting_replies VALUES(?,?)", (meeting_id, row["reply"]))
    audit(db, actor, "nursing.meeting_reply.create", meeting_id, None, row)


def _load_replies(db, meeting_ids):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='nursing_meeting_replies'").fetchone():
        return {}
    marks, params = in_values(meeting_ids)
    return {row["meeting_id"]: {"reply": row["reply"]} for row in db.execute(
        f"SELECT * FROM nursing_meeting_replies WHERE meeting_id IN ({marks})", params)}


def _run_importer(code, ledger_db, homecare_db, registry, *, limit):
    return homecare_post_imports.scan_messages(SPEC, ledger_db, homecare_db, registry, limit=limit)


def _count_notes(db):
    return len(_notes(db, [row[0] for row in db.execute("SELECT patient_id FROM patients")]))


def _notices(db, today):
    """Patients with recent regular nursing visits but no order of the module's kind in force: the order was never
    received, which the core's expiry notices cannot say — those only speak of a receipt that exists."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='nursing_visit_notes'").fetchone():
        return []
    patients = [row[0] for row in db.execute(
        "SELECT DISTINCT patient_id FROM visits WHERE kind='nursing.regular' AND status='done' AND "
        "visit_date >= date(?, '-60 days')", (today,))]
    if not patients:
        return []
    in_force = {row["patient_id"] for row in received.current_order_periods(db, ("nursing.order",), patients)
                if (row["valid_until"] or "9999-12-31") >= today}
    ever = {row[0] for row in db.execute("SELECT DISTINCT patient_id FROM received_documents WHERE kind='nursing.order'")}
    return [{"rule": "nursing.order_missing", "patient_id": patient, "key": f"order-missing:{patient}",
             "detail": "合成の指示書の受領がありません"}
            for patient in patients if patient not in in_force and patient not in ever]


STATISTICS = SimpleNamespace(
    LABELS={"nursing_notes": "合成の訪問記録"},
    office_counts=lambda db: {"nursing_notes_total": _count_notes(db)},
    overview=lambda db, day, month_start, month_end: {"records": {"nursing_notes": _count_notes(db)}},
    office_report={"documents": lambda r, db, done, cohort, args: r.add(
        "合成の訪問記録", ("記録が必要な訪問", len(done)), ("記録", _count_notes(db)))})

TABLES = {
    "nursing_visit_notes": contract.Table(contract.MUTABLE_ROOT, audit="audited as nursing.visit_note.*"),
    "nursing_order_items": contract.Table(contract.CHILD),
    "nursing_meeting_replies": contract.Table(contract.CHILD),
    "nursing_orders": contract.Table(contract.CHILD),
    "nursing_posts": contract.Table(contract.CHILD),
    "nursing_posts_pending": contract.Table(contract.PROJECTION),
    "nursing_posts_state": contract.Table(contract.PROJECTION)}


def nursing_module(folder):
    """Every slot of the contract the walk uses, in one declaration."""
    folder.mkdir()
    (folder / "0001_nursing.sql").write_text(SQL, encoding="utf-8")
    (folder / "0002_posts.sql").write_text(POSTS_SQL, encoding="utf-8")
    drafter = pipeline.Drafter(sources=(CORE_VISIT,), collect=_collect_days,
                               compose=lambda days, items: {"visit_days": days})
    write = homecare_registry.write
    api = SimpleNamespace(
        write=_write, WRITES={"note.create": write(_write, level="clinical_draft", dated_request_key=True),
                              "note.correct": write(_write, level="clinical_draft", dated_request_key=True),
                              "order.record": write(_write, level="nonclinical_write"),
                              "report.open": write(_write, level="clinical_draft")},
        communication_subjects=_subjects, facility_sheet=_facility_sheet, run_importer=_run_importer,
        notices=_notices,
        DRAFTERS={MONTHLY.kind: drafter},
        REPORTS={"nursing.visit_list": Report(
            label="合成の訪問一覧", formats=("print", "csv"), fieldsets={"standard": ("患者", "種類")},
            clean_scope=homecare_outputs.day_scope, rows=_report_rows)},
        MEETING_FORMS={"nursing.service_meeting": MeetingForm(
            (MeetingField("reply", "回答", "select", {"attend": "出席", "absent": "欠席"}, required=True),),
            lambda db, values: values, _save_reply, _load_replies)})
    years = {"label": "合成の保存期間（年）", "type": "int", "default": None, "nullable": True, "min": 1, "max": 100}
    return Module(
        "nursing", "合成看護", migrations=folder, tables=TABLES, api=api, statistics=STATISTICS,
        shared_qualifications=("core.nurse", "core.assistant_nurse"),
        roles={"nursing.primary_nurse": Role("合成の担当看護師", ("core.nurse", "core.assistant_nurse"))},
        visit_kinds={"nursing.regular": "合成の定期訪問", "nursing.emergency": "合成の緊急訪問"},
        regular_kinds=("nursing.regular",), urgent_kinds=("nursing.emergency",), record_kinds=("nursing.regular",),
        done_requires={"nursing.regular": ("core.nurse", "core.assistant_nurse"), "nursing.emergency": ("core.nurse",)},
        companion_requires={"nursing.regular": ("core.nurse", "core.assistant_nurse")},
        report_words=("看護",),
        visit_limits={"nursing.weekly_days": CountRule(("nursing.regular",), "訪問日数", unit="days", limit=2)},
        check_rules={"nursing_weekly_days": "合成の週の訪問日数"},
        external_visit_kinds={"nursing.bathing": "合成の訪問入浴"},
        settings={"nursing.order_warn_days": {"label": "合成の知らせる日数", "type": "int", "default": 0, "min": 0, "max": 60},
                  "nursing.keep_years": years},
        record_retention={"nursing.visit_note": RecordRetention("合成の訪問記録", "nursing.keep_years", lambda db, ids: [
            {"record_id": row["note_id"], "patient_id": row["patient_id"], "completed_on": row["visit_date"]}
            for row in _notes(db, ids)])},
        workflows={"nursing.care_plan": Workflow(
            "合成の看護計画", {"draft": "原案", "consent": "同意", "delivered": "交付"},
            {"draft": frozenset({"consent"}), "consent": frozenset({"delivered"}), "delivered": frozenset()}, "draft",
            due={"draft": DueRule(days=3)}, warn_days=5, requires={"consent": ("core.nurse",)})},
        received_kinds={"nursing.order": ReceivedKind("合成の指示書", order=True, max_months=6,
                                                      warn_days="nursing.order_warn_days")},
        notices={"nursing.order_missing": {"label": "合成の指示書の受領がない", "priority": "high"}},
        communication_subjects={"nursing.visit_note": "合成の訪問記録"},
        contact_purposes={"nursing.absence": ContactPurpose("合成の不在の連絡")},
        meeting_kinds={"nursing.service_meeting": "合成の会議"},
        outputs={"nursing.visit_list": "合成の訪問一覧"},
        documents=(MONTHLY,), drafters={MONTHLY.kind: "合成の月間報告"},
        importers={"nursing.posts": "合成の定型投稿"},
        system_actors={"nursing.post_import": SystemActor("合成の取込", ("nursing.post.",))},
        audit_kinds={"nursing.order.sign": "合成の指示書の登録", "nursing.post.import": "合成の投稿の取込"},
        audit_nouns={"nursing.visit_note": "合成の訪問記録", "nursing.meeting_reply": "合成の会議の回答"})


# ---- 画面と同じ入口 ----

class Office:
    """One office's ledger behind the browser's own routes, with a synthetic set of enabled modules."""

    def __init__(self, root, names):
        self.path, self.names = homecare_store.default_path(root), names
        self.registry = homecare_catalog.registry(names)
        self.db = homecare_store.connect(self.path, self.registry.modules)
        self.actor = None

    def post(self, op, **body):
        session = {"staff_id": self.actor, "auth_method": "session", "resident": True}
        return homecare_api.write(self.db, op, {"actor": self.actor, **body}, registry=self.registry, allowed=None,
                                  mcs_patients=list, actor_context=session, room_posts=self.room_posts)

    def saved(self, op, **body):
        return self.post(op, **body)["record"]

    def read(self, route, **params):
        return homecare_api.read(self.db, route, {key: str(value) for key, value in params.items()},
                                 registry=self.registry, allowed=None, mcs_patients=list)

    @staticmethod
    def room_posts(patient_id, since, until):
        return {"state": "ok", "posts": [{"id": 9, "project_id": ROOM, "date": "2026-06-09", "text": "訪問看護を実施しました"}]}

    def refused(self, code, op, **body):
        try:
            self.post(op, **body)
        except ValueError as error:
            assert homecare_api.error_body(error)["error"] == code, error
        else:
            raise AssertionError(f"{op} was not refused")


def register(office):
    """職員・患者・施設・関係機関・部屋を登録し、共通の資格を職員に付ける。"""
    office.actor = office.saved("staff.create", values={"name": "合成 看護", "qualifications": ["core.nurse"]})["staff_id"]
    ids = SimpleNamespace(nurse=office.actor)
    ids.mate = office.saved("staff.create", values={"name": "合成 准看", "qualifications": ["core.assistant_nurse"]})["staff_id"]
    ids.clerk = office.saved("staff.create", values={"name": "合成 事務", "qualifications": ["core.clerk"]})["staff_id"]
    ids.patient = office.saved("patient.create", values={"name": "合成 花子", "phone": "0"})["patient_id"]
    ids.facility = office.saved("facility.create", values={"name": "合成ホーム"})["facility_id"]
    office.post("residency.start", values={"patient_id": ids.patient, "facility_id": ids.facility, "started_on": "2026-01-01"})
    ids.office = office.saved("organization.create", values={"name": "合成医院", "kind": "medical"})["organization_id"]
    office.post("patient-organization.link", values={"patient_id": ids.patient, "organization_id": ids.office,
                                                     "relation": "physician", "started_on": "2026-01-01"})
    ids.family = office.saved("keyperson.create", patient=ids.patient, values={
        "name": "合成 家族", "relation": "長女", "phone": "0"})["keyperson_id"]
    office.post("team.assign", patient=ids.patient, staff=ids.nurse, role="nursing.primary_nurse", assignments=[])
    homecare_links.link(office.db, ids.patient, ROOM, actor=ids.nurse)
    return ids


def walk_settings(office):
    office.post("settings.update", reason="合成の決定", changes=[
        {"key": key, "value": value, "expected_version": 0}
        for key, value in (("nursing.order_warn_days", 7), ("nursing.keep_years", 2))])
    shown = office.read("settings", module="nursing")["settings"]
    assert {key: row["value"] for key, row in shown.items()} == {"nursing.order_warn_days": 7, "nursing.keep_years": 2}


def walk_visits(office, ids):
    """訪問の分類・同行・日数の数え方・報告の語・他事業所の訪問・保険の別。"""
    def book(day, start, kind="nursing.regular", **values):
        return office.saved("visit.create", values={"patient_id": ids.patient, "staff_id": ids.nurse, "kind": kind,
                                                    "visit_date": day, "start_time": start, **values})
    done = {"patient_id": ids.patient, "staff_id": ids.nurse, "kind": "nursing.regular", "visit_date": "2026-06-08",
            "start_time": "10:00", "status": "done"}
    office.refused("visit_not_qualified", "visit.create", values={**done, "companions": [{"staff_id": ids.clerk}]})
    visit = office.saved("visit.create", values={**done, "companions": [{"staff_id": ids.mate, "role": "介助"}]})
    assert [row["name"] for row in visit["companions"]] == ["合成 准看"]
    overdue = book("2026-06-09", "10:00")
    book("2026-06-08", "15:00", "nursing.emergency", status="done")

    def over_the_limit():
        found = office.read("schedule-checks", start=JUNE[0], end=JUNE[1])["check"]["findings"]
        return [row["detail"]["count"] for row in found if row["rule"] == "nursing_weekly_days"]
    assert over_the_limit() == []  # 緊急の訪問は数えない
    book("2026-06-12", "10:00")
    assert over_the_limit() == [3]

    if "pharmacy" in office.names:  # 同じ患者の同じ日の薬局の訪問は、看護の投稿の候補にならず、看護の日数にも入らない
        book("2026-06-09", "14:00", "pharmacy.home_visit")
        assert over_the_limit() == [3]
    made = office.post("visit-suggestions.generate", upto_day=TODAY)
    assert (made["overdue"], made["made"]) == (len(office.names), 1)
    suggestion, = office.read("suggestions")["items"]
    office.post("suggestion.accept", id=suggestion["suggestion_id"], expected_version=suggestion["version"])
    assert homecare_visits.visit(office.db, overdue["visit_id"])["status"] == "done"

    office.post("external-visit.create", values={"patient_id": ids.patient, "kind": "nursing.bathing",
                                                 "start_date": "2026-06-11"})
    assert office.read("external-visits", patient=ids.patient)["labels"]["nursing.bathing"] == "合成の訪問入浴"
    office.post("coverage.create", values={"patient_id": ids.patient, "kind": "medical", "started_on": "2026-01-01",
                                            "confirmed_on": "2026-01-01", "confirmed_method": "card"})
    assert office.read("coverage-on", patient=ids.patient, date=TODAY)["coverage"]["kind"] == "medical"
    return visit


def walk_records(office, ids, visit):
    """訪問記録（日付つきの受付番号）・訂正・保存期間・施設の1枚・伝達と確認・連絡。観察→訂正→受領確認の順。"""
    key = f"{int(time.time() * 1000)}-synthetic-request-key"
    note = office.saved("nursing/note.create", visit=visit["visit_id"], note="合成の様子", request_key=key)
    assert office.saved("nursing/note.create", visit=visit["visit_id"], note="合成の様子", request_key=key) == note

    correction = {"note_id": note["note_id"], "expected_version": 1, "note": "合成の様子（訂正）", "reason": "合成の書き損じ"}
    ckey = f"{int(time.time() * 1000)}-synthetic-correction-key"
    fixed = office.saved("nursing/note.correct", request_key=ckey, **correction)
    assert fixed["version"] == 2
    assert office.saved("nursing/note.correct", request_key=ckey, **correction) == fixed  # 同じ要求の再送で二重に訂正しない
    try:
        office.post("nursing/note.correct", request_key=ckey + "x", **{**correction, "note": "合成の別文"})
    except ValueError:
        pass  # 版の合わない訂正は拒否
    else:
        raise AssertionError("stale correction was not refused")
    row = office.db.execute("SELECT note,version FROM nursing_visit_notes WHERE note_id=?", (note["note_id"],)).fetchone()
    assert (row["note"], row["version"]) == ("合成の様子（訂正）", 2)

    kept, = office.read("record-retention", patient=ids.patient)["items"]
    assert (kept["label"], kept["until"], kept["past"]) == ("合成の訪問記録", "2028-06-08", False)
    sheet = office.read("facility-sheet", facility=ids.facility, day=TODAY)
    assert sheet["unavailable"] == [] and sheet["items"][0]["modules"]["nursing"][0]["value"] == "合成の様子（訂正）"

    version = {"version": 2, "digest": hashlib.sha256("合成の様子（訂正）".encode()).hexdigest()}
    told = office.saved("communication.record", expected=version, values={
        "patient_id": ids.patient, "recipient_type": "facility", "recipient_id": ids.facility,
        "subject_kind": "nursing.visit_note", "subject_id": note["note_id"], "method": "phone", "told_on": TODAY,
        "summary": "合成の申し送り"})
    office.post("communication.confirm", target="communication", id=told["communication_id"], expected=version, values={
        "confirmed_by": "合成 職員", "confirmed_role": "相談員", "confirmed_on": TODAY})
    item, = office.read("communications", patient=ids.patient)["items"]
    assert (item["label"], item["state"]) == ("合成の訪問記録", "current")
    office.post("contact.record", patient=ids.patient, values={
        "purpose": "nursing.absence", "recipient_kind": "keyperson", "recipient_id": ids.family, "channel": "phone",
        "direction": "out", "result": "absent", "contacted_at": "2026-06-09T09:00"})
    contact, = office.read("patient-contacts", patient=ids.patient)["items"]
    assert contact["rows"][0]["purpose_label"] == "合成の不在の連絡"
    return note, key


def walk_restart(office, ids, note, key):
    """閉じて開き直しても同じ台帳で続けられる。保管した要求キーの再送は保存済みの答えを返し、記録を増やさない。"""
    office.db.close()
    office.db = homecare_store.connect(office.path, office.registry.modules)
    count = office.db.execute("SELECT count(*) FROM nursing_visit_notes").fetchone()[0]
    visit_id = office.db.execute("SELECT visit_id FROM nursing_visit_notes WHERE note_id=?", (note["note_id"],)).fetchone()[0]
    again = office.post("nursing/note.create", visit=visit_id, note="合成の様子", request_key=key)
    assert again["record"]["note_id"] == note["note_id"]
    assert office.db.execute("SELECT count(*) FROM nursing_visit_notes").fetchone()[0] == count
    return office


def walk_received_order_and_plan(office, ids):
    """指示書の受領・工程・会議の項目と、期限のお知らせ・見込み日。"""
    order = {"patient_id": ids.patient, "kind": "nursing.order", "received_on": "2026-06-01", "organization_id": ids.office,
             "physician_name": "合成 医師", "issued_on": "2026-06-01", "valid_from": "2026-06-01", "valid_until": "2026-06-15"}
    office.refused("invalid_fields", "nursing/order.record", devices="合成の機器", values={**order, "valid_until": "2027-06-01"})
    office.post("nursing/order.record", devices="合成の機器", values=order)
    page = office.read("received-documents", patient=ids.patient)
    assert [row["physician_name"] for row in page["items"]] == ["合成 医師"]

    plan = office.saved("workflow.start", patient=ids.patient, expected_round=0,
                        values={"kind": "nursing.care_plan", "period": "", "reason": ""})
    assert plan["due_on"] == "2026-06-13"
    rules = {row["rule"] for row in office.read("notices")["items"]}
    assert {"core.workflow_soon", "core.received_soon"} <= rules, rules
    dates, unavailable = homecare_outlook.for_patients(office.db, office.registry, [ids.patient], TODAY)
    assert unavailable == [] and {"kind": "core.received_until", "date": "2026-06-15"} in dates[ids.patient]["outlook"]
    actor = office.actor
    office.actor = ids.clerk
    office.refused("not_qualified", "workflow.advance", id=plan["workflow_id"], expected_version=plan["version"],
                   values={"state": "consent"})
    office.actor = actor
    office.post("workflow.advance", id=plan["workflow_id"], expected_version=plan["version"], values={"state": "consent"})

    meeting = office.saved("meeting.create", patient=ids.patient, values={
        "kind": "nursing.service_meeting", "meeting_date": "2026-06-20", "module_values": {"reply": "attend"}})
    assert meeting["module_part"] == {"reply": "attend"}
    return plan


def walk_order_interruption(office, ids):
    """月をまたぐ中断と復帰: 5月いっぱいの指示書・6月の失効・更新による復帰。一度も受領していない患者との区別。"""
    second = office.saved("patient.create", values={"name": "合成 次郎", "phone": "0"})["patient_id"]
    third = office.saved("patient.create", values={"name": "合成 三郎", "phone": "0"})["patient_id"]
    office.post("patient-organization.link", values={"patient_id": second, "organization_id": ids.office,
                                                     "relation": "physician", "started_on": "2026-01-01"})
    may_order = {"patient_id": second, "kind": "nursing.order", "received_on": "2026-05-06",
                 "organization_id": ids.office, "physician_name": "合成 医師", "issued_on": "2026-05-01",
                 "valid_from": "2026-05-01", "valid_until": "2026-05-31"}
    office.post("nursing/order.record", devices="合成の機器", values=may_order)
    for patient in (second, third):
        office.saved("visit.create", values={"patient_id": patient, "staff_id": ids.nurse, "kind": "nursing.regular",
                                             "visit_date": "2026-05-20", "start_time": "10:00", "status": "done"})
    found = office.read("notices")["items"]

    def of(patient):
        return {(row["rule"], row["patient_id"]) for row in found if row["patient_id"] == patient}
    # 期限を過ぎた指示書は core の失効のお知らせ。一度も受領のない患者はモジュールの宣言した受領なしのお知らせ。
    assert ("core.received_expired", second) in of(second)
    assert ("nursing.order_missing", second) not in of(second)
    assert ("nursing.order_missing", third) in of(third)
    assert ("core.received_expired", third) not in of(third)
    expired, = [row for row in found if row["rule"] == "core.received_expired" and row["patient_id"] == second]
    assert "新しい版の記録が見つかりません" in expired["detail"]

    # 期限の改訂（前の版を引き継ぐ新しい指示書の受領）で失効のお知らせは消え、6月の訪問を再開できる。
    old_receipt, = [row for row in office.read("received-documents", patient=second)["items"]
                    if row["valid_until"] == "2026-05-31"]
    renewal = {"patient_id": second, "kind": "nursing.order", "received_on": TODAY,
               "organization_id": ids.office, "physician_name": "合成 医師", "issued_on": "2026-06-10",
               "valid_from": "2026-06-01", "valid_until": "2026-11-30", "supersedes": old_receipt["receipt_id"]}
    office.post("nursing/order.record", devices="合成の機器", values=renewal)
    found = office.read("notices")["items"]
    assert not [row for row in found if row["rule"] == "core.received_expired" and row["patient_id"] == second]
    resumed = office.saved("visit.create", values={"patient_id": second, "staff_id": ids.nurse, "kind": "nursing.regular",
                                                   "visit_date": TODAY, "start_time": "11:00", "status": "done"})
    assert resumed["visit_id"]
    return second, third


def walk_document_and_report(office, ids):
    """型付き文書の下書きから提供までと、帳票の印刷・CSV。"""
    def seen(document):
        return {"id": document["document_id"], "expected_version": document["version"]}
    draft = office.saved("nursing/report.open", patient=ids.patient, office=ids.office)
    made = office.post("document.generate", id=draft["document_id"])["document"]
    assert made["values"]["visit_days"] == ["2026-06-08", "2026-06-09"]
    ready = office.saved("document.save", **seen(made), values={"summary": "合成の要約"})
    final = office.saved("document.confirm", **seen(ready), expected_digest=ready["digest"])
    office.post("document.output", **seen(final), expected_digest=final["digest"], confirmed_version=1)
    office.post("document.provided", **seen(final), confirmed_version=1,
                values={"method": "fax", "provided_on": TODAY, "note": ""})
    body = {"report": "nursing.visit_list", "scope": {"date": "2026-06-12"}}
    assert office.post("output", format="print", **body)["rows"] == [["合成 花子", "合成の定期訪問"]]
    assert office.post("output", format="csv", **body).data.decode("utf-8-sig") == "患者,種類\r\n合成 花子,合成の定期訪問\r\n"
    return final


def add_order(source, message_id):
    with source.db as db:
        db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts,body_text,body_state,content_hash) "
                   "VALUES(?,?,?,'合成の指示','full',?)", (message_id, ROOM, int(NOW.timestamp()), "0" * 64))


def derive_imports(office, source, target):
    path, names, skipped = target
    assert (path, names, skipped) == (office.path, office.names, None)
    result: dict = {"errors": []}
    run_derive._derive_homecare_cooperation(source, result, time.monotonic() + 60, path, names)
    assert result["errors"] == [] and not result.get("deferred_stages"), result
    return result["homecare_cooperation"]


def import_order(office, source):
    """有効職種の決定だけを合成環境に置き換え、定期の導出で新しい指示を1件取り込む。"""
    codes = {"pharmacy": "pharmacy.cooperation_import", "nursing": "nursing.posts"}
    assert list(office.registry.importers) == [codes[name] for name in office.names]
    with patch.object(homecare_catalog, "configured", return_value=office.names):
        target = run_derive._homecare_cooperation_target({})
    outcome = derive_imports(office, source, target)
    if len(office.registry.importers) > 1:
        assert list(outcome) == list(office.registry.importers)
        outcome = outcome["nursing.posts"]
    assert outcome["imported"] == 1


def walk_import(office, source):
    with source.db as db:
        db.execute("INSERT INTO patients(project_id,project_type,patient_name) VALUES(?,'patient','合成 花子')", (ROOM,))
    add_order(source, 1)
    import_order(office, source)
    assert office.db.execute("SELECT count(*) FROM nursing_orders").fetchone()[0] == 1


def walk_statistics(office):
    stats = office.read("stats", day=TODAY)
    assert stats["visits"]["month"]["emergency_done"] == 1 and stats["records"]["nursing_notes"] == 1
    assert homecare_statistics.office_counts(office.db, office.registry)["nursing_notes_total"] == 1
    assert homecare_statistics.office_labels(office.registry)["nursing_notes"] == "合成の訪問記録"
    report = office_report.Report((date(2026, 6, 1), date(2026, 6, 30)), "", None)
    today = NOW.date()
    done = office_report_homecare.visits(report, office.db, today=today)
    counted = {row[0]: row[1] for row in report.sections["訪問日別の実績"]}
    assert (counted["実施"], counted["定期訪問"], counted["緊急訪問・緊急共同指導"]) == (4, 3, 1)
    for name, section, args in (
            ("処方箋", office_report_homecare.prescriptions, ()), ("記録・報告書", office_report_homecare.documents, (done,)),
            ("職員別負荷", office_report_homecare.staff_period_load, ()),
            ("患者", office_report_homecare.patients, (today, set())), ("協力薬局", office_report_homecare.cooperation, ()),
            ("記録・報告書の残り", office_report_homecare.current_documents, ()),
            ("予定・処方", office_report_homecare.forecast, (today,))):
        report.collect(name, section, office.db, *args)
    assert report.missing == []
    assert report.sections["合成の訪問記録"] == (("記録が必要な訪問", 3), ("記録", 1))
    assert ("医療保険", 1, "人") in report.sections["利用中の患者・現在"]  # core の表なので、薬局の表がなくても数える
    # 薬局の表がない台帳では、薬局の節を0件として出さない
    pharmacy = {"処方箋・発行日基準", "薬局の訪問記録・配薬のみを除く", "報告書・訪問日基準", "協力薬局・現在", "記録・報告書の残り・現在"}
    assert pharmacy & set(report.sections) == (pharmacy if "pharmacy" in office.names else set())


def audit_labels(office):
    """The names the audit log shows for the module's own kinds; none may fall back to the unnamed one."""
    kinds = [row[0] for row in office.db.execute("SELECT DISTINCT kind FROM audit_events WHERE kind LIKE 'nursing.%'")]
    shown = {row["kind"]: row["kind_label"] for row in office.read("audit-log", actor=office.actor, limit=200)["items"]}
    assert set(kinds) <= set(shown)
    return {kind: shown[kind] for kind in kinds}


AUDITED = {"nursing.visit_note.create": "合成の訪問記録の登録", "nursing.visit_note.correct": "合成の訪問記録の訂正",
           "nursing.order.sign": "合成の指示書の登録", "nursing.meeting_reply.create": "合成の会議の回答の登録",
           "nursing.post.import": "合成の投稿の取込"}


def walk_backup(office, folder):
    """バックアップの検査が看護の表と版を数え、写しを開き直しても記録が読める。"""
    copy = folder / "copy.db"
    with closing(sqlite3.connect(copy)) as target:
        office.db.backup(target)
        target.execute("PRAGMA journal_mode=DELETE")
    assert local_backup.valid_homecare_copy(str(copy))
    found = backup_evidence.homecare_inventory_snapshot(copy)
    assert found["migrations"] == {module.name: len(homecare_store.migrations(module.migrations))
                                   for module in office.registry.modules}
    assert found["counts"]["nursing_visit_notes"] == found["counts"]["visit_staff"] == 1
    assert backup_evidence.homecare_inventory_matches(copy, found)
    with closing(homecare_store.connect(copy, office.registry.modules)) as restored:
        assert [row["note"] for row in restored.execute("SELECT note FROM nursing_visit_notes")] == ["合成の様子（訂正）"]


def walk(root, names, folder, source):
    """Every area in the order an office meets them; returns the office and what was made for the disabled reading."""
    office = Office(root, names)
    ids = register(office)
    assert contract.lint_tables(office.db, office.registry.modules) == []
    if "pharmacy" not in names:
        assert not office.db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'pharmacy_%'").fetchone()
        assert not office.db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'prescription%'").fetchone()
    walk_settings(office)
    visit = walk_visits(office, ids)
    note, key = walk_records(office, ids, visit)
    office = walk_restart(office, ids, note, key)
    plan = walk_received_order_and_plan(office, ids)
    walk_order_interruption(office, ids)
    final = walk_document_and_report(office, ids)
    walk_import(office, source)
    walk_statistics(office)
    assert audit_labels(office) == AUDITED
    walk_backup(office, folder)
    return office, ids, plan, final


def assert_visits_keep_their_names(office, ids):
    """無効にしたモジュールの訪問も、印刷・月の確認・カレンダー・予定表・検索で宣言の表示名になる。新しくは選べない。"""
    regular, emergency, month = "合成の定期訪問", "合成の緊急訪問", JUNE[0][:7]
    printed = office.post("output", report="daily-visits", format="print", scope={"date": "2026-06-08"})["rows"]
    assert [row[2] for row in printed] == [regular, emergency]
    review = office.read("monthly-review", month=month)["review"]
    assert review["tallies"]["by_kind"] == {regular: 3, emergency: 1}
    assert {regular, emergency} <= {visit["kind"] for row in review["patients"] for visit in row["visits"]}
    marks = office.read("marks", patient=ids.patient, **{"from": JUNE[0], "to": JUNE[1]})["marks"]
    assert {f"10:00 {regular}", f"15:00 {emergency}"} <= {row["detail"] for row in marks}
    for kind, recipient in (("patient", ids.patient), ("facility", ids.facility), ("organization", ids.office)):
        rows = office.read("recipient-schedule", recipient_type=kind, recipient_id=recipient, month=month)["schedule"]
        assert {regular, emergency} <= {row["kind"] for row in rows}, kind
    results = Mock()
    homecare_search.LedgerSearch(office.db, results, registry=office.registry, allowed=None, patients=None, projects=None,
                                 actor=office.actor).visits()
    titles = " ".join(call.kwargs["title"] for call in results.add.call_args_list)
    assert regular in titles and emergency in titles
    overdue = homecare_notices.compute(office.db, office.registry, "2026-06-20")
    assert f"{regular}の予定が残っています" in {row.get("detail") for row in overdue}
    meta = office.read("meta")
    assert "nursing.regular" not in meta["visit_kinds"] and meta["visit_kind_labels"]["nursing.regular"] == regular
    office.refused("invalid_fields", "visit.create", values={
        "patient_id": ids.patient, "staff_id": ids.nurse, "kind": "nursing.regular", "visit_date": "2026-06-25"})


def walk_disabled(root, ids, plan, final, source):
    """合成のモジュールを外しても記録は残り、表示名つきで読める。書込みは断り、戻すと続きから使える。"""
    office = Office(root, ("pharmacy",))
    office.actor = ids.nurse
    with closing(office.db):
        add_order(source, 2)
        assert list(office.registry.importers) == ["pharmacy.cooperation_import"]
        outcome = derive_imports(office, source, run_derive._homecare_cooperation_target({}))
        assert outcome["imported"] == 0
        assert [row[0] for row in office.db.execute("SELECT request_message_id FROM nursing_orders")] == [1]
        assert "nursing" not in {module["name"] for module in office.read("meta")["modules"]}
        assert audit_labels(office) == AUDITED
        assert_visits_keep_their_names(office, ids)
        assert office.read("external-visits", patient=ids.patient)["labels"]["nursing.bathing"] == "合成の訪問入浴"
        assert [row["label"] for row in office.read("record-retention", patient=ids.patient)["items"]] == ["合成の訪問記録"]
        assert len(office.read("received-documents", patient=ids.patient)["items"]) == 1
        assert office.read("patient-contacts", patient=ids.patient)["items"][0]["rows"][0]["purpose_label"] == "合成の不在の連絡"
        told = {row["target"]: row for row in office.read("communications", patient=ids.patient)["items"]}
        assert (told["communication"]["label"], told["communication"]["state"]) == ("合成の訪問記録", "unknown")

        assert office.read("document-version", id=final["document_id"])["record"]["values"] == final["values"]
        workflow, = office.read("patient-workflows", patient=ids.patient)["items"]
        assert workflow["rows"][0]["events"][0]["to_label"] == "同意"
        for code, op, body in (
                ("module_disabled", "workflow.advance", {"id": plan["workflow_id"], "expected_version": 2,
                                                         "values": {"state": "delivered"}}),
                ("module_disabled", "document.correct", {"id": final["document_id"], "expected_version": final["version"],
                                                         "reason": "合成の理由"}),
                ("module_disabled", "settings.update", {"reason": "合成の決定", "changes": [
                    {"key": "nursing.keep_years", "value": 5, "expected_version": 1}]}),
                ("output_unknown", "output", {"report": "nursing.visit_list", "format": "print", "scope": {"date": TODAY}}),
                ("bad_request", "nursing/order.record", {})):
            office.refused(code, op, **body)
    office = Office(root, ("pharmacy", "nursing"))
    office.actor = ids.nurse
    with closing(office.db):
        import_order(office, source)
        orders = office.db.execute("SELECT patient_id, request_message_id FROM nursing_orders ORDER BY request_message_id")
        assert [tuple(row) for row in orders] == [(ids.patient, 1), (ids.patient, 2)]
        assert office.saved("workflow.advance", id=plan["workflow_id"], expected_version=2,
                            values={"state": "delivered"})["state"] == "delivered"


def walk_never_enabled(root):
    """同梱しただけで一度も有効にしていない薬局の事業所では、表と migration の版は増えない。統計の項目は契約どおり0で出る。"""
    office = Office(root, ("pharmacy",))
    with closing(office.db):
        assert not office.db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'nursing_%'").fetchone()
        assert "nursing" not in homecare_store.verified_backup_versions(office.db)
        assert office.read("stats", day=TODAY)["records"]["nursing_notes"] == 0
        assert contract.lint_tables(office.db, office.registry.modules) == []


def ship(patch, folder):
    """Ship the synthetic module beside the pharmacy: the catalog, and the one line a new module adds to the backup."""
    patch.setitem(homecare_catalog.AVAILABLE, "nursing", nursing_module(folder / "nursing_migrations"))
    tables = homecare_backup_tables.compose({**homecare_backup_tables.DECLARED, "nursing": {
        "nursing_visit_notes": 1, "nursing_order_items": 1, "nursing_meeting_replies": 1}})
    patch.setattr(homecare_backup_tables, "TABLES", tables)
    patch.setattr(backup_evidence, "HOMECARE_COUNT_TABLES", tuple(tables))
    patch.setattr(backup_evidence, "HOMECARE_COUNT_TABLES_ADDED",
                  backup_evidence.HOMECARE_COUNT_TABLES_ADDED | {name for name in tables if name.startswith("nursing_")})
    patch.setattr(homecare_visits, "site_now", lambda: NOW)
    patch.setattr(run_derive, "HOME", str(folder))


@pytest.fixture
def source(tmp_path, monkeypatch):
    """The office's synthetic MCS ledger, with the module shipped and the day fixed."""
    ship(monkeypatch, tmp_path)
    with closing(mcs_ledger.Ledger(str(tmp_path / "source.db"))) as ledger:
        yield ledger


@pytest.mark.parametrize("names", [("nursing",), ("pharmacy", "nursing"), ("nursing", "pharmacy")],
                         ids=["nursing-only", "beside-pharmacy", "nursing-first"])
def test_a_second_occupation_runs_an_office_by_declaration_alone(tmp_path, source, names):
    office, ids, plan, final = walk(tmp_path, names, tmp_path, source)
    office.db.close()
    if "pharmacy" in names:
        walk_disabled(tmp_path, ids, plan, final, source)


def test_a_shipped_module_that_is_not_enabled_adds_no_tables_and_counts_zero(tmp_path, source):
    walk_never_enabled(tmp_path)
