"""合成の患者1人の処方受取から訪問報告・薬歴への写しまでと、職員3人の引継ぎ・次の訪問の準備を、画面の操作順でつなぐ。"""
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

import access_log
import care_search
import drug_catalog
import homecare_api
import homecare_history
import homecare_links
import homecare_records
import homecare_search
import homecare_store
import homecare_visits
from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import local_chat_homecare
import mcs_local_chat
import mcs_util
from patient_context import extract_context
import patient_context_refresh
import patient_context_view
import pharmacy_copy
import pharmacy_drug_search
import pharmacy_search
from rx_testkit import line
from test_homecare import TAILNET, enroll_session, resident_request
from test_pharmacy_visit_report import REGISTRY, VISIT_DAY as DAY, World

NEXT = "2026-12-17"


def at(minute):
    """日本時間の分を、公開データの時刻にする。"""
    return datetime.fromisoformat(minute + ":00+09:00").timestamp()


COLLECTED = at("2026-12-17T08:50")


class Desk(World):
    def read(self, route, *, allowed=None, **params):
        return homecare_api.read(self.db, route, {k: str(v) for k, v in params.items()},
                                 registry=REGISTRY, allowed=allowed)

    def post(self, op, *, actor=None, allowed=None, **body):
        return homecare_api.write(self.db, op, {"actor": actor or self.clerk, **body}, registry=REGISTRY,
                                  allowed=allowed)["record"]

    def status(self):
        return self.read("pharmacy/report-status", **{"from": DAY, "to": DAY})["items"]

    def search(self, source, query, allowed=None):
        results = care_search.Results(query)
        search = homecare_search.LedgerSearch(self.db, results, registry=REGISTRY, allowed=allowed,
                                              patients=None, projects=None, actor=self.clerk)
        pharmacy_search.providers(search)[source]()
        return results.response()["items"]


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: DAY)
    monkeypatch.setattr(pharmacy_copy, "generic_resolver", lambda: None)
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {})
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    w = Desk(db)
    w.setting("core.office.name", "合成 薬局")
    w.setting("pharmacy.report.document_form", True)
    homecare_links.link(db, w.pid, 11, actor=w.pharmacist)
    w.rx("2026-11-26")
    yield w
    db.close()


def register(w):
    receipt = w.post("pharmacy/receipt.record", values={"patient_id": w.pid, "channel": "fax",
                                                        "received_at": DAY + "T08:00"})
    previous, = w.read("pharmacy/prescriptions", patient=w.pid, previous=1)["previous"]
    old, = w.read("pharmacy/prescriptions", patient=w.pid, id=previous["prescription_id"])["items"]
    values = {key: old[key] for key in ("patient_id", "institution", "department", "prescription_kind",
                                        "lines", "prep_groups", "mixes")}
    values.update(issued_on=DAY, copied_from=old["prescription_id"])
    rx = w.post("pharmacy/prescription.create", values=values, expected_source_version=old["version"],
                expected_previous_key=f"source:{previous['effective_source_id']}")
    assert rx["copied_from"] == old["prescription_id"] and rx["entry_method"] == "copy"
    rid = rx["prescription_id"]
    w.post("pharmacy/receipt.link", id=receipt["receipt_id"], expected_version=receipt["version"], prescription=rid)
    linked, = w.read("pharmacy/prescriptions", patient=w.pid, id=rid)["items"]
    assert linked["received_at"] == receipt["received_at"] and linked["issued_on"] == DAY
    assert not w.read("pharmacy/receipts.pending")["items"]
    return linked


def dispense(w, rx):
    item, = w.read("pharmacy/dispensing.board", prescription=rx["prescription_id"], active=1)["items"]
    board = w.read("pharmacy/dispensing.board", status="open", focus_patient=w.pid,
                   focus_prescription=rx["prescription_id"])
    assert board["focus_order_id"] == item["order_id"]
    order = w.read("pharmacy/dispensing.order", id=board["focus_order_id"])["record"]
    assert order["workers"] == [w.clerk] and not order["stale"]
    checks = {key: {"staff_id": w.clerk, "result": "done", "reason": ""}
              for key in ("prescription", "drug", "packaging", "label", "patient")}
    for step in ("packaging", "audit", "stapling", "set"):
        assert order["step"] == step
        extra = {"actor": w.pharmacist, "checks": checks} if step == "audit" else {}
        order = w.post("pharmacy/dispensing.step", id=order["order_id"], expected_version=order["version"],
                       step=step, action="done", **extra)
    assert order["ready"]
    return order


def plan(w):
    return w.post("visit.create", values={"patient_id": w.pid, "staff_id": w.pharmacist,
                                          "visit_date": DAY, "start_time": "10:00", "kind": "pharmacy.home_visit",
                                          "purposes": ["pharmacy.purpose.leftover"]})


def record_visit(w):
    planned = plan(w)
    vid = planned["visit_id"]
    visit = w.post("visit.update", id=vid, expected_version=planned["version"], actor=w.pharmacist,
                   values={"status": "done", "outcome": "合成の確認"})
    options = w.read("pharmacy/visit-choices", visit=vid, patient=w.pid)
    button = next(c for c in options["fields"]["adherence"] if c["code"] == "sometimes")
    choices = {"adherence": [button["code"]]}
    draft = w.post("pharmacy/visit-record.create", choices=choices, expected_visit_version=visit["version"],
                   values={"patient_id": w.pid, "visit_id": vid, "adherence": button["label"],
                           "patient_specific": "合成の朝食時の確認", "guidance": "合成の説明"})
    assert w.read("pharmacy/visit-choices", visit=vid)["choices"] == choices
    record = w.post("pharmacy/visit-record.confirm", id=draft["record_id"], actor=w.pharmacist,
                    expected_version=draft["version"], expected_visit_version=visit["version"])
    assert record["status"] == "confirmed"
    return visit, record


def prepare(w, visit, record):
    shown = w.read("pharmacy/visit-report-materials", record_id=record["record_id"])
    assert (shown["record"]["version"], shown["visit"]["version"]) == (record["version"], visit["version"])
    doctor, = [entry for entry in shown["recipients"] if entry["relation"] == "physician"]
    result = w.post("pharmacy/visit-report.prepare", record_id=record["record_id"],
                    expected_record_version=record["version"], expected_visit_version=visit["version"],
                    recipients=[{key: doctor[key] for key in ("organization_id", "contact_id", "relation")}])
    entry, = result["results"]
    assert entry["state"] == "created"
    return w.read("document", id=entry["document_id"])["record"]


def confirm(w, draft):
    did = draft["document_id"]
    review = w.read("document-review", id=did)
    assert not review["issues"]
    return w.post("document.confirm", id=did, expected_version=draft["version"],
                  expected_digest=draft["digest"], actor=w.pharmacist)


def deliver(w, doc):
    target = dict(id=doc["document_id"], confirmed_version=doc["confirmed_version"])
    review = w.read("document-review", **target)
    issues = review["issues"]
    checked = {"kinds": sorted({i["kind"] for i in issues if i["kind"] != "required"}),
               "rows": {i["row"]: i["choices"][0][0] for i in issues if i["kind"] == "required"}}
    printed = w.post("document.output", **target, expected_version=doc["version"], expected_digest=doc["digest"],
                     expected_check=review["digest"], checked=checked)
    assert printed["output_id"] and printed["values"] == doc["values"]
    assert w.status()[0]["state"] == "output"
    return w.post("document.provided", **target, expected_version=doc["version"],
                  values={"method": "hand", "provided_on": DAY})


