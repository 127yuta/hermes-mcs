"""訪問記録から直接登録した発言の自動転記と、登録前に確定した版の共有。"""
import pytest

import homecare_api
import homecare_memos
import homecare_document_pipeline as pipeline
import homecare_visits
import pharmacy_hearing_evidence as evidence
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


def test_disclosure_impacts_distinguish_sentences_and_replay_the_pinned_edition(world):
    from homecare_store import transaction
    from pharmacy_records_reports import correct_tx

    visit, key = setup_record(world)
    db, patient = world.db, world.pid
    args, _, _ = register(world, visit, "care_manager")

    def impacts(text, relation="caremanager"):
        return evidence.disclosure_impacts(db, key, patient, relation, {"consultation": text}, source_version=2)

    assert not impacts(SAFE)
    item, = impacts(TEXT)
    assert item["fact_id"] == args[-1] and not item["restricted"]
    assert not item["uncertain"] and QUOTE not in str(item)
    assert impacts(TEXT, "physician")[0]["restricted"]
    post(db, *args[:3], op="withdraw", id=args[-1], expected_version=1, reason="合成の撤回")
    src = next(s for s in sources(db, patient, visit["visit_id"])["sources"] if s["field"] == "consultation")
    second, = post(db, *args[:3], facts=[select(src, 0, TEXT.index("。"))])
    assert [r["fact_id"] for r in impacts("合成の一般事項。")] == [second]
    with transaction(db):
        correct_tx(db, key, {"consultation": "訂正後の別の記載。", "patient_specific": "合成の確認結果"},
                   reason="合成の訂正", expected_version=2, actor=world.pharmacist)
    rows = impacts(TEXT)
    assert {r["fact_id"] for r in rows} == {args[-1], second}
    assert len(rows) == 2 and all(r["restricted"] and not r["uncertain"] for r in rows)


def test_record_adoption_cannot_be_reclassified_to_add_another_recipient(world):
    from homecare_store import transaction
    from pharmacy_records_reports import confirm_tx

    visit = world.visit()
    db, actor, patient, key = world.db, world.pharmacist, world.pid, visit["visit_id"]
    world.coverage()
    homecare_memos.add(db, key, QUOTE, actor=actor)
    memo, = sources(db, patient, key)["sources"]
    fact, = post(db, actor, patient, key, facts=[select(memo, 0, len(QUOTE), purposes=["record", "doctor"])])
    before, extra = "合成の別の記載🌱", "合成の内部加筆"
    row = world.record(visit, confirm=False, consultation=before)
    save(db, choice(db, (actor, patient, key, fact), "record", "consultation", end=len(QUOTE), addition=extra))
    with transaction(db):
        confirm_tx(db, kit.REGISTRY, row["record_id"], expected_version=2, actor=actor)
    original = next(s for s in sources(db, patient, key)["sources"] if s["field"] == "consultation")
    start = len(before) + 1
    assert original["body"] == "\n".join((before, QUOTE, extra))
    assert original["reserved"] == [[start, len(original["body"])]]
    for a, b in ((start, start + len(QUOTE)), (0, start + 1), (start + len(QUOTE) + 1, len(original["body"]))):
        copy = select(original, a, b, purposes=["record", "care_manager"])
        with pytest.raises(Conflict, match="version_conflict"):
            post(db, actor, patient, key, facts=[copy])
    separate = select(original, 0, len(before), purposes=["record", "care_manager"])
    with pytest.raises(Conflict, match="version_conflict"):
        post(db, actor, patient, key, facts=[separate, copy])
    assert db.execute("SELECT count(*) FROM pharmacy_hearing_facts").fetchone()[0] == 1
    ident, = post(db, actor, patient, key, facts=[separate])
    assert ident != fact


def test_new_finding_can_replace_a_private_finding_without_releasing_the_previous_one(world):
    from homecare_store import transaction
    from pharmacy_records_reports import correct_tx
    from test_pharmacy_visit_report import RECORD

    visit = world.visit()
    db, actor, patient = world.db, world.pharmacist, world.pid
    world.setting("core.office.name", "合成 薬局")
    world.coverage()
    secret = "合成の私事Ａ。"
    finding = "合成の新しい確認結果。"
    key = world.record(visit, patient_specific=secret)["record_id"]
    doc = world.confirm(world.generate(world.open(visit, "physician")))
    src = next(s for s in sources(db, patient, visit["visit_id"])["sources"] if s["field"] == "patient_specific")
    post(db, actor, patient, visit["visit_id"], facts=[select(src, 0, len(secret), purposes=["record"])])
    manager = world.generate(world.open(visit, "caremanager"))
    assert not manager["values"].get("patient_specific")
    assert manager["missing"] == ["patient_specific"]

    def corrected(version, text):
        with transaction(db):
            return correct_tx(db, key, dict(RECORD, patient_specific=text), expected_version=version,
                              actor=actor, reason="合成の確認結果を訂正")

    corrected(2, finding)
    current = world.confirm(world.generate(world.get(manager)))
    assert current["values"]["patient_specific"] == finding
    assert world.get(doc)["values"]["patient_specific"] == secret
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "document.output", **output_entry(doc))
    for version, text in enumerate((secret + finding, finding + "合成の私事A。", secret + finding + secret,
                                    "合成の私 事Ａは報告しない。" + finding), 3):
        record = corrected(version, text)
        assert evidence.report_fields(db, key, record)["patient_specific"] == finding


