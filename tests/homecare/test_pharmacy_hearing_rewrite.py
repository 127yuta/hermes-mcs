"""報告書の引用を書き換えた後、照合できない根拠だけを確認し直す。"""
import pytest

import homecare_documents
from homecare_store import Conflict, transaction
from test_pharmacy_reuse import BODY, choice, impacts, kit, reports, save


def test_rewrite_needs_review_of_only_the_missing_quote(db, monkeypatch):
    world, args, docs = reports(db, monkeypatch)
    actor, patient, _, _ = args
    left = save(db, choice(db, args, "doctor", end=BODY.index("、"), addition="職員の補足"))
    right = save(db, choice(db, args, "doctor", start=BODY.index("来月")))
    document = world.get(docs[0])
    key = document["document_id"]
    text = "職員の表現で書き直した内容\n職員の補足\n" + BODY[BODY.index("来月"):]
    draft = world.save(document, {"key_message": text})
    assert "evidence_corrected" in draft["problems"]
    with pytest.raises(ValueError, match="evidence_corrected"):
        world.confirm(world.get(draft))
    row, = impacts(db, actor, patient, document=key, version=draft["version"])
    by_id = {item["use_id"]: item for item in row["sources"]}
    assert by_id[left["use_id"]]["rewritten"] and "offset" not in by_id[left["use_id"]]
    assert by_id[right["use_id"]]["offset"] == text.index("来月")
    options = dict(actor=actor, expected_version=draft["version"])
    for values, use in (({}, left), ({"key_message": text}, right)):
        with pytest.raises(Conflict), transaction(db):
            homecare_documents.save_draft_tx(db, kit.REGISTRY, key, values, **options,
                                             removed_hearing_uses=[use["use_id"]])
    with transaction(db):
        fresh = homecare_documents.save_draft_tx(db, kit.REGISTRY, key, {"key_message": text}, **options,
                                                 removed_hearing_uses=[left["use_id"]])
    assert fresh["values"]["key_message"] == text
    assert len(fresh["evidence"]["key_message"]) == 1
    assert world.confirm(world.get(draft))["status"] == "confirmed"


def test_reordered_quote_still_present_cannot_be_released_as_a_rewrite(db, monkeypatch):
    world, args, docs = reports(db, monkeypatch)
    actor, patient, _, _ = args
    use = save(db, choice(db, args, "doctor", end=BODY.index("、")))
    text = "書き直した段落に" + BODY[:BODY.index("、")] + "という言葉が残っている"
    draft = world.save(docs[0], {"key_message": text})
    key = draft["document_id"]
    row, = impacts(db, actor, patient, document=key, version=draft["version"])
    source, = row["sources"]
    assert not source["rewritten"] and "offset" not in source
    with pytest.raises(Conflict), transaction(db):
        homecare_documents.save_draft_tx(db, kit.REGISTRY, key, {"key_message": text}, actor=actor,
                                         expected_version=draft["version"], removed_hearing_uses=[use["use_id"]])
