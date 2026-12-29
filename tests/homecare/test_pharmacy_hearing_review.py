"""合成の聞き取りを別画面で訂正したとき、採用後の再確認と履歴を区別する。"""
import pytest

import homecare_api
import homecare_memos
import homecare_records
import pharmacy_chart_copy as chart
import pharmacy_records_reports as records
from homecare_store import Conflict, transaction
from test_pharmacy_reuse import BODY, choice, kit, post, save, select, session, sources
from test_pharmacy_visit_report import World


def setup_record(db):
    world = World(db)
    visit = world.visit()
    actor, patient, key = world.pharmacist, world.pid, visit["visit_id"]
    homecare_memos.add(db, key, BODY, actor=actor)
    memo, = sources(db, patient, key)["sources"]
    fact, = post(db, actor, patient, key, facts=[select(memo, 0, len(BODY), purposes=["record", "doctor"])])
    args = actor, patient, key, fact
    record = world.record(visit, confirm=False)
    receipt = save(db, choice(db, args, "record", "consultation", addition="合成の内部加筆"))
    return world, args, record["record_id"], receipt


def withdraw(db, args):
    actor, patient, visit, fact = args
    post(db, actor, patient, visit, op="withdraw", id=fact, expected_version=1, reason="合成の撤回")


def detach(db, op, actor, patient, key, version, values, use_id, **options):
    def send(ids):
        body = dict(actor=actor, patient=patient, id=key, expected_version=version, values=values,
                    removed_hearing_uses=ids, **options)
        return homecare_api.write(db, op, body, registry=kit.REGISTRY, allowed=None,
                                  actor_context=session(actor))["record"]

    with pytest.raises(Conflict):
        send([use_id + 1])
    for invalid in ([use_id, use_id], [True], [float(use_id)], "1"):
        with pytest.raises(homecare_records.InvalidFields):
            send(invalid)
    result = send([use_id])
    with pytest.raises(Conflict):
        send([use_id])
    return result


def test_review_record_again_before_confirmation(db):
    world, args, key, _ = setup_record(db)
    withdraw(db, args)
    with pytest.raises(Conflict), transaction(db):
        records.confirm_tx(db, kit.REGISTRY, key, expected_version=2, actor=world.pharmacist)
    assert chart.state(db, key)["status"] == "draft"


def test_review_after_confirmation_does_not_rewrite_copy_history(db):
    world, args, key, _ = setup_record(db)
    with transaction(db):
        records.confirm_tx(db, kit.REGISTRY, key, expected_version=2, actor=world.pharmacist)
        options = dict(expected_version=3, expected_digest=chart.state(db, key)["digest"], actor=world.pharmacist)
        chart.copy_text_tx(db, key, **options)
        chart.mark_tx(db, key, **options)
    before = chart.state(db, key)
    withdraw(db, args)
    changes = db.total_changes
    for fn in (chart.copy_text_tx, chart.mark_tx):
        with pytest.raises(Conflict), transaction(db):
            fn(db, key, **options)
    assert db.total_changes == changes and chart.state(db, key) == before


def test_only_private_addition_changed_then_only_quote_removed(db):
    import pharmacy_hearing_evidence as evidence
    from test_pharmacy_reuse import read

    world, args, key, use = setup_record(db)
    actor = world.pharmacist
    row = records._record(db, key)
    for version, addition in enumerate(("内部用", "内部用の補足"), 2):
        values = records._snapshot(row) | {"consultation": "合成の相談\n" + BODY + "\n" + addition}
        with transaction(db):
            row = records.update_tx(db, key, values, expected_version=version, actor=actor)
        assert evidence.report_fields(db, key, row)["consultation"] == "合成の相談"
    values = records._snapshot(row) | {"consultation": "合成の相談\n内部用の補足"}
    row = detach(db, "pharmacy/visit-record.update", actor, world.pid, key, 4, values, use["use_id"])
    assert row["consultation"] == values["consultation"]
    assert evidence.report_fields(db, key, row)["consultation"] == "合成の相談"
    assert read(db, *args)["history"][0]["removed"]
    assert save(db, choice(db, args, "record", "consultation"))["use_id"] != use["use_id"]
    with pytest.raises(Conflict):
        save(db, choice(db, args, "record", "consultation"))


def test_correction_preserves_original_print_and_only_keeps_private_addition_in_chart(db):
    import pharmacy_hearing_evidence as evidence

    world, args, key, use = setup_record(db)
    actor = world.pharmacist
    with transaction(db):
        row = records.confirm_tx(db, kit.REGISTRY, key, expected_version=2, actor=actor)
        chart.mark_tx(db, key, actor=actor, expected_version=3, expected_digest=chart.state(db, key)["digest"])
    withdraw(db, args)
    values = records._snapshot(row) | {"consultation": "合成の相談\n合成の内部加筆"}
    corrected = detach(db, "pharmacy/visit-record.correct", actor, world.pid, key, 3, values, use["use_id"],
                       reason="合成の削除")
    with transaction(db):
        state = chart.state(db, key)
        result = chart.copy_text_tx(db, key, actor=actor, expected_version=4, expected_digest=state["digest"])
    assert state["corrected"] and state["mark"]["record_version"] == 3
    assert BODY not in result["text"] and "合成の内部加筆" in result["text"]
    assert evidence.report_fields(db, key, corrected)["consultation"] == "合成の相談"
    assert db.execute("SELECT COUNT(*) FROM pharmacy_visit_record_revisions WHERE record_id=?", (key,)).fetchone()[0] == 1


