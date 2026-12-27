"""同じ相手への確認候補と、通話単位の記録を完全合成の台帳で検証する。"""
from contextlib import closing
import json

import pytest

from contact_topic_testkit import Calls
import homecare_keypersons
import homecare_organizations
from homecare_store import Conflict, transaction
import homecare_testkit as kit


@pytest.fixture
def calls(tmp_path):
    with closing(kit.connect(tmp_path / "topics.db")) as db:
        yield Calls(db)


def test_filter_by_patient_and_current_office_before_paging(calls):
    c = calls
    with transaction(c.db):
        late = c.start(due_date="2026-12-23", due_time="14:00")
        for _ in range(51):
            c.start(recipient=c.another, memo="別機関")
        other = c.start(patient=c.other, memo="同姓の別患者")
        c.start(recipient=c.family, recipient_kind="keyperson", memo="家族用")
        early = c.start(due_date="2026-12-23", due_time="11:00")
        for _ in range(26):
            c.start()
    changes = c.db.total_changes
    first = c.read(allowed={11})
    second = c.read(offset=25, allowed={11}, selected=str(early["thread_id"]))
    rows = first["items"] + second["items"]
    assert len(first["items"]) == 25 and first["more"] and not second["more"]
    assert [row["thread_id"] for row in rows[:2]] == [early["thread_id"], late["thread_id"]]
    assert second["selected"] == [rows[0]]
    assert len({row["thread_id"] for row in rows}) == len(rows) == 28
    assert not any(word in json.dumps(rows, ensure_ascii=False) for word in ("別機関", "同姓の別患者", "家族用"))
    assert rows[-1]["state"] == "undated"
    with pytest.raises(Conflict):
        c.read(thread=other["thread_id"], after=other["contact_id"])
    with pytest.raises(ValueError, match="project_not_allowed"):
        c.read(patient=c.other, allowed={11})
    with pytest.raises(Conflict):
        c.read(recipient_kind="mcs", recipient_id=999)
    assert c.db.total_changes == changes


def test_renamed_or_removed_recipient_is_not_reused(calls):
    c = calls
    original = c.start()
    prior = c.read()
    with transaction(c.db):
        homecare_organizations.update_contact_tx(c.db, c.office, {"name": "新しい担当"}, expected_version=1, actor=c.actor)
    fresh = c.read()
    assert prior["recipient_version"] != fresh["recipient_version"]
    assert c.read(thread=original["thread_id"], after=original["contact_id"])["contact"]["recipient_name"] == original["recipient_name"]
    c.start(recipient=c.family, recipient_kind="keyperson")
    homecare_keypersons.deactivate(c.db, c.family, expected_version=1, actor=c.actor)
    with pytest.raises(Conflict):
        c.read(recipient_kind="keyperson", recipient_id=c.family)


def test_inquiry_and_corresponding_contact_are_one_read_only_topic(calls):
    c = calls
    sent = c.inquiry()
    changes = c.db.total_changes
    item, = c.read()["items"]
    detail = c.read(thread=item["thread_id"], after=item["after"])
    assert detail["contact"]["inquiry_id"] == detail["inquiry"]["inquiry_id"] == sent["inquiry_id"]
    assert detail["inquiry"]["content"] == "合成の提案"
    assert c.db.total_changes == changes
    c.write("pharmacy/inquiry.answer", id=sent["inquiry_id"], expected_version=sent["version"],
            answered_at="2026-12-20T09:45", answer="合成の回答", answer_source="合成医")
    assert c.read()["items"] == []
    with pytest.raises(Conflict):
        c.read(thread=item["thread_id"], after=item["after"])
