"""残薬と提供先の再確認で使う確定版・宛先・日付を、合成の提供履歴から照合する。"""
import homecare_document_delivery as delivery
import homecare_document_lifecycle as lifecycle
import homecare_store
import homecare_visits
import pharmacy_records_reports as reports
import pharmacy_report_delivery
import pharmacy_residual_followup
from test_pharmacy_change_worklist import work
from test_pharmacy_visit_report import REGISTRY, TODAY, VISIT_DAY, drafted, world as world


def _deliver(world, doc, day):
    with homecare_store.transaction(world.db):
        return delivery.provide_tx(world.db, REGISTRY, doc["document_id"], doc["confirmed_version"],
                                   {"method": "hand", "provided_on": day},
                                   expected_version=doc["version"], actor=world.clerk)


def _early(world, doc):
    world.db.execute("INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,"
                     "reverses,actor,created_at) VALUES(?,?,?,?,?,NULL,?,?)",
                     (doc["document_id"], doc["confirmed_version"], "fax", "2026-12-09", "", world.clerk, 1.0))


def test_distinct_receipts_for_one_visit_exclude_other_recipients_and_reversals(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    visit, record, draft = drafted(world)
    key = visit["visit_id"]
    doc = world.confirm(draft)
    _early(world, doc)
    first = _deliver(world, doc, VISIT_DAY)
    second = _deliver(world, doc, TODAY)
    _deliver(world, world.confirm(world.generate(world.open(visit, "caremanager"))), TODAY)
    with homecare_store.transaction(db):
        world.setting("pharmacy.report.document_form", False)
        prior = reports.draft_report_tx(db, REGISTRY, record["record_id"], "physician", recipient="合成先",
                                        actor=world.pharmacist)
        old = reports.confirm_report_tx(db, REGISTRY, prior["report_id"], expected_version=prior["version"],
                                        actor=world.pharmacist)
        reports.record_provided_tx(db, old["report_id"], {"provided_method": "fax", "provided_on": TODAY},
                                   expected_version=old["version"], actor=world.pharmacist)

    def read(day=VISIT_DAY):
        before = db.total_changes
        rx = {"patient_id": world.pid, "issued_on": day}
        result = pharmacy_residual_followup._records(db, rx, [key, key])[key]
        assert db.total_changes == before
        return result

    row = read()
    one, two, legacy = row["provisions"]
    assert row["provision_date_review"]
    assert legacy["report_id"] == old["report_id"] and legacy["document_id"] is None and legacy["provision_id"]
    assert legacy["recipient"] == "合成先"
    assert [one["provision_id"], two["provision_id"]] == [first["provision_id"], second["provision_id"]]
    assert all(p["document_id"] == doc["document_id"] and p["provision_target_date"] == VISIT_DAY
               and p["confirmed_version"] == 1 and p["organization_id"] == world.physician for p in (one, two))
    assert not pharmacy_report_delivery.current_provisions(db, {doc["document_id"]: world.pid + 1})
    with homecare_store.transaction(db):
        delivery.reverse_provision_tx(db, REGISTRY, first["provision_id"], actor=world.clerk)
    assert read()["provisions"] == [two, legacy]


def test_invalid_date_on_corrected_edition_does_not_hide_the_recipient_check(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    doc = world.confirm(drafted(world)[2])
    _deliver(world, doc, TODAY)
    with homecare_store.transaction(world.db):
        correction = lifecycle.start_correction_tx(world.db, REGISTRY, doc["document_id"], "合成の訂正",
                                                    expected_version=doc["version"], actor=world.pharmacist, today=TODAY)
    current = world.confirm(correction)
    _early(world, current)
    item, = work(world.db, world.pharmacist)["items"]
    assert item["id"] == doc["document_id"] and item["edition"] == 2 and item["provision_events"] == 1
    assert item["provided_on"] is None
    _deliver(world, current, VISIT_DAY)
    assert not work(world.db, world.pharmacist)["items"]
