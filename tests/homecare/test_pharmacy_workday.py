"""合成の患者1人の処方受取から訪問報告・薬歴への写しまでを、画面の操作順でつなぐ。"""
import pytest

import care_search
import drug_catalog
import homecare_api
import homecare_links
import homecare_search
import homecare_store
import homecare_visits
import pharmacy_copy
import pharmacy_drug_search
import pharmacy_search
from rx_testkit import line
from test_pharmacy_visit_report import REGISTRY, VISIT_DAY as DAY, World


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