def test_report_keeps_another_quote_and_addition_across_regeneration(db, monkeypatch):
    import homecare_documents
    from test_pharmacy_reuse import impacts, reports

    world, args, docs = reports(db, monkeypatch)
    actor, patient, _, _ = args
    first = save(db, choice(db, args, "doctor", end=BODY.index("、"), addition="手書きの加筆"))
    second = save(db, choice(db, args, "doctor", start=BODY.index("来月")))
    document = world.get(docs[0])
    key = document["document_id"]
    text = "手書きの加筆\n" + BODY[BODY.index("来月"):]
    options = dict(actor=actor, expected_version=document["version"])
    with pytest.raises(Conflict), transaction(db):
        homecare_documents.save_draft_tx(db, kit.REGISTRY, key, {"key_message": text}, **options,
                                         removed_hearing_uses=[second["use_id"]])
    detach(db, "document.save", actor, patient, key, document["version"], {"key_message": text}, first["use_id"])
    fresh = world.generate(world.get(document))
    assert fresh["values"]["key_message"] == text
    assert len(fresh["evidence"]["key_message"]) == 1
    row, = impacts(db, actor, patient, document=key, version=fresh["version"])
    source, = row["sources"]
    assert source["use_id"] == second["use_id"] and source["offset"] == len("手書きの加筆\n")


def test_duplicate_words_need_the_receipt_of_the_selected_quote(db, monkeypatch):
    import homecare_documents
    from test_pharmacy_reuse import impacts
    from test_pharmacy_visit_report import copying, report_review

    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    monkeypatch.setattr(report_review.pharmacy_drug_search, "config", lambda: {})
    world = World(db)
    world.setting("core.office.name", "合成 薬局")
    world.setting("pharmacy.report.document_form", True)
    visit = world.visit()
    world.coverage()
    actor, patient, key = world.pharmacist, world.pid, visit["visit_id"]
    words = "朝の準備"
    homecare_memos.add(db, key, words + "、" + words, actor=actor)
    memo, = sources(db, patient, key)["sources"]
    facts = post(db, actor, patient, key, facts=[
        select(memo, i, i + len(words), purposes=["record", "doctor"]) for i in (0, len(words) + 1)])
    record = world.record(visit, confirm=False)
    for fact in facts:
        save(db, choice(db, (actor, patient, key, fact), "record", "consultation", end=len(words)))
    with transaction(db):
        records.confirm_tx(db, kit.REGISTRY, record["record_id"], expected_version=3, actor=actor)
    doc = world.generate(world.open(visit))
    left, right = [save(db, choice(db, (actor, patient, key, fact), "doctor", end=len(words))) for fact in facts]
    doc = world.get(doc)
    options = dict(actor=actor, expected_version=doc["version"])
    with pytest.raises(Conflict), transaction(db):
        homecare_documents.save_draft_tx(db, kit.REGISTRY, doc["document_id"], {"key_message": words}, **options)
    withdraw(db, (actor, patient, key, facts[0]))
    with transaction(db):
        fresh = homecare_documents.save_draft_tx(db, kit.REGISTRY, doc["document_id"], {"key_message": words},
                                                 removed_hearing_uses=[left["use_id"]], **options)
    row, = impacts(db, actor, patient, document=doc["document_id"], version=fresh["version"])
    assert not row["reasons"]
    source, = row["sources"]
    assert source["use_id"] == right["use_id"] and source["offset"] == 0


def test_revoking_permission_to_reuse_a_wish_blocks_confirmation(db):
    from wish_testkit import World as WishWorld

    world = WishWorld(db)
    fact = world.hear(BODY, purposes=["record", "profile"])
    wish = world.wish(fact, sharing="internal", purposes=["record"])
    visit = world.read()["items"][0]["visit_id"]
    args = world.actor, world.patient, visit, fact
    key = save(db, choice(db, args, "record", "consultation"))["target_id"]
    values = records._snapshot(records._record(db, key)) | {"patient_specific": "合成の所見"}
    with transaction(db):
        records.update_tx(db, key, values, actor=world.actor, expected_version=1)
    world.wish(None, wish, response="withdrawn")
    with pytest.raises(Conflict), transaction(db):
        records.confirm_tx(db, kit.REGISTRY, key, actor=world.actor, expected_version=2)