def chart(w, record):
    shown = w.read("pharmacy/chart-copy", id=record["record_id"])["record"]
    args = dict(id=record["record_id"], expected_version=record["version"], expected_digest=shown["digest"])
    text = w.post("pharmacy/chart-copy.text", **args)["text"]
    assert all(value in text for value in (record["adherence"], record["patient_specific"], DAY))
    mark = w.post("pharmacy/chart-copy.mark", **args)
    assert w.read("pharmacy/chart-copy", id=args["id"])["record"]["mark"] == mark


def test_receipt_to_chart_and_history(desk):
    w = desk
    rx = register(w)
    dispense(w, rx)
    visit, record = record_visit(w)
    draft = prepare(w, visit, record)
    assert draft["values"]["visit_date"] == DAY
    assert draft["values"]["purposes"] == ["残薬の確認と調整"]
    for key in ("adherence", "patient_specific", "guidance"):
        assert draft["values"][key] == record[key]
    assert ["pharmacy.prescription", rx["prescription_id"]] in draft["evidence"]["prescription_list"]
    assert w.read("stats", day=DAY)["records"]["rx_reports_draft"] == 1
    doc = confirm(w, draft)
    provision = deliver(w, doc)
    chart(w, record)

    row, = w.status()
    assert (row["visit_id"], row["record_id"], row["document_id"]) == (
        visit["visit_id"], record["record_id"], doc["document_id"])
    assert (row["visit_date"], row["provided_on"], row["state"]) == (DAY, DAY, "provided")
    history, = w.read("visits", patient=w.pid, on=DAY)["items"]
    assert history["visit_id"] == visit["visit_id"] and history["status"] == "done"
    marks = w.read("pharmacy/visit-marks", patient=w.pid, visits=visit["visit_id"])["items"]
    assert marks[str(visit["visit_id"])] == {"record": "confirmed", "report": "confirmed", "provided": "recorded"}
    complete = w.read("pharmacy/visits-missing-marks", patient=w.pid)
    assert not complete["items"]
    timeline = w.read("pharmacy/drug-timeline", patient=w.pid, **{"from": DAY, "to": DAY})["timeline"]
    bar, = [item for drug in timeline["rows"] for item in drug["items"] if item["issued_on"] == DAY]
    assert bar["prescription_id"] == rx["prescription_id"]
    stats = w.read("stats", day=DAY)
    assert stats["visits"]["today"]["done"] == stats["records"]["rx_records_confirmed_month"] == 1
    assert stats["records"]["rx_reports_draft"] == 0
    hit, = w.search("records", record["patient_specific"])
    assert (hit["record_id"], hit["at"], hit["status"]) == (record["record_id"], DAY, "confirmed")
    hit, = w.search("reports", record["patient_specific"])
    assert hit["document_id"] == doc["document_id"] and hit["status"] == "confirmed"
    assert not w.search("reports", record["patient_specific"], allowed={12})
    w.post("document.provision-reverse", id=provision["provision_id"])
    missing = w.read("pharmacy/visits-missing-marks", patient=w.pid)
    assert missing["history_revision"] != complete["history_revision"]
    row, = missing["items"]
    assert row["visit_id"] == visit["visit_id"] and row["marks"]["provided"] == "none"
    assert w.status()[0]["state"] == "output"
    w.db.execute("INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,reverses,actor,created_at)"
                 " VALUES(?,?,?,?,?,NULL,?,?)", (doc["document_id"], 1, "fax", "2026-12-09", "合成の既存記録", w.clerk, 1.0))
    marks = w.read("pharmacy/visit-marks", patient=w.pid, visits=visit["visit_id"])["items"]
    assert marks[str(visit["visit_id"])]["provided"] == "date_check"


@pytest.mark.parametrize("confirmed", [False, True])
@pytest.mark.parametrize("change", ["replace", "void"])
def test_changed_prescription_invalidates_the_set_and_flags_the_report(desk, confirmed, change):
    w = desk
    rx = register(w)
    order = dispense(w, rx)
    visit, record = record_visit(w)
    draft = prepare(w, visit, record)
    doc = confirm(w, draft) if confirmed else draft
    rid = rx["prescription_id"]
    if change == "replace":
        replacement = line("合成薬B錠", days=7, drug_code="690000002")
        w.post("pharmacy/prescription.update", id=rid, expected_version=rx["version"],
               values={"lines": [replacement], "prep_groups": [], "mixes": []})
    else:
        w.post("pharmacy/prescription.void", id=rid, expected_version=rx["version"], kind="entry_error")
    current = w.read("pharmacy/dispensing.order", id=order["order_id"])["record"]
    assert current["stale"] and not current["ready"]
    assert current["changed" if change == "replace" else "voided"]
    shown = w.read("document", id=doc["document_id"])["record"]
    assert shown["values"] == doc["values"] and shown["status"] == doc["status"]
    assert ["pharmacy.prescription", rid] in shown["changed"]
    assert "evidence_corrected" in shown["problems"]
    review = w.read("document-review", id=doc["document_id"])
    assert any(issue["kind"] == "source_changed" for issue in review["issues"])
    if not confirmed:
        with pytest.raises(ValueError, match="evidence_corrected"):
            w.post("document.confirm", id=doc["document_id"], expected_version=doc["version"],
                   expected_digest=doc["digest"], actor=w.pharmacist)


def test_record_correction_keeps_the_confirmed_report_and_flags_the_chart(desk):
    w = desk
    visit, record = record_visit(w)
    doc = confirm(w, prepare(w, visit, record))
    chart(w, record)
    corrected = w.post("pharmacy/visit-record.correct", id=record["record_id"], actor=w.pharmacist,
                       expected_version=record["version"], expected_visit_version=visit["version"],
                       reason="合成の訂正", values={"patient_specific": "合成の訂正後", "guidance": record["guidance"],
                                                 "adherence": record["adherence"]})
    assert w.read("pharmacy/chart-copy", id=corrected["record_id"])["record"]["changed"]
    shown = w.read("document", id=doc["document_id"])["record"]
    assert shown["values"] == doc["values"] and ["pharmacy.visit_record", record["record_id"]] in shown["changed"]


def test_cancelled_visit_leaves_the_report_queue(desk):
    w = desk
    visit, record = record_visit(w)
    draft = prepare(w, visit, record)
    cancelled = w.post("visit.update", id=visit["visit_id"], expected_version=visit["version"],
                       actor=w.pharmacist, values={"status": "cancelled"})
    assert not w.status() and w.read("stats", day=DAY)["visits"]["today"]["cancelled"] == 1
    with pytest.raises(homecare_store.Conflict, match="visit_not_done"):
        prepare(w, cancelled, record)
    shown = w.read("document", id=draft["document_id"])["record"]
    assert ["pharmacy.visit_day", visit["visit_id"]] in shown["changed"]


