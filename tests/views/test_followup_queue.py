"""Synthetic contracts for batched metadata reads in followup_queue."""
import json
import sqlite3

import followup_queue
import self_identity
from common_testkit import make_ledger


NOW = 1_780_000_000
SINCE = NOW - 7 * 86400
SELF_ID = 1001
STAFF_ID = 1002
OWN_STATION = 501


def _seed_identity(db):
    self_identity.record_self_profile(db, {
        "sender_id": SELF_ID,
        "name": "合成薬剤師",
        "professions": ["薬剤師"],
        "organizations": ["合成薬局"],
        "stations": [{"id": OWN_STATION, "name": "合成薬局"}],
    })
    self_identity.record_station_staff(db, [
        {"staff_id": SELF_ID, "is_self": True},
        {"staff_id": STAFF_ID, "is_self": False},
    ])


def test_own_unreacted_rows_batches_metadata_reads_and_chunks_over_900(tmp_path):
    led = make_ledger(tmp_path)
    try:
        db = led.db
        with db:
            db.execute("INSERT INTO patients(project_id, patient_name, is_archived) VALUES(1, '合成患者', 0)")
            for mid in range(1, 1051):
                ts = NOW - 3600 + mid
                db.execute(
                    "INSERT INTO messages(message_id, project_id, parent_id, sender_id, posted_at_ts, body_state, reply_count) "
                    "VALUES(?, 1, NULL, ?, ?, 'present', 0)",
                    (mid, SELF_ID, ts),
                )
                if mid == 1049:
                    continue
                if mid == 1050:
                    db.execute(
                        "INSERT INTO message_metadata(message_id, source, content, checked_at, last_error) "
                        "VALUES(?, 'capture', 'not-json', ?, 'bad_json')",
                        (mid, ts + 10),
                    )
                    continue
                reactions = (
                    [{"type": "understood", "count": 2, "self_reacted": True}]
                    if mid == 1048 else []
                )
                content = json.dumps({
                    "reactions": {"value": reactions, "observed_at": ts + 10},
                    "mentions": {"value": [], "observed_at": ts + 10},
                })
                db.execute(
                    "INSERT INTO message_metadata(message_id, source, content, checked_at, last_error) "
                    "VALUES(?, 'capture', ?, ?, NULL)",
                    (mid, content, ts + 10),
                )
        sqls = []
        db.set_trace_callback(sqls.append)
        try:
            res = followup_queue.own_unreacted_rows(db, NOW, lambda _pid: True, SELF_ID)
        finally:
            db.set_trace_callback(None)
        assert len(res["rows"]) == 1047
        assert res["unfetched"] == 1
        assert res["invalid"] == 1
        assert sum("FROM message_metadata" in s for s in sqls) == 2
    finally:
        led.close()


def test_addressed_unanswered_rows_batches_metadata_and_preserves_as_of(tmp_path):
    led = make_ledger(tmp_path)
    try:
        db = led.db
        with db:
            db.execute("INSERT INTO patients(project_id, patient_name, is_archived) VALUES(1, '合成患者', 0)")
            _seed_identity(db)
            posts = [
                # (mid, mentions, reactions, reply_count)
                (10, [{"type": "user", "id": SELF_ID}], [], 0),            # unanswered -> included
                (11, [{"type": "user", "id": SELF_ID}], [], 0),            # self reply before as_of -> excluded
                (12, [{"type": "user", "id": SELF_ID}], [], 0),            # self reply after as_of -> reply_unknown
                (13, [{"type": "station", "id": OWN_STATION}], [], 1),     # reply_count > stored -> reply_unknown
                (14, [{"type": "user", "id": STAFF_ID}],
                 [{"type": "accepted", "count": 1, "self_reacted": True}], 0),  # self reacted -> excluded
                (15, [], [], 0),                                           # not addressed
            ]
            for idx, (mid, mentions, reactions, reply_count) in enumerate(posts):
                ts = SINCE + 1000 + idx * 100
                db.execute(
                    "INSERT INTO messages(message_id, project_id, parent_id, sender_id, posted_at_ts, body_state, reply_count) "
                    "VALUES(?, 1, NULL, 2001, ?, 'present', ?)",
                    (mid, ts, reply_count),
                )
                content = json.dumps({
                    "reactions": {"value": reactions, "observed_at": ts + 10},
                    "mentions": {"value": mentions, "observed_at": ts + 10},
                })
                db.execute(
                    "INSERT INTO message_metadata(message_id, source, content, checked_at, last_error) "
                    "VALUES(?, 'capture', ?, ?, NULL)",
                    (mid, content, ts + 10),
                )
            # Replies: mid 11 replied before NOW; mid 12 replied after NOW
            db.execute(
                "INSERT INTO messages(message_id, project_id, parent_id, sender_id, posted_at_ts, body_state, reply_count) "
                "VALUES(101, 1, 11, ?, ?, 'present', 0)",
                (SELF_ID, SINCE + 2000),
            )
            db.execute(
                "INSERT INTO messages(message_id, project_id, parent_id, sender_id, posted_at_ts, body_state, reply_count) "
                "VALUES(102, 1, 12, ?, ?, 'present', 0)",
                (SELF_ID, NOW + 500),
            )
            # Signal pointing to mid 15
            sig = json.dumps({
                "project_id": 1,
                "state": "open",
                "type": "pharmacist_request_unanswered",
                "evidence": {"message_ids": [15]},
                "detected_at": SINCE + 1600,
            })
            led.artifact_add_tx("signal_v1", sig, project_id=1,
                                meta={"key": "sig-15", "type": "pharmacist_request_unanswered"})
        sqls = []
        db.set_trace_callback(sqls.append)
        try:
            res = followup_queue.addressed_unanswered_rows(db, NOW, lambda _pid: True, SELF_ID, True)
        finally:
            db.set_trace_callback(None)

        by_mid = {r["message_id"]: r for r in res["rows"]}
        assert set(by_mid) == {10, 12, 13, 15}
        assert by_mid[10]["state"] == ("reply_absent", "reaction_absent")
        assert by_mid[10]["addressed_kind"] == "self"
        assert by_mid[12]["state"] == ("reply_absent", "reaction_absent")
        assert by_mid[13]["state"] == ("reply_unknown", "reaction_absent")
        assert by_mid[13]["addressed_kind"] == "station"
        assert by_mid[15]["kind"] == "signal"
        assert by_mid[15]["state"] == ("reply_absent", "reaction_absent")

        # Batch reads: 1 for signals + 1 for mention candidates (no per-post N+1)
        assert sum("FROM message_metadata" in s for s in sqls) == 2
        # self_profile_v1 is queried once by own_station_ids, not re-queried per response_state call
        assert sum("self_profile_v1" in s for s in sqls) == 1
    finally:
        led.close()


