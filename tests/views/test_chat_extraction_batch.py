"""Synthetic chat pages share one current-body failure lookup."""
import sqlite3

import local_chat_view as chat
from notify_preview import extraction_failed
from notify_render import summary_empty_state


def test_page_failures_match_notification_priority(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE messages(message_id INTEGER PRIMARY KEY, content_hash TEXT);
        CREATE TABLE artifacts(message_id INTEGER, kind TEXT, meta TEXT);
        INSERT INTO messages VALUES (1,'a'),(2,'a'),(3,'a'),(4,'a'),(5,NULL),(6,'a'),(7,'a');
        INSERT INTO artifacts VALUES
          (1,'extract_llm','{"error":1,"attempts":5,"hash":"a"}'),
          (2,'extract_llm','{"error":1,"attempts":4,"hash":"a"}'),
          (3,'extract_llm','{"error":1,"attempts":7,"hash":"old"}'),
          (4,'extract_llm','bad'),
          (5,'extract_llm','{"error":1,"attempts":6}'),
          (6,'extract_llm','{"error":0,"attempts":6,"hash":"a"}'),
          (7,'extract_llm','{"error":1,"attempts":6,"hash":"a"}');
    """)
    reads = chat._PageReads.__new__(chat._PageReads)
    reads._db = db
    reads._progress_ids = [5, 3, 1, 4, 2, 6, 8]
    reads._cfg = (None,)
    progress = {1: {"state": "attention"}, 2: {"state": "attention"},
                3: {"state": "attention", "attention_reason": "completeness_unconfirmed"}}
    monkeypatch.setattr(reads, "progress_state", progress.get)
    expected = [summary_empty_state(db, mid, progress.get(mid)) for mid in reads._progress_ids]
    assert expected == ["failed", "completeness", "failed", "pending", "attention", "pending", "pending"]
    assert extraction_failed(db, 7)
    queries = []
    db.set_trace_callback(queries.append)
    assert chat._summary_state(1, reads) == "unknown"
    assert not queries
    reads._cfg = ({},)
    assert [chat._summary_state(mid, reads) for mid in reads._progress_ids] == expected
    assert reads.failures == {1, 5}
    assert len(queries) == 1
    db.close()