def test_outside_launch_cannot_read_or_write_the_patients_work(desk):
    w = desk
    rx = register(w)
    visit, record = record_visit(w)
    doc = prepare(w, visit, record)
    for route, params in (("pharmacy/prescriptions", {"patient": w.pid}),
                          ("pharmacy/chart-copy", {"id": record["record_id"]}),
                          ("document", {"id": doc["document_id"]})):
        with pytest.raises(ValueError, match="project_not_allowed"):
            w.read(route, allowed={12}, **params)
    with pytest.raises(ValueError, match="project_not_allowed"):
        w.post("pharmacy/prescription.void", allowed={12}, id=rx["prescription_id"],
               expected_version=rx["version"], kind="entry_error")
    with pytest.raises(ValueError, match="project_not_allowed"):
        w.post("document.confirm", allowed={12}, actor=w.pharmacist, id=doc["document_id"],
               expected_version=doc["version"], expected_digest=doc["digest"])
    assert w.read("document", allowed={11}, id=doc["document_id"])["record"]["status"] == "draft"


class Member:
    """1人の職員の端末。本人のセッションで、常駐画面と同じ入口から読み書きする。"""

    def __init__(self, w, server, name, login, *codes):
        self.id = homecare_records.create(w.db, "staff", {"name": name, "qualifications": list(codes),
                                                          "tailscale_login": login},
                                          actor=w.pharmacist, registry=REGISTRY)["staff_id"]
        self.server, self.name, self.login = server, name, login
        self.cookie, _staff = enroll_session(server, login)

    def call(self, method, path, body=None):
        status, raw = resident_request(self.server, method, "/api/hc/" + path, body, login=self.login,
                                       cookie=self.cookie)
        return status, json.loads(raw)

    def read(self, path):
        status, answer = self.call("GET", path)
        assert status == 200, answer
        return answer

    def post(self, op, **body):
        status, answer = self.call("POST", op, body)
        assert status == 200, answer
        return answer["record"]


@pytest.fixture
def office(desk, tmp_path, monkeypatch):
    """事務・確定する薬剤師・引き継ぐ薬剤師の3人が、それぞれの端末でサインインした事業所。"""
    monkeypatch.setattr(local_chat_homecare, "mcs_patients", lambda snapshot, allowed: [
        {"project_id": 11, "patient_name": "合成 花子"}])
    server = SimpleNamespace(
        server_port=8765, token="synthetic-capability", csrf="synthetic-csrf", snapshot="unused", allowed={11},
        homecare=tmp_path / "homecare.db", homecare_registry=REGISTRY, route_settings=None, tailnet_host=TAILNET,
        cmd_int=None, denials=mcs_local_chat.DenialRecords(), mark_activity=lambda: None, access_log_dir=tmp_path)
    return (Member(desk, server, "合成 受付", "desk@example.invalid"),
            Member(desk, server, "合成 確定", "confirm@example.invalid", "pharmacy.pharmacist"),
            Member(desk, server, "合成 引継ぎ", "next@example.invalid", "pharmacy.pharmacist"))


@pytest.mark.parametrize("resident", [False, True])
def test_report_preview_http_preserves_lists_and_checks_each_read(desk, office, resident):
    """通常起動と常駐の HTTP 入口から、旧様式と新様式の一覧・初稿を読み分ける。"""
    _, member, _ = office
    server = member.server
    if not resident:
        server.tailnet_host = None

    def get(path, expected=200):
        if resident:
            status, data = member.call("GET", path)
        else:
            status, raw = resident_request(server, "GET", f"/{server.token}/api/hc/{path}", login=None,
                                           headers=[("Host", f"127.0.0.1:{server.server_port}")])
            data = json.loads(raw)
        assert status == expected, (path, data)
        return data

    desk.setting("pharmacy.report.document_form", False)
    desk.coverage()
    visit = desk.visit()
    record = desk.record(visit)
    reports = f"pharmacy/reports?patient_id={desk.pid}"
    materials = f"pharmacy/visit-report-materials?record_id={record['record_id']}"
    old = (f"{reports}&preview=1&record_id={record['record_id']}"
           f"&record_version={record['version']}&visit_version={visit['version']}")
    new = materials + "&preview=1"
    actor = f"&actor={member.id}"
    assert get(reports) == {"reports": []}
    assert get(reports + "&summary=1")["methods"]
    if not resident:
        assert get(old + actor, 400) == {"error": "auth_required"}
        desk.setting("core.security.normal_mode_write_level", "clinical_draft")
    preview = get(old + actor)["preview"]
    assert preview["record_id"] == record["record_id"] and preview["fields"]
    if resident:
        assert get(old)["preview"] == get(old + "&actor=0")["preview"] == preview

    desk.setting("pharmacy.report.document_form", True)
    assert all("preview" not in row for row in get(materials)["recipients"])
    assert {row["relation"] for row in get(new + actor)["recipients"] if "preview" in row} == {"physician", "caremanager"}
    if resident:
        assert all("preview" in row for row in get(new)["recipients"])
    for invalid in (reports + "&extra=1", reports + "&summary=1&summary=1", old + "&summary=1",
                    old + actor + actor, materials + "&extra=1", materials + "&preview=1&preview=1",
                    new + actor + "&extra=1"):
        assert set(get(invalid, 400)) == {"error"}
    server.allowed = {12}
    for path in (old + actor, new + actor):
        assert get(path, 400) == {"error": "project_not_allowed"}