def test_response_state_compatible_with_and_without_meta_and_without_table():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript("""
            CREATE TABLE patients(project_id INTEGER PRIMARY KEY, is_archived INTEGER DEFAULT 0);
            CREATE TABLE messages(message_id INTEGER PRIMARY KEY, project_id INTEGER, parent_id INTEGER,
                                  sender_id INTEGER, posted_at_ts REAL, body_state TEXT, reply_count INTEGER);
            INSERT INTO patients VALUES(1, 0);
            INSERT INTO messages VALUES(10, 1, NULL, 2001, 1000, 'present', 0);
        """)
        row = conn.execute("SELECT * FROM messages WHERE message_id=10").fetchone()
        direct = followup_queue.response_state(conn, row, SELF_ID, 2000)
        preloaded = followup_queue._capture_metadata(conn, [10])[10]
        batched = followup_queue.response_state(conn, row, SELF_ID, 2000, meta=preloaded)
        assert direct == batched == (False, None, ("reply_absent", "reaction_missing"))
        assert followup_queue.self_reaction_counts(conn, 0, 2000) == (0, {})
    finally:
        conn.close()


def test_self_reaction_counts_decodes_joined_metadata_without_requery(tmp_path):
    led = make_ledger(tmp_path)
    try:
        db = led.db
        with db:
            db.execute("INSERT INTO patients(project_id, patient_name, is_archived) VALUES(1, '合成患者', 0)")
            for mid, reactions in (
                (1, [{"type": "understood", "count": 1, "self_reacted": True}]),
                (2, [{"type": "accepted", "count": 2, "self_reacted": True},
                     {"type": "understood", "count": 1, "self_reacted": False}]),
                (3, [{"type": "understood", "count": 1, "self_reacted": False}]),
            ):
                ts = SINCE + 1000 + mid * 100
                db.execute(
                    "INSERT INTO messages(message_id, project_id, parent_id, sender_id, posted_at_ts, body_state, reply_count) "
                    "VALUES(?, 1, NULL, 2001, ?, 'present', 0)",
                    (mid, ts),
                )
                content = json.dumps({
                    "reactions": {"value": reactions, "observed_at": ts + 10},
                })
                db.execute(
                    "INSERT INTO message_metadata(message_id, source, content, checked_at, last_error) "
                    "VALUES(?, 'capture', ?, ?, NULL)",
                    (mid, content, ts + 10),
                )
        sqls = []
        db.set_trace_callback(sqls.append)
        try:
            posts, counts = followup_queue.self_reaction_counts(db, SINCE, NOW)
        finally:
            db.set_trace_callback(None)
        assert posts == 2
        assert counts == {"understood": {1}, "accepted": {2}}
        assert sum("FROM message_metadata" in s for s in sqls) == 1
    finally:
        led.close()
