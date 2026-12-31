"""会話の下書きを一度でも入れた訪問記録を、報告の短縮のクラウド経路へ渡さない — 完全合成。"""
import json

import pytest

import homecare_memos
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_cloud_sources as sources
import pharmacy_conversation as conversation
import pharmacy_memo_draft as memo
import pharmacy_records_reports as records
import pharmacy_report_shorten as short


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    actor = kit.first_staff(db)["staff_id"]
    patient = kit.patient(db, actor)["patient_id"]
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
        "kind": "pharmacy.home_visit", "visit_date": "2026-12-10", "status": "done"}, actor=actor)["visit_id"]
    note = homecare_memos.add(db, visit, "合成のメモ。", actor=actor)["memo_id"]
    yield db, actor, patient, {conversation.CODE: visit, memo.CODE: note}, visit
    db.close()


def used(world, purpose, choice):
    """終わった依頼を1つ作り、訪問記録に添える採否を返す。"""
    db, actor, _, targets, _ = world
    homecare_store.audit(db, actor, "inference.request", targets[purpose], None, {"purpose": purpose})
    key = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    homecare_store.audit(db, actor, "inference.result", targets[purpose], None, {"request": key, "state": "done"})
    return {"request": key, "fields": {"guidance": choice}}


def confirmed(world, *saves):
    """下書きを保存のたびの採否つきで作り、確定した記録の番号を返す。"""
    db, actor, patient, _, visit = world
    values = {"guidance": "合成の説明。", "patient_specific": "合成の確認"}
    record = records.create_tx(db, {**values, "visit_id": visit, "patient_id": patient}, actor=actor,
                               inference_request=saves[0])["record_id"]
    for version, request in enumerate(saves[1:], 1):
        records.update_tx(db, record, values, expected_version=version, actor=actor, inference_request=request)
    records.confirm_tx(db, kit.REGISTRY, record, expected_version=len(saves), actor=actor)
    return record


@pytest.mark.parametrize("purposes,choice,allowed", [
    ((), "", True), ((memo.CODE,), "accepted", True), ((conversation.CODE,), "rejected", True),
    ((conversation.CODE,), "accepted", False), ((conversation.CODE,), "edited", False),
    ((memo.CODE, conversation.CODE), "accepted", False),
])
def test_only_a_record_free_of_conversation_text_is_cloud_material(world, purposes, choice, allowed):
    db, _, patient, *_ = world
    with homecare_store.transaction(db):
        record = confirmed(world, [used(world, purpose, choice) for purpose in purposes] or None)
    local, _ = short.collect(db, {"id": record})
    stored = db.execute("SELECT guidance FROM pharmacy_visit_records WHERE record_id=?", (record,)).fetchone()
    assert stored["guidance"] == "合成の説明。"
    if allowed:
        assert local["guidance"] == stored["guidance"]
        assert short.PURPOSE.cloud_read(db, patient, record) == local
    else:
        # 会話の下書きを採用・編集した記録はローカルの短縮候補からも除く。
        assert local == {"guidance": "", "consultation": "", "points": ""}
        with pytest.raises(ValueError, match="invalid_fields"):
            sources.report(db, patient, record)


def test_an_earlier_save_keeps_its_origin_after_later_saves_and_corrections(world):
    db, actor, patient, *_ = world
    with homecare_store.transaction(db):
        record = confirmed(world, [used(world, conversation.CODE, "accepted")], None, [used(world, memo.CODE, "edited")])
        records.correct_tx(db, record, {"guidance": "合成の訂正。", "patient_specific": "合成の確認"}, reason="合成の理由",
                           expected_version=4, actor=actor)
    with pytest.raises(ValueError, match="invalid_fields"):
        sources.report(db, patient, record)


def test_moved_conversation_counts_as_rejected_but_stays_out_of_cloud(world):
    db, _, patient, *_ = world
    with homecare_store.transaction(db):
        entry = used(world, conversation.CODE, "rejected")
        # 保管欄から切り取って指導欄だけに残し、次の保存では依頼番号を送らない。
        entry["fields"] = {"storage": "rejected"}
        record = confirmed(world, [dict(entry, inserted=True)], None)
    events = [json.loads(row[0]) for row in db.execute(
        "SELECT after_json FROM audit_events WHERE kind LIKE 'visit_record.%' AND entity_id=? ORDER BY event_id", (record,))]
    assert events[0]["inference_decisions"] == {conversation.CODE: entry}
    assert events[-1]["inference_requests"] == [entry["request"]]
    assert "合成の説明" not in str(events)
    assert not sources.record_allowed(db, record)
    with pytest.raises(ValueError, match="invalid_fields"):
        sources.report(db, patient, record)