def test_three_staff_receive_confirm_and_hand_over_with_their_names_and_times(desk, office, tmp_path, monkeypatch):
    w = desk
    reception, pharmacist, successor = office
    # This scenario measures the sequence across three sessions. A wall clock
    # adjustment between their requests must not change the simulated shift.
    epoch, start = time.time(), time.monotonic()
    monkeypatch.setattr(time, "time", lambda: epoch + (time.monotonic() - start))
    began = time.time()
    receipt = reception.post("pharmacy/receipt.record", values={"patient_id": w.pid, "channel": "fax",
                                                                "received_at": DAY + "T08:00"})
    rx = reception.post("pharmacy/prescription.create", values={
        "patient_id": w.pid, "issued_on": DAY, "institution": "合成 医院", "prescription_kind": "regular",
        "lines": [line("合成薬A錠5mg", days=14)], "prep_groups": [], "mixes": []})
    receipt = reception.post("pharmacy/receipt.link", id=receipt["receipt_id"], expected_version=receipt["version"],
                             prescription=rx["prescription_id"])
    visit = reception.post("visit.create", values={"patient_id": w.pid, "staff_id": pharmacist.id, "visit_date": DAY,
                                                   "start_time": "10:00", "kind": "pharmacy.home_visit"})
    episode = reception.post("pharmacy/episode.create", values={"visit_id": visit["visit_id"]})
    work = reception.post("pharmacy/work_item.create", values={
        "episode_id": episode["episode_id"], "kind": "report", "title": "合成の報告",
        "assignee_staff_id": pharmacist.id})

    assert pharmacist.read(f"sheet?patient={w.pid}")["patient"]["patient_id"] == w.pid
    visit = pharmacist.post("visit.update", id=visit["visit_id"], expected_version=visit["version"],
                            values={"status": "done", "outcome": "合成の確認"})
    draft = pharmacist.post("pharmacy/visit-record.create", choices={}, expected_visit_version=visit["version"],
                            values={"patient_id": w.pid, "visit_id": visit["visit_id"], "patient_specific": "合成の確認"})
    confirm = {"id": draft["record_id"], "expected_version": draft["version"], "expected_visit_version": visit["version"]}
    # 事務は確定できず、薬剤師の番号を書いて送っても通らない。
    op = "pharmacy/visit-record.confirm"
    assert reception.call("POST", op, confirm) == (400, {"error": "pharmacist_required"})
    assert reception.call("POST", op, {**confirm, "actor": pharmacist.id}) == (403, {"error": "actor_mismatch"})
    record = pharmacist.post("pharmacy/visit-record.confirm", **confirm)
    assert (record["status"], record["confirmed_by"]) == ("confirmed", pharmacist.id)

    handed = pharmacist.post("pharmacy/work_item.assign", id=work["work_item_id"], expected_version=work["version"],
                             staff_id=successor.id)
    assert (handed["assignee_staff_id"], handed["status"]) == (successor.id, "open")
    # 引継ぎの前の画面から進めても、後の担当を上書きしない。
    old = {"id": work["work_item_id"], "expected_version": work["version"], "to_status": "in_progress"}
    assert pharmacist.call("POST", "pharmacy/work_item.transition", old)[0] == 409
    assert not pharmacist.read(f"pharmacy/work-items?assignee={pharmacist.id}")["items"]
    mine, = successor.read(f"pharmacy/work-items?assignee={successor.id}")["items"]
    assert mine["work_item_id"] == work["work_item_id"]
    successor.read(f"sheet?patient={w.pid}")
    taken = successor.post("pharmacy/work_item.transition", id=mine["work_item_id"], expected_version=mine["version"],
                           to_status="in_progress")
    ended = time.time()

    assert began <= record["confirmed_at"] <= ended
    audit = [row for row in reversed(homecare_history.audit_log(w.db, registry=REGISTRY, limit=200)["items"])
             if row["at"] >= began]
    assert [row["event_id"] for row in audit] == sorted(row["event_id"] for row in audit)
    steps = ("pharmacy.receipt.record", "pharmacy.receipt.link", "pharmacy.work_item.create", "visit_record.confirm",
             "pharmacy.work_item.assign", "pharmacy.work_item.transition")
    assert [(row["kind"], row["actor"], row["entity_id"]) for row in audit if row["kind"] in steps] == [
        ("pharmacy.receipt.record", reception.name, receipt["receipt_id"]),
        ("pharmacy.receipt.link", reception.name, receipt["receipt_id"]),
        ("pharmacy.work_item.create", reception.name, work["work_item_id"]),
        ("visit_record.confirm", pharmacist.name, record["record_id"]),
        ("pharmacy.work_item.assign", pharmacist.name, work["work_item_id"]),
        ("pharmacy.work_item.transition", successor.name, taken["work_item_id"])]
    assert [row["at"] for row in audit] == sorted(row["at"] for row in audit) and audit[-1]["at"] <= ended
    before, after = map(json.loads, w.db.execute("SELECT before_json,after_json FROM audit_events "
                                                 "WHERE kind='pharmacy.work_item.assign'").fetchone())
    assert (before["assignee_staff_id"], after["assignee_staff_id"]) == (pharmacist.id, successor.id)

    views = list(access_log.read(tmp_path))
    assert [(row["actor"], row["op"], row["kind"], row["patients"], row["outcome"]) for row in views] == [
        (f"tailscale:{member.login}", "view", "homecare.sheet", [11], "ok") for member in (pharmacist, successor)]
    # 引き継いだ人が開いたのは、引継ぎの後。
    assigned, = [row["at"] for row in audit if row["kind"] == "pharmacy.work_item.assign"]
    assert began - 0.001 <= views[0]["ts"] <= assigned <= views[1]["ts"] + 0.001 <= ended + 0.002
    assert access_log.verify(tmp_path)["ok"]


def test_a_b_a_prescriptions_keep_the_partner_the_starts_and_each_sources_dates(desk):
    """A院→B院→A院。最後のA院は、1行だけ開始日が2日遅い。"""
    w = desk

    def issue(day, institution, *lines):
        return w.post("pharmacy/prescription.create", values={
            "patient_id": w.pid, "issued_on": day, "institution": institution, "prescription_kind": "regular",
            "lines": list(lines), "prep_groups": [], "mixes": []})

    def two(first, second):
        return (line("合成薬B錠", days=14, started_on=first, drug_code="690000002"),
                line("合成薬C錠", 2, days=14, started_on=second, drug_code="690000003"))

    a1 = issue("2026-11-28", "合成A院", *two("2026-11-28", "2026-11-28"))
    b1 = issue("2026-12-05", "合成B院", line("合成薬D錠", days=7, started_on="2026-12-05", drug_code="690000004"))
    a2 = issue(DAY, "合成A院", *two("2026-12-12", "2026-12-14"))

    review = w.read("pharmacy/prescription-copy", patient=w.pid, id=a2["prescription_id"], format="diff")
    assert (review["comparison_state"], review["previous"]["prescription_id"]) == ("ok", a1["prescription_id"])
    diff = w.read("pharmacy/previsit-sheet", patient=w.pid)["sheet"]["prescription_diff"]
    assert [row["prescription_id"] for row in diff["evidence"]] == [a2["prescription_id"], a1["prescription_id"]]
    # B院の薬は差に混ざらない。開始日は比較の項目ではなく、下の服用期間に出る。
    assert (diff["state"], diff["items"], diff["unchosen"]) == ("no_change", [], None)

    timeline = w.read("pharmacy/drug-timeline", patient=w.pid, **{"from": "2026-11-28", "to": "2026-12-31"})["timeline"]
    bars = {(row["name"], item["prescription_id"]): (item["start"], item["end"])
            for row in timeline["rows"] for item in row["items"]}
    ours = {row["prescription_id"] for row in (a1, b1, a2)}
    assert {key: days for key, days in bars.items() if key[1] in ours} == {
        ("合成薬B錠", a1["prescription_id"]): ("2026-11-28", "2026-12-11"),
        ("合成薬C錠", a1["prescription_id"]): ("2026-11-28", "2026-12-11"),
        ("合成薬D錠", b1["prescription_id"]): ("2026-12-05", "2026-12-11"),
        ("合成薬B錠", a2["prescription_id"]): ("2026-12-12", "2026-12-25"),
        ("合成薬C錠", a2["prescription_id"]): ("2026-12-14", "2026-12-27")}

    # 服用の空きは、2日遅れて始まる1行だけに出る。
    assert {row["name"]: [(gap["from"], gap["to"]) for gap in row["gaps"]] for row in timeline["rows"] if row["gaps"]} == {
        "合成薬C錠": [("2026-12-12", "2026-12-13")]}

    answer = w.read("pharmacy/expected-next", patient_id=w.pid)
    assert answer["comparison_basis"] == {"prescription_id": a2["prescription_id"], "version": a2["version"]}
    # 次の処方は最後まで残る行の翌日、薬切れは最初に終わる行の翌日。B院の日付はA院の計算に入らない。
    dates = {row["institution"]: (row["prescription_id"], row["dates"]["next"]["calculated"],
                                  row["dates"]["runout"]["calculated"]) for row in answer["correctable"]}
    assert dates["合成A院"] == (a2["prescription_id"], "2026-12-28", "2026-12-26")
    assert dates["合成B院"] == (b1["prescription_id"], "2026-12-12", "2026-12-12")
    assert answer["expected"]["expected"] == "2026-12-28"


