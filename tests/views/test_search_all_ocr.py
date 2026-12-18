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
                               message_id INTEGER, content TEXT);
        CREATE TABLE attachments(attachment_id INTEGER PRIMARY KEY, message_id INTEGER,
                                 bytes INTEGER, sha256 TEXT, state TEXT);
        INSERT INTO patients VALUES(1, '合成 患者', 0, NULL);
        INSERT INTO messages VALUES(1, 10, '合成 職員', '2026-01-01 10:00', 100, '合成の本文', 'full');
        INSERT INTO attachments VALUES(11, 10, 1000, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'downloaded');
    """)
    yield SimpleNamespace(db=db, meta={"generated_at": "2026-01-01"})
    db.close()


def _artifact_content(text, *, sha256="a" * 64, input_bytes=1000):
    pages = [{"page": 1, "text": text, "text_hash": attachment_ocr._hash(text)}]
    return json.dumps({
        "schema": attachment_ocr.SCHEMA,
        "runtime_contract": attachment_ocr.RUNTIME_CONTRACT,
        "attachment_id": 11,
        "input_sha256": sha256,
        "input_bytes": input_bytes,
        "state": "complete",
        "pages": pages,
    }, ensure_ascii=False)


def _add_ocr_artifact(db, text, artifact_id=7, **currency):
    db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?)",
               (artifact_id, attachment_ocr.KIND, 1, 10, _artifact_content(text, **currency)))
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


def test_a_replaced_attachment_stale_artifact_is_not_searched(view):
    # The attachment was replaced: the stored artifact's input hash no longer matches the
    # attachment the message carries now, so search must not contradict the reader.
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ", artifact_id=7, sha256="b" * 64)
    assert local_chat_view.search_all(view, None, "OCRだけの語句")["items"] == []
    view.db.execute("DELETE FROM artifacts")
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ", artifact_id=8, input_bytes=999)
    assert local_chat_view.search_all(view, None, "OCRだけの語句")["items"] == []
    # The current artifact still searches.
    view.db.execute("DELETE FROM artifacts")
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ", artifact_id=9)
    assert len(local_chat_view.search_all(view, None, "OCRだけの語句")["items"]) == 1


def test_a_term_matching_only_the_json_keys_returns_no_page(view):
    _add_ocr_artifact(view.db, "合成の普通の本文")
    # "pages"/"state"/"schema" hit the artifact JSON keys, never the OCR text itself.
    for term in ("pages", "state", "schema"):
        assert local_chat_view.search_all(view, None, term)["items"] == [], term


def test_excerpt_positions_track_the_display_text_after_folding(view):
    # Folding strips whitespace: the match position in the folded string is not a position in
    # the display string. The excerpt must still contain the term it advertises.
    wide = "a " * 150 + "薬剤"
    excerpt = local_chat_view._excerpt(wide, ["薬剤"])
    assert "薬剤" in excerpt
    long_text = "　".join(["先頭"] * 120) + "薬剤"
    excerpt = local_chat_view._excerpt(long_text, ["薬剤"])
    assert "薬剤" in excerpt
