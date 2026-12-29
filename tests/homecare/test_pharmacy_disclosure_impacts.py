"""自動転記した欄を発言の登録後に追跡し、手動の引用・提供時の版と区別する。"""
import pytest

import homecare_api
import homecare_visits
import pharmacy_records_reports
import pharmacy_reuse
from homecare_store import Conflict, transaction
from test_pharmacy_hearing_delivery import write
from test_pharmacy_record_disclosure import QUOTE, SAFE, TEXT, legacy, register, setup_record
from test_pharmacy_reuse import impacts, kit, post, session
from test_pharmacy_visit_report import RECORD, TODAY, world as world


def test_restrictions_after_copy_distinguish_two_recipients_and_legacy_report_numbers(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    visit, key = setup_record(world)
    world.setting("pharmacy.report.document_form", False)
    old = legacy(world, key, "physician")
    frozen = write(world, "pharmacy/report.confirm", id=old["report_id"], expected_version=1)
    draft = legacy(world, key, "caremanager")
    world.setting("pharmacy.report.document_form", True)
    doctor, manager = (world.confirm(world.generate(world.open(visit, rel))) for rel in ("physician", "caremanager"))
    write(world, "document.provided", id=doctor["document_id"], expected_version=doctor["version"],
          confirmed_version=1, values=dict(method="hand", provided_on=TODAY))
    args, _, _ = register(world, visit, "care_manager")
    actor, patient, vid, fact = args
    db = world.db

    def destinations():
        rows = impacts(db, actor, patient, visit=vid, version=visit["version"])
        assert len(rows) == 4 and QUOTE not in str(rows)
        for row in rows:
            assert row["automatic"] and row["field"] == "consultation" and row["recipient"]
            source, = row["sources"]
            assert (source["fact_id"], source["source_id"], source["fact_version"]) == (fact, key, 1)
            assert TEXT[source["start"]:source["end"]] == QUOTE and "use_id" not in source
        return rows

    rows = destinations()
    assert all(bool(r["reasons"]) == (r["purpose"] == "doctor") for r in rows)
    assert [(r["document_id"], r["confirmed_version"]) for r in rows if r["provided_on"]] == [(doctor["document_id"], 1)]
    assert {r["report_id"]: r["status"] for r in rows if "report_id" in r} == {
        frozen["report_id"]: "confirmed", draft["report_id"]: "draft"}
    assert not pharmacy_reuse.document_reasons(db, patient, {manager["document_id"]})
    post(db, *args[:3], op="withdraw", id=fact, expected_version=1, reason="合成の撤回")
    assert all(r["reasons"] and r["sources"][0]["restricted"] for r in destinations())
    assert world.get(manager)["digest"] == manager["digest"]
    assert not db.execute("SELECT 1 FROM pharmacy_hearing_uses").fetchone()
    for who, scope, reason in [(world.clerk, None, "not_qualified"), (actor, set(), "project_not_allowed"),
                               (None, None, "auth_required")]:
        with pytest.raises(ValueError, match=reason):
            homecare_api.read(db, "pharmacy/hearing-reuse", dict(patient=patient, visit=vid, version=1, impact="1"),
                              registry=kit.REGISTRY, allowed=scope, actor_context=session(who) if who else None)


def test_automatic_copy_stays_with_delivered_version_when_correction_regenerates_safe_text(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    visit, record = setup_record(world)
    world.setting("pharmacy.report.document_form", True)
    first = world.confirm(world.generate(world.open(visit)))
    key = first["document_id"]
    write(world, "document.provided", id=key, expected_version=first["version"], confirmed_version=1,
          values=dict(method="hand", provided_on=TODAY))
    register(world, visit, None)
    db, actor, patient = world.db, world.pharmacist, world.pid
    draft = write(world, "document.correct", id=key, expected_version=world.get(first)["version"], reason="合成の訂正")
    pending, = impacts(db, actor, patient, document=key, version=draft["version"])
    assert pending["automatic"] and pending["reasons"] and not pending["provided_on"]
    refreshed = world.generate(draft)
    assert refreshed["values"]["consultation"] == SAFE
    assert not impacts(db, actor, patient, document=key, version=refreshed["version"])
    second = world.confirm(refreshed)
    with pytest.raises(Conflict, match="version_conflict"):
        impacts(db, actor, patient, document=key, version=draft["version"], confirmed_version=1)
    assert not impacts(db, actor, patient, document=key, version=second["version"], confirmed_version=2)
    old, = impacts(db, actor, patient, document=key, version=second["version"], confirmed_version=1)
    assert (old["provided_on"], old["latest"], old["confirmed_version"]) == (TODAY, 2, 1)
    assert impacts(db, actor, patient, visit=visit["visit_id"], version=1) == [old]
    assert not pharmacy_reuse.document_reasons(db, patient, {key})
    reason, = pharmacy_reuse.document_reasons(db, patient, {key}, history=True)
    assert reason["confirmed_version"] == 1 and not {"recipient", "value", "sources"} & reason.keys()
    with transaction(db):
        pharmacy_records_reports.correct_tx(db, record, dict(RECORD, consultation="合成の訂正後の文。"),
                                            reason="合成の理由", expected_version=old["sources"][0]["source_version"],
                                            actor=actor)
    assert impacts(db, actor, patient, document=key, version=second["version"], confirmed_version=1) == [old]
    assert not impacts(db, actor, patient, document=key, version=second["version"], confirmed_version=2)
