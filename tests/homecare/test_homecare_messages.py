from __future__ import annotations

import pytest

import homecare_messages

from homecare_testkit import connect, first_staff, patient, staff


@pytest.fixture
def db(tmp_path):
    ledger = connect(tmp_path / "homecare.db")
    yield ledger
    ledger.close()


def _setup(db):
    admin = first_staff(db, name="合成管理者A")["staff_id"]
    author = staff(db, admin, name="合成職員B")["staff_id"]
    pid = patient(db, admin, name="合成患者1")["patient_id"]
    return admin, author, pid


def _create(db, author, pid, body, title=""):
    return homecare_messages.create(db, {"body": body, "title": title, "patient_id": pid}, actor=author)


def _ids(result):
    return {item["message_id"] for item in result["items"]}


def test_search_treats_percent_as_literal(db):
    _, author, pid = _setup(db)
    exact = _create(db, author, pid, "効果が50%でした")["message_id"]
    _create(db, author, pid, "効果が500でした")
    _create(db, author, pid, "別件の連絡です")
    found = _ids(homecare_messages.listing(db, actor=author, query="50%"))
    assert found == {exact}


def test_search_treats_underscore_as_literal(db):
    _, author, pid = _setup(db)
    exact = _create(db, author, pid, "A_B型の確認")["message_id"]
    _create(db, author, pid, "AOB型の確認")
    found = _ids(homecare_messages.listing(db, actor=author, query="A_B"))
    assert found == {exact}


def test_search_percent_alone_matches_only_literal_percent(db):
    _, author, pid = _setup(db)
    exact = _create(db, author, pid, "100%の確認が取れました")["message_id"]
    _create(db, author, pid, "ふつうの連絡")
    found = _ids(homecare_messages.listing(db, actor=author, query="%"))
    assert found == {exact}


def test_search_backslash_is_literal(db):
    _, author, pid = _setup(db)
    exact = _create(db, author, pid, "C:\\note のパス")["message_id"]
    _create(db, author, pid, "ふつうの連絡")
    found = _ids(homecare_messages.listing(db, actor=author, query="C:\\note"))
    assert found == {exact}


def test_search_pages_include_each_thread_once_for_visible_reply_text(db):
    admin, author, pid = _setup(db)
    query = r"確認50%\A_B"
    thread = _create(db, author, pid, "合成の相談")["message_id"]
    for body in ["前の返信"] * 5 + [query, query]:
        homecare_messages.create(db, {"body": body, "parent_id": thread}, actor=admin)
    top = _create(db, author, pid, query)["message_id"]
    unrelated = _create(db, author, pid, "別の相談")["message_id"]
    for body in (r"確認500\A_B", r"確認50%\AXB", "確認50%A_B"):
        homecare_messages.create(db, {"body": body, "parent_id": unrelated}, actor=admin)

    first = homecare_messages.listing(db, actor=author, query=query, limit=1)
    assert _ids(first) == {top} and first["next_before"]
    second = homecare_messages.listing(db, actor=author, query=query, limit=1, before=first["next_before"])
    assert _ids(second) == {thread} and second["next_before"] is None
    assert [reply["body"] for reply in second["items"][0]["replies"]][-2:] == [query, query]


def test_reply_search_excludes_archived_hidden_and_mismatched_replies(db):
    admin, author, pid = _setup(db)
    outsider = staff(db, admin, name="合成職員C")["staff_id"]
    query = "合成の返信"
    private = homecare_messages.create(db, {"channel": "direct", "mentions": [admin], "body": "個別"}, actor=author)
    homecare_messages.create(db, {"parent_id": private["message_id"], "body": query}, actor=admin)
    thread = _create(db, author, pid, "全体")["message_id"]
    archived = homecare_messages.create(db, {"parent_id": thread, "body": query}, actor=author)
    homecare_messages.archive(db, archived["message_id"], actor=author, version=archived["version"])
    broken = homecare_messages.create(db, {"parent_id": thread, "body": query}, actor=author)
    with db:
        db.execute("UPDATE tenant_messages SET project_id=101 WHERE message_id=?", (broken["message_id"],))
    assert _ids(homecare_messages.listing(db, actor=admin, query=query)) == {private["message_id"]}
    assert not homecare_messages.listing(db, actor=outsider, query=query)["items"]
