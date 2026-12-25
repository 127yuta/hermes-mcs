"""Synthetic contracts for batched metadata reads in notify_morning_brief."""
import json

import notify_homecare
import notify_morning_brief
from common_testkit import make_ledger


NOW = 1_780_000_000
SINCE = NOW - 86400


def test_snapshot_batches_metadata_reads_and_chunks_over_900(tmp_path, monkeypatch):
    monkeypatch.setattr(notify_homecare, "open_readonly", lambda: (None, "missing"))
    led = make_ledger(tmp_path)
    try:
        db = led.db
        with db:
            db.execute("INSERT INTO patients(project_id, patient_name, is_archived) VALUES(1, '合成患者A', 0)")
            db.execute("INSERT INTO patients(project_id, patient_name, is_archived) VALUES(2, '合成患者B', 1)")
            for mid in range(1, 1051):
                ts = SINCE + 1000 + mid
                db.execute(
                    "INSERT INTO messages(message_id, project_id, parent_id, sender_id, posted_at_ts, first_seen, body_state, body_text, reply_count) "
                    "VALUES(?, 1, NULL, 2001, ?, ?, 'present', '合成投稿', 0)",
                    (mid, ts, ts),
                )
                if mid == 1048:
                    # shadow only -> capture not_fetched
                    content = json.dumps({"reactions": {"value": [], "observed_at": ts + 5}})
                    db.execute(
                        "INSERT INTO message_metadata(message_id, source, content, checked_at, last_error) "
                        "VALUES(?, 'shadow', ?, ?, NULL)",
                        (mid, content, ts + 5),
                    )
                elif mid == 1049:
                    # no capture row -> not_fetched
                    continue
                elif mid == 1050:
                    # invalid capture row -> invalid
                    db.execute(
                        "INSERT INTO message_metadata(message_id, source, content, checked_at, last_error) "
                        "VALUES(?, 'capture', 'not-json', ?, 'bad_json')",
                        (mid, ts + 5),
                    )
                else:
                    content = json.dumps({
                        "reactions": {"value": [], "observed_at": ts + 5},
                        "mentions": {"value": [], "observed_at": ts + 5},
                    })
                    db.execute(
                        "INSERT INTO message_metadata(message_id, source, content, checked_at, last_error) "
                        "VALUES(?, 'capture', ?, ?, NULL)",
                        (mid, content, ts + 5),
                    )
            # Archived room post with no metadata must not count toward stamps
            db.execute(
                "INSERT INTO messages(message_id, project_id, parent_id, sender_id, posted_at_ts, first_seen, body_state, body_text, reply_count) "
                "VALUES(2001, 2, NULL, 2001, ?, ?, 'present', 'アーカイブ投稿', 0)",
                (SINCE + 5000, SINCE + 5000),
            )
        sqls = []
        db.set_trace_callback(sqls.append)
        try:
            snap = notify_morning_brief.snapshot(db, {}, SINCE, NOW)
        finally:
            db.set_trace_callback(None)
        assert snap["new_posts_24h"] == 1051
        assert snap["health"]["stamps"] == {"unfetched": 2, "invalid": 1}
        capture_sqls = [
            s for s in sqls
            if "SELECT message_id,content,checked_at,last_error FROM message_metadata" in s
        ]
        assert len(capture_sqls) == 2
    finally:
        led.close()


def test_snapshot_missing_message_metadata_table_falls_back_to_not_fetched(tmp_path, monkeypatch):
    monkeypatch.setattr(notify_homecare, "open_readonly", lambda: (None, "missing"))
    led = make_ledger(tmp_path)
    try:
        db = led.db
        with db:
            db.execute("DROP TABLE message_metadata")
            db.execute("INSERT INTO patients(project_id, patient_name, is_archived) VALUES(1, '合成患者A', 0)")
            db.execute("INSERT INTO patients(project_id, patient_name, is_archived) VALUES(2, '合成患者B', 1)")
            for mid, pid in ((1, 1), (2, 1), (3, 1), (4, 2)):
                ts = SINCE + 1000 + mid * 10
                db.execute(
                    "INSERT INTO messages(message_id, project_id, parent_id, sender_id, posted_at_ts, first_seen, body_state, body_text, reply_count) "
                    "VALUES(?, ?, NULL, 2001, ?, ?, 'present', '合成投稿', 0)",
                    (mid, pid, ts, ts),
                )
        snap = notify_morning_brief.snapshot(db, {}, SINCE, NOW)
        assert snap["new_posts_24h"] == 4
        assert snap["health"]["stamps"] == {"unfetched": 3, "invalid": 0}
        assert snap["quiet_morning"] is False
    finally:
        led.close()


def test_snapshot_with_only_archived_rows_skips_metadata_batch_query(tmp_path, monkeypatch):
    monkeypatch.setattr(notify_homecare, "open_readonly", lambda: (None, "missing"))
    led = make_ledger(tmp_path)
    try:
        db = led.db
        with db:
            db.execute("INSERT INTO patients(project_id, patient_name, is_archived) VALUES(2, '合成患者B', 1)")
            db.execute(
                "INSERT INTO messages(message_id, project_id, parent_id, sender_id, posted_at_ts, first_seen, body_state, body_text, reply_count) "
                "VALUES(1, 2, NULL, 2001, ?, ?, 'present', 'アーカイブ投稿', 0)",
                (SINCE + 1000, SINCE + 1000),
            )
        sqls = []
        db.set_trace_callback(sqls.append)
        try:
            snap = notify_morning_brief.snapshot(db, {}, SINCE, NOW)
        finally:
            db.set_trace_callback(None)
        assert snap["new_posts_24h"] == 1
        assert snap["health"]["stamps"] == {"unfetched": 0, "invalid": 0}
        assert not any(
            "SELECT message_id,content,checked_at,last_error FROM message_metadata" in s
            for s in sqls
        )
    finally:
        led.close()
