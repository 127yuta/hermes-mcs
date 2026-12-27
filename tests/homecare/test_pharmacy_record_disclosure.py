"""訪問記録から直接登録した発言の自動転記と、登録前に確定した版の共有。"""
import pytest

import homecare_api
import homecare_document_pipeline as pipeline
import homecare_visits
import pharmacy_report_shorten as shorten
from homecare_document_context import ContextError
from homecare_store import Conflict
from test_pharmacy_hearing_delivery import output_entry, print_checks, write
from test_pharmacy_report_copy import state, submit
from test_pharmacy_reuse import choice, kit, post, read, save, select, session, sources
from test_pharmacy_visit_report import TODAY, world as world

QUOTE = "合成の個人的な希望"
TEXT = "合成の一般事項。" + QUOTE + "は伝えない。合成の相談。"
SAFE = "合成の一般事項。合成の相談。"


def setup_record(w):
    w.setting("core.office.name", "合成 薬局")
    visit = w.visit()
    w.coverage()
    row = w.record(visit, consultation=TEXT)
    return visit, row["record_id"]


def register(w, visit, purpose):
    args = w.pharmacist, w.pid, visit["visit_id"]
    src = next(s for s in sources(w.db, w.pid, visit["visit_id"])["sources"] if s["field"] == "consultation")
    start = TEXT.index(QUOTE)
    fact = select(src, start, start + len(QUOTE), purposes=["record", "profile", "doctor", "care_manager"])
    ident, = post(w.db, *args, facts=[fact])
    wish = write(w, "pharmacy/wish.record", patient=w.pid, expected_version=0,
                 values=dict(response="stated", fact_id=ident, fact_version=1,
                             sharing="selected" if purpose else "internal", purposes=[purpose] if purpose else []))
    return (*args, ident), fact, wish["wish_id"]


def legacy(w, record, relation):
    return write(w, "pharmacy/report.draft", record_id=record, recipient_kind=relation, recipient="合成宛先")


def paper(w, row):
    return homecare_api.read(w.db, "pharmacy/report-document", {"id": str(row["report_id"])}, registry=kit.REGISTRY,
                             allowed=None, actor_context=session(w.pharmacist))["document"]


@pytest.mark.parametrize("purpose", ["doctor", "care_manager", None])
def test_no_initial_statement_even_when_one_recipient_may_receive_it(world, purpose):
    visit, key = setup_record(world)
    db = world.db
    args, _, wish = register(world, visit, purpose)
    inputs, _ = shorten.collect(db, {"id": key})
    assert inputs["consultation"] == SAFE
    assert shorten.PURPOSE.cloud_read(db, world.pid, key) == inputs
    world.setting("pharmacy.report.document_form", False)
    for relation in ("physician", "caremanager"):
        fields = dict(paper(world, legacy(world, key, relation))["fields"])
        assert SAFE in fields.values() and QUOTE not in str(fields)
    world.setting("pharmacy.report.document_form", True)
    drafts = {"doctor": world.generate(world.open(visit)),
              "care_manager": world.generate(world.open(visit, "caremanager"))}
    assert all(doc["values"]["consultation"] == SAFE and not doc["problems"] for doc in drafts.values())
    assert {t["purpose"] for t in read(db, *args)["targets"]} & drafts.keys() == ({purpose} if purpose else set())
    if purpose:
        save(db, choice(db, args, purpose, end=len(QUOTE)))
    docs = {name: world.confirm(world.get(doc)) for name, doc in drafts.items()}
    write(world, "pharmacy/wish.record", patient=world.pid, supersedes=wish, expected_version=wish,
          values=dict(response="withdrawn", reason="合成の撤回"))
    for name, doc in docs.items():
        if name == purpose:
            assert QUOTE in doc["values"]["key_message"]
            with pytest.raises(Conflict, match="evidence_missing"):
                write(world, "document.output", **output_entry(doc))
        else:
            assert QUOTE not in str(write(world, "document.output", **output_entry(doc))["values"])
    assert shorten.collect(db, {"id": key})[0]["consultation"] == SAFE


def test_registration_after_confirmation_blocks_only_restricted_edition(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    visit, key = setup_record(world)
    world.setting("pharmacy.report.document_form", False)
    old = legacy(world, key, "physician")
    frozen = write(world, "pharmacy/report.confirm", id=old["report_id"], expected_version=1)
    draft = legacy(world, key, "physician")
    world.setting("pharmacy.report.document_form", True)
    doctor, manager = (world.confirm(world.generate(world.open(visit, rel))) for rel in ("physician", "caremanager"))
    seen = state(world, doctor)
    assert seen["token"] and QUOTE in str(paper(world, frozen)["fields"])
    args, fact, _ = register(world, visit, "care_manager")
    assert QUOTE in write(world, "document.output", **output_entry(manager))["values"]["consultation"]
    with pytest.raises(Conflict, match="evidence_missing"):
        print_checks(world, f"{manager['document_id']}.1,{doctor['document_id']}.1")
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "document.output-bundle", documents=[output_entry(manager), output_entry(doctor)])
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "document.provided", id=doctor["document_id"], expected_version=doctor["version"],
              confirmed_version=1, values=dict(method="hand", provided_on=TODAY))
    assert not state(world, doctor)["token"]
    with pytest.raises(Conflict):
        submit(world, seen)
    with pytest.raises(Conflict, match="evidence_missing"):
        paper(world, frozen)
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "pharmacy/report.confirm", id=draft["report_id"], expected_version=1)
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "pharmacy/report.provided", id=frozen["report_id"], expected_version=frozen["version"],
              values=dict(provided_method="hand", provided_on=TODAY))
    updated, = post(world.db, *args[:3], facts=[dict(fact, supersedes=args[-1], expected_version=1,
                                                       speaker_name="合成の訂正名", reason="合成の訂正")])
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "document.output", **output_entry(manager))
    post(world.db, *args[:3], op="withdraw", id=updated, expected_version=2, reason="合成の撤回")
    assert shorten.collect(world.db, {"id": key})[0]["consultation"] == SAFE
    assert world.get(doctor)["digest"] == doctor["digest"]
    assert not world.db.execute("SELECT 1 FROM document_provisions").fetchone()
    assert not world.db.execute("SELECT 1 FROM pharmacy_report_copies").fetchone()


def test_no_race_between_generating_and_registering_a_statement(world):
    visit, _ = setup_record(world)
    world.setting("pharmacy.report.document_form", True)
    draft = world.generate(world.open(visit, "caremanager"))
    job = pipeline.begin(world.db, kit.REGISTRY, draft["document_id"], actor=world.pharmacist, today=TODAY)
    register(world, visit, None)
    with pytest.raises(ContextError, match="evidence_missing"):
        pipeline.complete(world.db, kit.REGISTRY, job, actor=world.pharmacist, allowed=None, suggest=False, today=TODAY)
    with pytest.raises(ContextError, match="evidence_missing"):
        world.confirm(world.get(draft))
    assert world.confirm(world.generate(draft))["values"]["consultation"] == SAFE
