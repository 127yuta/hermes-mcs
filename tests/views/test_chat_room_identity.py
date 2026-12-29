"""Room headings and attachment links share a single identity lookup per uncached room."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

import attachment_ocr
import ledger
import local_chat_view as chat
import mcs_util
import mcs_view
from notify_render import patient_heading


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    root = tmp_path_factory.mktemp("chat-room-identity")
    path = root / "ledger.db"
    with closing(ledger.Ledger(str(path))) as store, store.db as db:
        db.executemany("INSERT INTO patients(project_id,patient_name,station_name,project_type,group_id,"
                       "group_name,is_archived) VALUES(?,?,?,?,?,?,?)", [
            (12345, "合成同名", " 合成施設 ", "medical", None, None, 0),
            (12346, "合成同名", None, "medical", None, None, 1),
            (23456, "非表示", "非表示施設", "group", 7, "合成連絡室", 0),
            (3, "非表示", "非表示施設", "group", None, "無効", 0)])
        for pid in (12345, 23456, 3):
            db.execute("INSERT INTO messages(message_id,project_id,body_state,content_hash) "
                       "VALUES(?,?,'full',?)", (pid, pid, f"{pid:064x}"))
            db.execute("INSERT INTO attachments(message_id,name,state) VALUES(?,'合成.pdf','done')", (pid,))
    return ledger.publish_snapshot(str(path), str(root / "snapshots"))


@pytest.fixture
def view(snapshot):
    chat._CACHE.clear()
    with closing(mcs_view.View(snapshot)) as opened:
        yield opened
    chat._CACHE.clear()


def test_heading_and_group_share_one_read_and_cache_only_display_fields(view):
    expected = {
        12345: ("合成同名（合成施設） #2345", {"group": False, "group_name": ""}),
        23456: ("合成連絡室 #23456", {"group": True, "group_name": "合成連絡室"}),
        3: ("project 3", {"group": True, "group_name": ""}),
        4: ("project 4", {"group": False, "group_name": ""}),
        0: ("", {"group": False, "group_name": ""}),
    }
    for pid, wanted in expected.items():
        assert patient_heading(view.db, pid) == wanted[0]
        statements = []
        view.db.set_trace_callback(statements.append)
        try:
            assert chat._identity(view, pid) == wanted
            assert sum("AS is_group" in sql for sql in statements) == (0 if pid == 0 else 1)
            assert sum("WHERE patient_name=" in sql for sql in statements) == (1 if pid == 12345 else 0)
            statements.clear()
            assert chat._identity(view, pid) == wanted
            assert not statements
        finally:
            view.db.set_trace_callback(None)


def test_legacy_row_wins_only_in_its_generation_and_missing_row_uses_old_columns(view):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE patients(project_id INTEGER PRIMARY KEY,patient_name TEXT,station_name TEXT)")
        db.execute("INSERT INTO patients VALUES(3,'合成患者','合成施設')")
        db.execute("CREATE TABLE patient_list_identity(project_id INTEGER PRIMARY KEY,heading TEXT,"
                   "is_group INTEGER,group_name TEXT)")
        db.execute("INSERT INTO patient_list_identity VALUES(12345,'保存済み',1,'合成旧室')")
        old = SimpleNamespace(db=db, meta={"generation_id": "old"})
        statements = []
        db.set_trace_callback(statements.append)
        assert chat._identity(old, 12345) == ("保存済み", {"group": True, "group_name": "合成旧室"})
        assert not any("FROM patients" in sql for sql in statements)
        assert chat._identity(old, 3) == ("合成患者（合成施設）", {"group": False, "group_name": ""})
        assert sum("AS is_group" in sql for sql in statements) == 1
        assert chat._identity(view, 12345)[0] == "合成同名（合成施設） #2345"
        assert chat._identity(view, 3)[1]["group"] is True


@pytest.mark.parametrize("query", ["AS is_group", "WHERE patient_name="])
def test_interrupted_identity_is_read_again(view, query):
    view.db.set_trace_callback(lambda sql: view.db.interrupt() if query in sql else None)
    try:
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            chat._identity(view, 12345)
    finally:
        view.db.set_trace_callback(None)
    assert chat._identity(view, 12345)[0] == "合成同名（合成施設） #2345"


def test_attachment_uses_actual_room_even_before_listing(view, monkeypatch):
    monkeypatch.setattr(mcs_util, "config_read_state", lambda: ({}, "missing"))
    link = "https://mcs.invalid/projects/medical/12345"
    monkeypatch.setattr(attachment_ocr, "view", lambda *a, **kw: {
        "state": "rejected_by_policy", "original_project_url": link})
    for pid in (23456, 3, 12345):
        item, = chat.read(view, {pid}, "attachments", pid, message_id=pid)["items"]
        if pid == 12345:
            assert item["mcs_url"].endswith("/projects/medical/12345")
            assert item["ocr"]["original_project_url"] == link
        else:
            assert item["mcs_url"] is None and "original_project_url" not in item["ocr"]
