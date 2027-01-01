"""会議に欠席する人への照会と回答（#797）— 完全合成、一時台帳。"""
import pytest

import homecare_catalog
import homecare_meeting_inquiries as inquiries
import homecare_meetings as meetings
import homecare_store
import homecare_testkit
from homecare_fields import InvalidFields

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    actor, pid = homecare_testkit.staff_and_patient(db)
    with homecare_store.transaction(db):
        meeting = meetings.create_tx(db, REGISTRY, pid,
                                     {"kind": "core.discharge_conference", "meeting_date": "2026-06-10",
                                      "staff_ids": [actor]}, actor=actor)
    return db, actor, pid, meeting["meeting_id"]


def test_partial_answers_and_postponement_keeps_remainder(world):
    """3問中2問だけ回答して会議が延びても、残り1問だけが未回答として出る（受入条件）。"""
    db, actor, pid, meeting_id = world
    one = inquiries.ask(db, meeting_id, {"question": "薬の追加はありますか", "target": "医師"}, actor=actor)
    two = inquiries.ask(db, meeting_id, {"question": "退院日はいつですか"}, actor=actor)
    inquiries.ask(db, meeting_id, {"question": "食事の制限は"}, actor=actor)
    inquiries.answer(db, one["inquiry_id"], {"answer": "追加なし"}, expected_version=1, actor=actor)
    inquiries.answer(db, two["inquiry_id"], {"answer": "6月15日"}, expected_version=1, actor=actor)
    # 会議の延期（日付変更）は問いに触れない
    with homecare_store.transaction(db):
        meetings.update_tx(db, REGISTRY, meeting_id, {"meeting_date": "2026-06-20"}, expected_version=1, actor=actor)
    found = inquiries.of_meeting(db, meeting_id)
    assert found["open_count"] == 1 and found["answered_count"] == 2
    assert found["open"][0]["question"] == "食事の制限は", "残り1問だけ提示"
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 0, "会議は訪問に変換しない"


def test_revised_question_not_closed_by_old_answer(world):
    db, actor, pid, meeting_id = world
    made = inquiries.ask(db, meeting_id, {"question": "元の問い"}, actor=actor)
    iid = made["inquiry_id"]
    inquiries.answer(db, iid, {"answer": "元の問いへの回答"}, expected_version=1, actor=actor)
    assert inquiries.of_meeting(db, meeting_id)["open_count"] == 0
    revised = inquiries.revise(db, iid, {"question": "改訂した問い"}, expected_version=1, actor=actor)
    assert revised["version"] == 2
    found = inquiries.of_meeting(db, meeting_id)
    assert found["open_count"] == 1, "改訂された問いを旧回答で閉じない"
    item = found["items"][0]
    assert item["stale_answers"][0]["body"] == "元の問いへの回答", "旧回答は履歴に残る"
    # 行き違いの回答（旧版の版で回答）は受け付けない
    with pytest.raises(homecare_store.Conflict):
        inquiries.answer(db, iid, {"answer": "遅れた回答"}, expected_version=1, actor=actor)
    inquiries.answer(db, iid, {"answer": "改訂への回答"}, expected_version=2, actor=actor)
    assert inquiries.of_meeting(db, meeting_id)["open_count"] == 0
    events = inquiries.history(db, iid)
    assert [event["kind"] for event in events] == ["asked", "answered", "revised", "answered"], "経過は追記で残る"


def test_validation_and_events_append_only(world):
    db, actor, pid, meeting_id = world
    with pytest.raises(InvalidFields):
        inquiries.ask(db, meeting_id, {"question": ""}, actor=actor)
    with pytest.raises(ValueError):
        inquiries.ask(db, 9999, {"question": "x"}, actor=actor)
    made = inquiries.ask(db, meeting_id, {"question": "問い"}, actor=actor)
    with pytest.raises(InvalidFields):
        inquiries.answer(db, made["inquiry_id"], {"answer": ""}, expected_version=1, actor=actor)
    with pytest.raises(homecare_store.Conflict):
        inquiries.revise(db, made["inquiry_id"], {"question": "改訂"}, expected_version=9, actor=actor)
    with pytest.raises(Exception):
        db.execute("DELETE FROM meeting_inquiry_events")