def publish(root, *posts):
    """連携先の部屋11の公開データを作る。``posts`` は (投稿日時, 本文)。"""
    snapshots = root / "data" / "snapshots"
    snapshots.mkdir(parents=True)
    with closing(ledger.Ledger(str(root / "ledger.db"))) as store:
        with store.db as db:
            db.execute("INSERT INTO patients(project_id,patient_name,fetch_state,history_floor,last_complete_fetch) "
                       "VALUES(11,'合成 花子','complete',-1,?)", (COLLECTED,))
            db.execute("INSERT INTO runs(run_id,started_at,finished_at,status,kind) VALUES(1,?,?,'ok','tick')",
                       (COLLECTED - 10, COLLECTED))
            for ident, (at, text) in enumerate(posts, 1):
                db.execute("INSERT INTO messages(message_id,project_id,sender_name,posted_at_ts,first_seen,body_text,"
                           "body_state,content_hash) VALUES(?,11,'合成 看護師',?,?,?,'full',?)",
                           (ident, at, at, text, f"{ident:064x}"))
                store.artifact_add_tx("extract_v1", json.dumps({"patient_context": extract_context(text)}), project_id=11,
                                      message_id=ident, meta={"hash": f"{ident:064x}", VERSION_KEY: CURRENT_VERSION})
        return ledger.publish_snapshot(str(root / "ledger.db"), str(snapshots))


@pytest.fixture
def mcs(desk, tmp_path, monkeypatch):
    """台帳とMCSの公開データの両方を読む画面。取得の記録は合成のフォルダーだけに置く。"""
    root = tmp_path / "mcs"
    monkeypatch.setattr(mcs_util, "HOME", str(root))

    def open_screen(*posts):
        return SimpleNamespace(snapshot=publish(root, *posts), allowed={11}, homecare=tmp_path / "homecare.db",
                               homecare_registry=REGISTRY)
    return open_screen


def brief(w, screen):
    """訪問前の1枚のMCS側。節の名前から中身を引く。"""
    answer = local_chat_homecare.answer(screen, "GET", "sheet-brief", f"patient={w.pid}&project=11")
    return {section["key"]: section for section in answer["data"]["sections"]}


def test_receipt_comparison_supply_sheet_calls_and_record(desk, mcs, monkeypatch):
    w = desk
    monkeypatch.setattr(homecare_visits, "site_now", lambda: datetime.fromisoformat("2026-12-17T09:30:00+09:00"))
    # 受領 → 前回との比較
    receipt = w.post("pharmacy/receipt.record", values={"patient_id": w.pid, "channel": "fax",
                                                        "received_at": DAY + "T08:00"})
    rx = w.post("pharmacy/prescription.create", values={
        "patient_id": w.pid, "issued_on": DAY, "institution": "合成 医院", "prescription_kind": "regular",
        "lines": [line("合成薬A錠5mg", days=14, started_on=DAY),
                  line("合成薬E錠", 2, days=7, started_on=DAY, drug_code="690000005")], "prep_groups": [], "mixes": []})
    w.post("pharmacy/receipt.link", id=receipt["receipt_id"], expected_version=receipt["version"],
           prescription=rx["prescription_id"])
    rx, = w.read("pharmacy/prescriptions", patient=w.pid, id=rx["prescription_id"])["items"]
    review = w.read("pharmacy/prescription-copy", patient=w.pid, id=rx["prescription_id"], format="diff")
    assert review["previous"]["issued_on"] == "2026-11-26"

    # 見込みと残薬: 事務が数えた残りは確認待ち、薬剤師が確かめて補正するまで見込み日は動かない
    first, record = record_visit(w)
    count = {"patient_id": w.pid, "visit_id": first["visit_id"], "basis_prescription_id": rx["prescription_id"],
             "remaining_days": 3, "includes_visit_day": True, "covers": "previous"}

    def supply():
        answer = w.read("pharmacy/expected-next", patient_id=w.pid)
        source, = answer["correctable"]
        return answer["expected"], source

    counted = w.post("pharmacy/supply-observation.save", values=count, expected_version=0,
                     expected_basis_version=rx["version"])
    expected, source = supply()
    assert source["waiting"]["remaining_days"] == 3 and "observed" not in source
    w.post("pharmacy/supply-observation.save", actor=w.pharmacist, values=count, confirm=True,
           expected_version=counted["version"], expected_basis_version=rx["version"])
    expected, source = supply()
    observed = source["observed"]
    assert observed["dates"] == {"next": "2026-12-27", "runout": "2026-12-20"}  # 計算の日付に残りの3日を足す
    assert (expected["expected"], expected["first_runout"]["date"]) == ("2026-12-24", "2026-12-17")
    w.post("pharmacy/supply.adjust", actor=w.pharmacist, patient=w.pid, kind="next", date=observed["dates"]["next"],
           reason="合成の残薬", basis_prescription=rx["prescription_id"], expected_basis_version=rx["version"],
           observation=observed["observation_id"], expected_observation_version=observed["version"])

    # 次の訪問の前の1枚
    monkeypatch.setattr(homecare_visits, "site_today", lambda: NEXT)
    planned = w.post("visit.create", values={"patient_id": w.pid, "staff_id": w.pharmacist, "visit_date": NEXT,
                                             "start_time": "14:00", "kind": "pharmacy.home_visit"})
    sheet = w.read("pharmacy/previsit-sheet", patient=w.pid)["sheet"]
    assert [row["issued_on"] for row in sheet["prescription_diff"]["evidence"]] == [DAY, "2026-11-26"]
    assert any(text.startswith("追加 合成薬E錠") for text in sheet["prescription_diff"]["items"])
    # 1枚の応答は計算の日付を持ち、画面は薬剤師が直した日付を重ねて出す。
    expected, _source = supply()
    assert sheet["expected_next"] == expected["human_adjustment"]["calculated"] == "2026-12-24"
    assert expected["expected"] == "2026-12-27"
    assert sheet["carryover"]["evidence"][0]["record_id"] == record["record_id"]
    assert [item["text"] for item in sheet["carryover"]["items"]] == ["合成の朝食時の確認"]
    screen = mcs((at("2026-12-09T09:00"), "病名: 合成の前の記録"), (at("2026-12-15T09:00"), "病名: 合成の新しい記録"))
    changes = brief(w, screen)["changes"]
    assert [item["message_id"] for item in changes["items"]] == [2] and "合成の新しい記録" in changes["items"][0]["text"]

    # 電話: 不通 → 折返し待ち → 回答
    def call(minute, **values):
        return w.post("visit-contact.record", visit=planned["visit_id"], expected_version=visit()["version"],
                      values={"recipient_kind": "patient", "recipient_id": w.pid, "channel": "phone",
                              "contacted_at": f"{NEXT}T{minute}", **values})["call_id"]

    def waiting():
        return [(row["contact_id"], row["result"], row["next_staff_id"]) for row in w.read("contact-followups")["items"]]

    def visit():
        return w.read("visits", patient=w.pid, on=NEXT)["items"][0]

    absent = call("09:00", direction="out", result="absent", next_staff_id=w.clerk)
    assert waiting() == [(absent, "absent", w.clerk)]
    missed = call("09:10", direction="missed", result="callback", next_staff_id=w.pharmacist)
    assert waiting() == [(missed, "callback", w.pharmacist)]
    answered = call("09:20", direction="out", result="replied", decision="confirmed")
    assert not waiting()
    thread, = w.read("patient-contacts", patient=w.pid)["items"]
    assert [(row["contact_id"], row["result"]) for row in reversed(thread["rows"])] == [
        (absent, "absent"), (missed, "callback"), (answered, "replied")]
    # 電話したこと・回答があったことは、訪問と記録を終えたことにしない。
    assert (visit()["status"], visit()["time_confirmed"]) == ("planned", 1)
    records = w.read("pharmacy/visit-records", patient_id=w.pid)["records"]
    assert [row["visit_id"] for row in records] == [first["visit_id"]]

    # 記録
    done = w.post("visit.update", id=planned["visit_id"], expected_version=visit()["version"], actor=w.pharmacist,
                  values={"status": "done", "outcome": "合成の確認"})
    draft = w.post("pharmacy/visit-record.create", choices={}, expected_visit_version=done["version"],
                   values={"patient_id": w.pid, "visit_id": done["visit_id"], "patient_specific": "合成の次回の確認"})
    latest = w.post("pharmacy/visit-record.confirm", id=draft["record_id"], actor=w.pharmacist,
                    expected_version=draft["version"], expected_visit_version=done["version"])
    carryover = w.read("pharmacy/previsit-sheet", patient=w.pid)["sheet"]["carryover"]
    assert carryover["evidence"][0]["record_id"] == latest["record_id"]
    assert [item["text"] for item in carryover["items"]] == ["合成の次回の確認"]