def test_memo_placement_keeps_the_classified_sentence_internal_in_every_automatic_copy(world):
    import homecare_store as store
    import pharmacy_memo_draft as memo
    import pharmacy_records_reports as records
    from test_pharmacy_visit_report import RECORD

    world.setting("core.office.name", "合成 薬局")
    visit = world.visit()
    world.coverage()
    db, actor, patient, vid = world.db, world.pharmacist, world.pid, visit["visit_id"]
    row = homecare_memos.add(db, vid, TEXT, actor=actor)
    src, = sources(db, patient, vid)["sources"]
    pos = TEXT.index(QUOTE)
    fact, = post(db, actor, patient, vid, facts=[select(src, pos, pos + len(QUOTE), purposes=["record", "doctor"])])
    answer = {"items": [{"number": n, "fields": ["consultation"]} for n in (1, 2, 3)]}
    parts = memo.accept({"memo": TEXT}, answer)["consultation"]
    placed = "\n".join(s["text"] for s in parts)
    safe = "\n".join(s["text"] for s in parts if QUOTE not in s["text"])
    with store.transaction(db):
        store.audit(db, actor, "inference.request", row["memo_id"], None, {"purpose": memo.CODE})
        ref = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        store.audit(db, actor, "inference.result", row["memo_id"], None, {"request": ref, "state": "done"})
        record = records.create_tx(db, dict(RECORD, patient_id=patient, visit_id=vid, consultation=placed),
                                   actor=actor, inference_request=[{"request": ref, "fields": {"consultation": "accepted"}}])
        key = record["record_id"]
        records.confirm_tx(db, kit.REGISTRY, key, expected_version=1, actor=actor)
    original = next(s for s in sources(db, patient, vid)["sources"] if s["field"] == "consultation")
    start = placed.index(QUOTE)
    assert original["body"] == placed and original["reserved"] == [[start, placed.index("\n", start)]]
    new = select(original, start, start + len(QUOTE), purposes=["record", "care_manager"])
    with pytest.raises(Conflict, match="version_conflict"):
        post(db, actor, patient, vid, facts=[new])
    inputs, _ = shorten.collect(db, {"id": key})
    assert inputs["consultation"] == safe and shorten.PURPOSE.cloud_read(db, patient, key) == inputs
    world.setting("pharmacy.report.document_form", False)
    for relation in ("physician", "caremanager"):
        fields = dict(paper(world, legacy(world, key, relation))["fields"])
        assert safe in fields.values() and QUOTE not in str(fields)
    world.setting("pharmacy.report.document_form", True)
    for relation in ("physician", "caremanager"):
        doc = world.confirm(world.generate(world.open(visit, relation)))
        assert doc["values"]["consultation"] == safe and QUOTE not in str(doc["values"])
    post(db, actor, patient, vid, op="withdraw", id=fact, expected_version=1, reason="合成の撤回")
    homecare_memos.add(db, vid, "合成の別のメモ", actor=actor)
    assert shorten.collect(db, {"id": key})[0] == inputs
    another = world.record(world.visit(day="2026-12-11"), consultation=placed)
    assert shorten.collect(db, {"id": another["record_id"]})[0]["consultation"] == placed


