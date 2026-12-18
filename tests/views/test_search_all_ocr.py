"""Cross-patient search_all reads OCR attachment text by the kind the pipeline actually writes."""
import json
import sqlite3
from types import SimpleNamespace

import pytest

import attachment_ocr
import local_chat_view


@pytest.fixture
def view():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE patients(project_id INTEGER PRIMARY KEY, patient_name TEXT,
                              is_archived INTEGER DEFAULT 0, fetch_state TEXT);
        CREATE TABLE messages(project_id INTEGER, message_id INTEGER, sender_name TEXT,
                              posted_at TEXT, posted_at_ts INTEGER, body_text TEXT, body_state TEXT);
        CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY, kind TEXT, project_id INTEGER,
                               message_id INTEGER, attachment_id INTEGER, content TEXT);
        INSERT INTO patients VALUES(1, '合成 患者', 0, NULL);
        INSERT INTO messages VALUES(1, 10, '合成 職員', '2026-01-01 10:00', 100, '合成の本文', 'full');
    """)
    yield SimpleNamespace(db=db, meta={"generated_at": "2026-01-01"})
    db.close()


def _add_ocr_artifact(db, text):
    pages = [{"page": 1, "text": text, "text_hash": attachment_ocr._hash(text)}]
    db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?)",
               (7, attachment_ocr.KIND, 1, 10, 11, json.dumps({"pages": pages}, ensure_ascii=False)))
    db.commit()


def test_a_term_written_only_in_an_ocr_attachment_is_found(view):
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ")
    result = local_chat_view.search_all(view, None, "OCRだけの語句")
    assert [hit["source"] for hit in result["items"]] == ["attachment_ocr"]
    hit = result["items"][0]
    assert hit["artifact_id"] == 7 and hit["page"] == 1 and hit["patient_name"] == "合成 患者"


def test_chat_body_hits_are_unaffected(view):
    result = local_chat_view.search_all(view, None, "合成の本文")
    assert [hit["source"] for hit in result["items"]] == ["chat"]


def test_archived_or_forbidden_patients_stay_out(view):
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ")
    view.db.execute("UPDATE patients SET is_archived=1")
    assert local_chat_view.search_all(view, None, "OCRだけの語句")["items"] == []