def test_a_day_without_posts_and_a_day_the_collection_stopped_are_told_apart(desk, mcs, monkeypatch):
    """1枚の「変化」はどちらの日も空で、取得が止まっていることは同じ画面へ別に届く。"""
    w = desk
    record_visit(w)
    # 同じ公開データの読取り結果を使い回さず、毎回読み直す。
    monkeypatch.setattr(patient_context_view, "EVIDENCE_REUSE_S", 0)
    # 前回の訪問より後の投稿はない。
    screen = mcs((at("2026-12-09T09:00"), "病名: 合成の前の記録"))
    unread = brief(w, screen)["changes"]
    assert unread["items"] == [] and unread["empty"] == "解析が完了していないため、該当する記録の有無は未確認です"

    # 解析の完了だけを差し替える。完了の判定そのものは tests/patients/ が確かめる。
    read = patient_context_refresh.context_view_read

    def analysed(*args, **kwargs):
        context, inference = read(*args, **kwargs)
        return context, {**inference, "complete": True, "status": "complete"}

    monkeypatch.setattr(patient_context_refresh, "context_view_read", analysed)

    def day(status, collection, finished):
        health = Path(mcs_util.HOME) / "data" / "health.json"
        health.write_text(json.dumps({"run_status": status, "collection": collection, "at": finished}), encoding="utf-8")
        os.utime(health, (finished, finished))
        probe = mcs_local_chat.response(str(screen.snapshot), {11}, "generation", "")
        return brief(w, screen)["changes"], probe["generation_id"], probe["pipeline"]

    quiet, generation, running = day("ok", "ok", COLLECTED + 600)
    stopped_changes, same_generation, stopped = day("session_expired", "incomplete", COLLECTED + 1200)
    assert quiet["items"] == [] and quiet["empty"] == "この範囲で該当する記録は見つかりません"
    assert stopped_changes == quiet and generation == same_generation
    assert (running["collection_state"], stopped["collection_state"]) == ("ok", "failed")
    # 止まった日は、最後に取得できた時刻が進まない。
    assert running["collected_at"] == stopped["collected_at"] == COLLECTED


def test_impact_preserves_each_recipient_the_observed_range_and_the_original_report(desk):
    import uuid

    import pharmacy_change_documents as bindings

    w = desk
    owner = {"auth_method": "session", "resident": True, "staff_id": w.pharmacist}
    rx = register(w)
    key = rx["prescription_id"]
    order = dispense(w, rx)
    visit, record = record_visit(w)
    doctor = confirm(w, prepare(w, visit, record))
    provided = deliver(w, doctor)
    manager = w.generate(w.open(visit, "caremanager"))
    frozen = w.db.execute("SELECT * FROM document_versions").fetchall()

    def impact(version, **opts):
        before = w.db.total_changes
        data = homecare_api.read(w.db, "pharmacy/change-impact",
                                 dict(patient=w.pid, prescription=key, version=version, **opts),
                                 registry=REGISTRY, allowed={11}, actor_context=owner)
        assert before == w.db.total_changes
        return data

    def correct(version, days):
        return w.post("pharmacy/prescription.update", id=key, expected_version=version,
                      values={"lines": [line("合成薬B錠", days=days, drug_code="690000002")], "prep_groups": [], "mixes": []})

    assert all(item["group"] == "history" for item in impact(rx["version"])["items"])
    changed = correct(rx["version"], 7)
    targets = w.read("pharmacy/home-observations", patient=w.pid)["targets"]
    selected, = [t for t in targets if t["prescription_id"] == key]
    target = {k: selected[k] for k in ("prescription_id", "prescription_version", "position", "digest")}
    w.post("pharmacy/home-observation.save", actor=w.pharmacist, expected_version=0,
           request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
           values=dict(patient_id=w.pid, visit_id=visit["visit_id"], visit_version=visit["version"], targets=[target],
                       place_kind="calendar", place="合成居間", timing="morning", starts_on=DAY, ends_on="2026-12-12",
                       result="set", source="direct", precision="minute", observed_at=DAY + "T11:00"))
    page = impact(changed["version"])
    home, = [r for r in page["items"] if r["kind"] == "home"]
    assert home["witnessed"] and home["ends_on"] == "2026-12-12" and home["timing"] == "morning"
    assert not bindings.stale_documents(w.db, set())
    reasons = bindings.stale_documents(w.db, {w.pid})
    assert {r["document_id"] for r in reasons} == {doctor["document_id"], manager["document_id"]}
    assert all(r["prescription_version"] is None and r["current_version"] == changed["version"] for r in reasons)
    assert all(bool(r["provided_on"]) == (r["recipient_relation"] == "physician") for r in reasons)
    w.post("document.correct", id=doctor["document_id"], actor=w.pharmacist, expected_version=doctor["version"],
           reason="合成の訂正")
    latest = correct(changed["version"], 8)
    version = latest["version"]
    page = impact(version)
    assert len(page["items"]) == 5 and all(r["group"] == "review" for r in page["items"])
    assert not next(r for r in page["items"] if r["kind"] == "home")["witnessed"]
    assert {r["recipient_relation"] for r in page["items"] if r["kind"] == "draft"} == {"physician", "caremanager"}
    old, = [r for r in page["items"] if r["kind"] == "document"]
    assert old["provided_on"] == DAY and old["output_at"] and old["confirmed_version"] == 1
    source = impact(version, detail="document", id=old["id"], revision=page["revision"])["detail"]
    assert source["document"]["values"] == doctor["values"] and source["charts"][0]["record_id"] == record["record_id"]
    with pytest.raises(ValueError, match="version_conflict"):
        w.post("document.output", id=doctor["document_id"], expected_version=doctor["version"], confirmed_version=1,
               expected_digest=doctor["digest"])
    current = w.read("pharmacy/dispensing.order", id=order["order_id"])["record"]
    assert current["stale"] and not current["ready"]
    restarted = w.post("pharmacy/dispensing.step", id=current["order_id"], actor=w.pharmacist, step=current["step"],
                       action="restart", expected_version=current["version"], expected_digest=current["current_digest"])
    assert restarted["step"] == "input" and not restarted["ready"]
    w.post("pharmacy/dispensing.step", id=current["order_id"], step="input", action="done", expected_version=restarted["version"])
    assert dispense(w, latest)["ready"]
    refreshed = impact(version)
    assert next(r for r in refreshed["items"] if r["kind"] == "order")["group"] == "history"
    w.post("document.provision-reverse", id=provided["provision_id"])
    with pytest.raises(ValueError, match="version_conflict"):
        impact(version, detail="document", id=old["id"], revision=refreshed["revision"])
    after = impact(version)
    assert not next(r for r in after["items"] if r["kind"] == "document")["provided_on"]
    detail = impact(version, detail="document", id=old["id"], revision=after["revision"])["detail"]
    assert detail["provisions"][0]["reversed"] and detail["provisions"][1]["reverses"] == provided["provision_id"]
    assert frozen == w.db.execute("SELECT * FROM document_versions").fetchall()


