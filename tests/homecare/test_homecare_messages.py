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