def test_classifying_a_memo_after_delivery_locates_only_its_own_visit_and_frozen_field(world, monkeypatch):
    from homecare_store import transaction
    from pharmacy_records_reports import correct_tx
    from test_pharmacy_reuse import impacts
    from test_pharmacy_visit_report import RECORD

    world.setting("core.office.name", "合成 薬局")
    visit = world.visit()
    world.coverage()
    db, actor, patient, vid = world.db, world.pharmacist, world.pid, visit["visit_id"]
    row = homecare_memos.add(db, vid, TEXT, actor=actor)
    src, = sources(db, patient, vid)["sources"]
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    world.setting("pharmacy.report.document_form", True)
    key = world.record(visit, consultation=TEXT)["record_id"]
    doc = world.confirm(world.generate(world.open(visit, "caremanager")))
    write(world, "document.provided", id=doc["document_id"], expected_version=doc["version"],
          confirmed_version=1, values=dict(method="hand", provided_on=TODAY))
    with transaction(db):
        correct_tx(db, key, dict(RECORD, consultation=SAFE), reason="合成の訂正", expected_version=2, actor=actor)
    pos = TEXT.index(QUOTE)
    fact, = post(db, actor, patient, vid, facts=[select(src, pos, pos + len(QUOTE), purposes=["record"])])
    held, = impacts(db, actor, patient, visit=vid, version=visit["version"])
    assert held["document_id"] == doc["document_id"] and held["provided_on"] == TODAY
    assert held["purpose"] == "care_manager" and held["field"] == "consultation" and held["reasons"]
    origin, = held["sources"]
    assert origin["fact_id"] == fact and origin["source_kind"] == "memo" and origin["source_id"] == row["memo_id"]
    assert origin["field"] == "body" and TEXT[origin["start"]:origin["end"]] == QUOTE and QUOTE not in str(held)
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "document.output", **output_entry(doc))
    assert not evidence.shareable(db, key, patient, "physician", {"consultation_excerpt": QUOTE})
    assert evidence.shareable(db, key, patient, "physician", {"consultation": SAFE})
    assert not db.execute("SELECT 1 FROM pharmacy_hearing_uses").fetchone()


def test_duplicate_sentences_are_not_both_released_as_the_other_copy(world):
    visit = world.visit()
    db, actor, patient, vid = world.db, world.pharmacist, world.pid, visit["visit_id"]
    line = QUOTE + "。"
    key = world.record(visit, consultation=line * 2)["record_id"]
    src = next(s for s in sources(db, patient, vid)["sources"] if s["field"] == "consultation")
    ids = post(db, actor, patient, vid, facts=[select(src, i, i + len(line), purposes=["record"])
                                              for i in (0, len(line))])
    rows = evidence.disclosure_impacts(db, key, patient, "physician", {"consultation": line})
    assert {row["fact_id"] for row in rows} == set(ids)
    assert all(row["restricted"] and row["uncertain"] for row in rows)
    assert not evidence.shareable(db, key, patient, "physician", {"consultation": line})
    assert evidence.shareable(db, key, patient, "physician", {"consultation": ""})


def test_replacing_a_classified_draft_finding_keeps_only_the_new_findings_in_both_reports(world):
    import pharmacy_hearing_origins as origins
    from homecare_store import transaction
    from pharmacy_records_reports import confirm_tx, correct_tx, update_tx
    from test_pharmacy_visit_report import RECORD

    world.setting("core.office.name", "合成 薬局")
    world.setting("pharmacy.report.document_form", True)
    visit = world.visit()
    world.coverage()
    db, actor, patient, vid = world.db, world.pharmacist, world.pid, visit["visit_id"]
    first, second = "合成の私事Ａ", "合成の内情Ｂ"
    original = f"{first}。\n{second}。"
    updated = "合成の新しい確認結果。"
    key = world.record(visit, confirm=False, patient_specific=original)["record_id"]
    src = next(s for s in sources(db, patient, vid)["sources"] if s["field"] == "patient_specific")
    fact, = post(db, actor, patient, vid, facts=[select(src, 0, len(original), purposes=["record"])])
    with transaction(db):
        update_tx(db, key, dict(RECORD, patient_specific=updated), expected_version=1, actor=actor)
        confirm_tx(db, kit.REGISTRY, key, expected_version=2, actor=actor)
    for relation in ("physician", "caremanager"):
        doc = world.generate(world.open(visit, relation))
        assert not doc["missing"] and doc["values"]["patient_specific"] == updated
        world.confirm(doc)
    saved, = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.hearing.save' AND entity_id=?", (fact,))
    assert all(word not in saved[0] for word in (first, second, updated))
    assert not db.execute("SELECT 1 FROM pharmacy_visit_record_revisions WHERE record_id=?", (key,)).fetchone()
    # Older installations have no proof that the original draft wording is gone.
    held, = origins.classified(db, [key])
    legacy_row = dict(held, draft_spans=None)
    match, = origins.protected([legacy_row], {"patient_specific": updated})
    assert match[1:] == ("patient_specific", [[0, len(updated)]], True)
    with transaction(db):
        corrected = correct_tx(db, key, dict(RECORD, patient_specific="合成の内 情B。" + updated + first + "。"),
                               reason="合成の訂正", expected_version=3, actor=actor)
    assert evidence.report_fields(db, key, corrected)["patient_specific"] == updated