def _shift_rows(days):
    return [line("合成薬A錠5mg", rp_no=1, days=days, usage="朝食後", comment="合成の朝の原文"),
            line("合成薬A錠5mg", rp_no=2, days=14, usage="夕食後", comment="合成の夕の原文")]


def _shift_board(w, actor, day, allowed):
    return homecare_api.read(w.db, "pharmacy/change-worklist", {"date": day, "actor": actor},
                             registry=REGISTRY, allowed=allowed,
                             actor_context={"auth_method": "session", "resident": True, "staff_id": actor})


def _shift_targets(w, actor, rx, visit, day):
    import uuid

    targets = w.read("pharmacy/home-observations", patient=w.pid)["targets"]
    fields = ("prescription_id", "prescription_version", "position", "digest")
    selected = {r["position"]: {key: r[key] for key in fields} for r in targets
                if r["prescription_id"] == rx["prescription_id"]}
    assert set(selected) == {1, 2}
    for source, place, timing, position in [("direct", "calendar", "morning", 1), ("family", "bag", "evening", 2)]:
        w.post("pharmacy/home-observation.save", actor=actor, expected_version=0,
               request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
               values=dict(patient_id=w.pid, visit_id=visit["visit_id"], visit_version=visit["version"],
                           targets=[selected[position]], place_kind=place, place="居間" if place == "calendar" else "別袋",
                           timing=timing, starts_on="2026-12-21", ends_on=day, result="set", source=source,
                           precision="minute", observed_at=day + "T09:00"))


def _shift_call(w, substitute, other, day, plan_id):
    import uuid
    import homecare_organizations as offices

    with homecare_store.transaction(w.db):
        office = offices.add_contact_tx(w.db, {"organization_id": w.physician, "name": "合成A院 外来"},
                                         actor=w.pharmacist)["contact_id"]
        b = offices.create(w.db, {"kind": "medical", "name": "合成B院"}, actor=w.pharmacist)["organization_id"]
        another = offices.add_contact_tx(w.db, {"organization_id": b, "name": "合成B院 外来"},
                                          actor=w.pharmacist)["contact_id"]
        offices.link_tx(w.db, {"organization_id": b, "relation": "other", "patient_id": w.pid,
                               "started_on": DAY}, actor=w.pharmacist)
    for target in (office, another):
        w.post("contact.record", patient=w.pid, values={
            "purpose": "core.other", "recipient_kind": "organization", "recipient_id": target, "channel": "phone",
            "direction": "out", "contacted_at": day + "T09:05", "result": "waiting", "memo": "合成の未着確認"})
    proposal = w.post("pharmacy/inquiry.save", values={
        "patient_id": w.pid, "kind": "proposal", "category": "other", "target_drug": "合成薬A錠5mg",
        "content": "合成の照会", "rationale": "合成の確認", "to_whom": "合成A院", "channel": "phone"})
    inquiry = proposal["inquiry_id"]
    w.post("pharmacy/inquiry.send", actor=w.pharmacist, id=inquiry, expected_version=1, sent_at=day + "T09:10",
           contact={"recipient_kind": "organization", "recipient_id": office})
    selected = {"recipient_kind": "organization", "recipient_id": office}
    session = {"auth_method": "session", "resident": True, "staff_id": w.clerk}
    page = homecare_api.read(w.db, "contact-topics", {"patient": w.pid, "actor": w.clerk, **selected},
                             registry=REGISTRY, actor_context=session, allowed={11})
    assert len(page["items"]) == 2
    topics = []
    for row in page["items"]:
        detail = homecare_api.read(w.db, "contact-topics", {
            "patient": w.pid, "actor": w.clerk, **selected, "thread": row["thread_id"], "after": row["after"]},
            registry=REGISTRY, actor_context=session, allowed={11})
        answer = (dict(result="callback", answer_kind="none", next_staff_id=substitute, due_date=day, due_time="14:00")
                  if detail["inquiry"] else dict(result="replied", answer_kind="direct", memo="合成の発送済み回答"))
        topics.append({**{key: row[key] for key in ("thread_id", "after", "source_stamp")}, **answer})
    assert [r["result"] for r in topics].count("callback") == 1
    body = {"patient": w.pid, "actor": w.clerk, "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4()}",
            "common": {**selected, "recipient_version": page["recipient_version"], "direction": "out",
                       "channel": "phone", "contacted_at": day + "T09:15"}, "topics": topics}

    def post():
        return homecare_api.write(w.db, "contact.topics", body, registry=REGISTRY, allowed={11}, actor_context=session)

    first = post()
    w.post("visit.update", actor=substitute, id=plan_id, expected_version=1,
           values={"visit_date": "2026-12-28", "staff_id": substitute})
    counts = w.db.total_changes
    assert first == post() and counts == w.db.total_changes
    assert not w.db.execute("SELECT 1 FROM contact_logs WHERE patient_id=?", (other,)).fetchone()
    unresolved = w.db.execute("SELECT answered_at,reflected_prescription_id FROM pharmacy_inquiries WHERE inquiry_id=?",
                              (inquiry,)).fetchone()
    assert tuple(unresolved) == (None, None)
    assert not w.db.execute("SELECT 1 FROM pharmacy_intervention_outcomes WHERE inquiry_id=?", (inquiry,)).fetchone()
    assert not w.db.execute("SELECT 1 FROM contact_logs WHERE patient_id=? AND recipient_id=? AND result='callback' "
                            "AND due_time!='14:00'", (w.pid, office)).fetchone()
    assert w.db.execute("SELECT COUNT(*) FROM contact_logs WHERE recipient_id=? AND recipient_kind='organization'",
                        (another,)).fetchone()[0] == 1


def _shift_closing(path, day):
    import closing_view
    import mcs_operations

    now = datetime.fromisoformat(day + "T17:00:00+09:00").timestamp()
    with closing(ledger.Ledger(str(path))) as store, store.db as db:
        db.execute("INSERT INTO patients(project_id,patient_name,fetch_state,history_floor,last_complete_fetch) "
                   "VALUES(11,'合成 花子','complete',-1,?)", (now,))
        db.execute("INSERT INTO messages(message_id,project_id,sender_name,posted_at_ts,first_seen,body_text,"
                   "body_state,content_hash) VALUES(1,11,'合成 看護師',?,?,'合成の連絡','full',?)",
                   (now - 3600, now - 3600, "a" * 64))
        data = closing_view.closing_input(db, day, [11], now=now)
        assert data["message_ids"] == [1]
        error, result = mcs_operations._apply_daily_close_tx(db, {
            "close_date": day, "input_hash": data["input_hash"], "project_ids": [11],
            "actor": "合成 職員", "command_id": "a" * 32}, now)
        assert not error and result["version"] == 1


def _synthetic_shift(w, change_day, publication):
    import homecare_document_lifecycle as lifecycle
    import homecare_keypersons
    import homecare_testkit as kit
    import pharmacy_evidence
    import pharmacy_home_observations as observations
    import pharmacy_prescriptions as rx

    day = "2026-12-23"
    homecare_records.update(w.db, "staff", w.clerk, {"qualifications": ["core.clerk"]},
                            expected_version=1, actor=w.pharmacist, registry=REGISTRY)
    substitute = kit.staff(w.db, w.pharmacist, name="合成 代行", codes=["pharmacy.pharmacist"])["staff_id"]
    outside = kit.staff(w.db, w.pharmacist, name="合成 別担当", codes=["pharmacy.pharmacist"])["staff_id"]
    other = kit.patient(w.db, w.pharmacist, name="合成 花代")["patient_id"]
    homecare_links.link(w.db, other, 12, actor=w.pharmacist)
    another = rx.create(w.db, {"patient_id": other, "issued_on": DAY, "lines": _shift_rows(14)}, actor=outside)
    previous, = w.db.execute("SELECT * FROM pharmacy_prescriptions WHERE patient_id=?", (w.pid,))
    rx.update(w.db, previous["prescription_id"], {"lines": _shift_rows(14), "prep_groups": [], "mixes": []},
              actor=w.pharmacist, expected_version=previous["version"])
    original = register(w)
    key = original["prescription_id"]
    order = dispense(w, original)
    visit, record = record_visit(w)
    doctor = confirm(w, prepare(w, visit, record))
    deliver(w, doctor)
    manager = w.confirm(w.generate(w.open(visit, "caremanager")))
    change_day(day)
    updated = w.post("pharmacy/prescription.update", actor=w.pharmacist, id=key, expected_version=original["version"],
                     values={"lines": _shift_rows(7), "prep_groups": [], "mixes": []})
    initial = _shift_board(w, w.pharmacist, day, {11})
    assert (initial["patients"], initial["total"]) == (1, 3)
    assert {r["id"] for r in initial["items"] if r["kind"] == "document"} == {doctor["document_id"], manager["document_id"]}
    current = w.read("pharmacy/dispensing.order", id=order["order_id"])["record"]
    restarted = w.post("pharmacy/dispensing.step", id=order["order_id"], actor=w.pharmacist, step=current["step"],
                       action="restart", expected_version=current["version"], expected_digest=current["current_digest"])
    w.post("pharmacy/dispensing.step", id=order["order_id"], step="input", action="done", expected_version=restarted["version"])
    assert dispense(w, updated)["ready"]
    family = homecare_keypersons.create(w.db, w.pid, {"name": "合成 家族", "relation": "長女"},
                                       actor=w.pharmacist)["keyperson_id"]
    w.post("contact.record", patient=w.pid, values={
        "purpose": "core.other", "recipient_kind": "keyperson", "recipient_id": family, "channel": "phone",
        "direction": "in", "contacted_at": day + "T08:30", "result": "replied", "memo": "合成の別袋の申告"})
    _shift_targets(w, w.pharmacist, updated, visit, day)
    assert [r["kind"] for r in _shift_board(w, substitute, day, {11})["items"]] == ["document", "document"]
    later = w.post("visit.create", values={"patient_id": w.pid, "staff_id": w.pharmacist, "visit_date": day,
                                           "kind": "pharmacy.home_visit", "start_time": "16:00"})
    _shift_call(w, substitute, other, day, later["visit_id"])
    evidence = list(pharmacy_evidence.rows(w.db, w.pid, "prescriptions", DAY, DAY, (), detail=False))
    assert [p for p, _, _ in evidence] == [(DAY, key, 2), (DAY, key, 1)]
    for pos, version, fields in evidence:
        exact, = pharmacy_evidence.rows(w.db, w.pid, "prescriptions", DAY, DAY, pos, detail=True)
        assert exact == (pos, version, fields) and ("夕食後" if pos[2] == 2 else "朝食後") in fields[0][1]
    with homecare_store.transaction(w.db):
        edit = lifecycle.start_correction_tx(w.db, REGISTRY, doctor["document_id"], "朝の処方の合成訂正",
                                              actor=w.pharmacist, expected_version=doctor["version"], today=day)
    corrected = w.confirm(w.generate(edit))
    assert corrected["confirmed_version"] == 2
    deliver(w, corrected)
    _shift_closing(publication, day)
    final = _shift_board(w, substitute, "2026-12-24", {11})
    assert final["visits"] == 0 and final["patients"] == 1
    callback, document = final["items"]
    assert (callback["kind"], callback["due"], callback["time"], callback["staff_id"]) == ("contact", day, "14:00", substitute)
    assert document["kind"] == "document" and document["id"] == manager["document_id"]
    assert not next(row for row in w.status() if row["document_id"] == manager["document_id"])["provided_on"]
    seen = observations.history(w.db, w.pid)
    assert {(x["source"], x["place_kind"], x["timing"], x["witnessed"], x["ends_on"]) for x in seen} == {
        ("direct", "calendar", "morning", True, day), ("family", "bag", "evening", False, day)}
    assert _shift_board(w, w.pharmacist, "2026-12-24", {11}) == final
    revoked = _shift_board(w, substitute, "2026-12-24", set())
    assert revoked["total"] == revoked["patients"] == revoked["visits"] == 0 and not revoked["items"]
    assert rx.prescription(w.db, another["prescription_id"])["version"] == another["version"]
    return day, outside, initial, final


def test_shift_resumes_original_work_across_roles_and_a_lost_receipt(desk, monkeypatch, tmp_path):
    w = desk
    day, outside, initial, final = _synthetic_shift(w, lambda value: monkeypatch.setattr(
        homecare_visits, "site_today", lambda: value), tmp_path / "shift.db")
    assert initial["total"] == 3 and final["total"] == 2
    with pytest.raises(ValueError, match="pharmacist_required"):
        _shift_board(w, w.clerk, day, {11})
    assert _shift_board(w, outside, day, {12}) == {
        "date": day, "items": [], "visits": 0, "total": 0, "patients": 0, "more": False}