def test_later_classification_of_different_words_does_not_block_an_earlier_report(world):
    import homecare_document_review as review
    from homecare_store import transaction
    from pharmacy_records_reports import correct_tx
    from test_pharmacy_reuse import impacts
    from test_pharmacy_visit_report import RECORD

    world.setting("core.office.name", "合成 薬局")
    world.setting("pharmacy.report.document_form", True)
    visit = world.visit()
    world.coverage()
    db, actor, patient, vid = world.db, world.pharmacist, world.pid, visit["visit_id"]
    key = world.record(visit, consultation=SAFE)["record_id"]
    doc = world.confirm(world.generate(world.open(visit, "physician")))
    with transaction(db):
        correct_tx(db, key, dict(RECORD, consultation=QUOTE), reason="合成の訂正", expected_version=2, actor=actor)
    src = next(s for s in sources(db, patient, vid)["sources"] if s["field"] == "consultation")
    post(db, actor, patient, vid, facts=[select(src, 0, len(QUOTE), purposes=["record"])])
    assert not impacts(db, actor, patient, visit=vid, version=visit["version"])
    checks = review.read(db, kit.REGISTRY, doc["document_id"], 1)
    assert {issue["kind"] for issue in checks["issues"]} == {"source_changed"}
    output = write(world, "document.output", **output_entry(doc),
                   expected_check=checks["digest"], checked={"kinds": ["source_changed"]})
    assert output["values"]["consultation"] == SAFE
    assert shorten.collect(db, {"id": key})[0].get("consultation", "") == ""


def test_normalize_only_the_outer_punctuation_of_an_original_selection():
    import pharmacy_hearing_origins as origins

    for text in ("､，合成１．５、２｡", ",合成1.5、2.", "　合成１．５、２！？", "合成1.5、2。"):
        assert origins._quotes({"start": 0, "end": len(text)}, text) == ["合成1.5、2"]
    assert origins._quotes({"start": 2, "end": 3}, "合成｡次の文。") == ["合成"]


@pytest.mark.parametrize("stage", ["draft", "confirmed", "later", "legacy"])
def test_changing_a_halfwidth_stop_to_a_line_break_keeps_both_reports_private(world, stage):
    from unittest.mock import patch

    import homecare_document_review as review
    import pharmacy_hearing_origins as origins
    from homecare_store import transaction
    from pharmacy_records_reports import confirm_tx, correct_tx, update_tx
    from test_pharmacy_reuse import impacts
    from test_pharmacy_visit_report import RECORD

    world.setting("core.office.name", "合成 薬局")
    world.setting("pharmacy.report.document_form", True)
    visit = world.visit()
    world.coverage()
    db, actor, patient, vid = world.db, world.pharmacist, world.pid, visit["visit_id"]
    quote, safe = "合成の内情Ａ｡", "合成の通常連絡。"
    original, changed = quote + safe, quote[:-1] + "\n" + safe
    draft = stage in ("draft", "legacy")
    key = world.record(visit, confirm=not draft, consultation=changed if stage == "later" else original)["record_id"]

    def reports():
        return [world.confirm(world.generate(world.open(visit, rel))) for rel in ("physician", "caremanager")]

    def correct(text):
        with transaction(db):
            correct_tx(db, key, dict(RECORD, consultation=text), expected_version=2, actor=actor, reason="合成の訂正")

    if stage == "later":
        docs = reports()
        correct(original)
    src = next(s for s in sources(db, patient, vid)["sources"] if s["field"] == "consultation")
    fact = select(src, 0, len(quote), purposes=["record"])
    if stage == "legacy":
        old = "合成の内情A。"
        with patch.object(origins, "draft_spans", return_value={"draft_spans": [[len(old), origins.text_digest(old)]]}):
            post(db, actor, patient, vid, facts=[fact])
    else:
        post(db, actor, patient, vid, facts=[fact])
    if stage == "later":
        held = impacts(db, actor, patient, visit=vid, version=visit["version"])
        assert len(held) == 2 and {r["document_id"] for r in held} == {doc["document_id"] for doc in docs}
        for doc in docs:
            with pytest.raises(Conflict, match="evidence_missing"):
                review.read(db, kit.REGISTRY, doc["document_id"], 1)
            with pytest.raises(Conflict, match="evidence_missing"):
                write(world, "document.output", **output_entry(doc))
        return
    if draft:
        with transaction(db):
            update_tx(db, key, dict(RECORD, consultation=changed), expected_version=1, actor=actor)
            confirm_tx(db, kit.REGISTRY, key, expected_version=2, actor=actor)
    else:
        correct(changed)
    expected = "" if stage == "legacy" else safe
    assert shorten.collect(db, {"id": key})[0].get("consultation", "") == expected
    for doc in reports():
        assert doc["values"].get("consultation", "") == expected
        assert doc["values"]["patient_specific"] == RECORD["patient_specific"]
