"""Synthetic regressions for extraction snapshots, evidence and input budgets."""
import extract_llm_errors
import extract_llm_resident
import extract_llm_runner
import extract_validation

from contextlib import closing
from functools import partial
import json
import os
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import extract
import extract_bench
import extract_llm
import inference_version
import mcs_queries
import rollup
import structured_view
from semantic_projection import PROJECTION_VERSION
from extract_testkit import _hash, _message
from common_testkit import ledger_fixture, make_ledger


db = ledger_fixture(name="db", patients=(1,))


@pytest.mark.parametrize("change", ["revived", "succeeded", "deleted", "edited_body", "deleted_body",
                                    "snippet", "empty"])
def test_revive_counts_only_unchanged_error_snapshots(db, change):
    now = time.time()
    db.save_messages([_message(mid=1), _message(mid=2)])
    for mid in (1, 2):
        extract_llm._fail(db, {"project_id": 1, "message_id": mid,
                              "content_hash": _hash(db, mid)}, 4)
    with db.db:
        db.db.execute("UPDATE artifacts SET created_at=? WHERE kind='extract_llm'",
                      (now - extract_llm.REVIVE_COOLDOWN_S - 1,))
    aid, original = db.db.execute(
        "SELECT artifact_id,meta FROM artifacts WHERE message_id=1").fetchone()
    replacement = json.loads(original)
    replacement.update(attempts=4, auto_retry=2, next_try=now + 100)
    if change == "succeeded":
        replacement.update(error=False, attempts=0)
    replacement_json = json.dumps(replacement)
    crossed = []
    synthetic_path = db.db.execute("PRAGMA database_list").fetchone()[2]
    with sqlite3.connect(synthetic_path) as other:
        def cross_snapshot(sql):
            if not crossed and sql.startswith("UPDATE artifacts SET meta="):
                crossed.append(True)
                if change == "deleted":
                    other.execute("DELETE FROM artifacts WHERE artifact_id=?", (aid,))
                elif change == "edited_body":
                    other.execute("UPDATE messages SET content_hash='edited' WHERE message_id=1")
                elif change in {"deleted_body", "snippet"}:
                    other.execute("UPDATE messages SET body_state=? WHERE message_id=1",
                                  ("snippet" if change == "snippet" else "deleted",))
                elif change == "empty":
                    other.execute("UPDATE messages SET body_text='' WHERE message_id=1")
                else:
                    other.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?",
                                  (replacement_json, aid))
                other.commit()

        db.db.set_trace_callback(cross_snapshot)
        try:
            result = extract_llm.revive_failed(db, now)
        finally:
            db.db.set_trace_callback(None)
    assert crossed == [True]
    assert result == {"revived": 1, "skipped_cap": 0}
    row = db.db.execute("SELECT meta FROM artifacts WHERE artifact_id=?", (aid,)).fetchone()
    expected = original if change in {"edited_body", "deleted_body", "snippet", "empty"} else replacement_json
    assert row is None if change == "deleted" else row[0] == expected
    second = json.loads(db.db.execute(
        "SELECT meta FROM artifacts WHERE message_id=2").fetchone()[0])
    assert second["attempts"] == 4 and second["auto_retry"] == 1


def _revival_seed(db, mid, *, copies=1, **overrides):
    meta = {inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
            "extract_version": extract_llm.EXTRACT_VERSION, "hash": _hash(db, mid),
            "attempts": 5, "error": True, **overrides}
    with db.db:
        db.db.executemany(
            "INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
            "VALUES ('extract_llm',1,?,'{}',?,0)", [(mid, json.dumps(meta))] * copies)


def _worker_retries(db, now):
    sql = extract_llm._selection_sql(db.db, "DESC", "")
    return {r["message_id"]: r["attempts"] for r in db.db.execute(sql, (None, 1, 0, now, now, 30))}


def test_revival_requires_the_same_complete_nonempty_body_as_the_worker(db):
    bodies = [("snippet", "partial"), ("full", ""), ("full", None), (None, "legacy"), (None, ""),
              ("unknown", "partial"), ("full", "complete")]
    db.save_messages([_message(mid=i) for i in range(1, len(bodies) + 1)])
    for mid in range(1, len(bodies) + 1):
        _revival_seed(db, mid)
    with db.db:
        db.db.executemany("UPDATE messages SET body_state=?,body_text=? WHERE message_id=?",
                          [(state, text, i) for i, (state, text) in enumerate(bodies, 1)])
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    assert extract_llm.revive_failed(db, now) == {"revived": 2, "skipped_cap": 0}
    assert _worker_retries(db, now) == {4: 4, 7: 4}
    assert db.db.execute("SELECT COUNT(*) FROM artifacts WHERE json_extract(meta,'$.attempts')=5").fetchone()[0] == 5
    with db.db:
        db.db.execute("UPDATE messages SET body_state='full',body_text='available'")
    assert extract_llm.revive_failed(db, now)["revived"] == 5
    assert extract_llm.revive_failed(db, now)["revived"] == 0


@pytest.mark.parametrize("fault", ["meta", "content", "model", "poison", "cap", "negative", "deferred", "overflow"])
def test_revival_does_not_count_a_blocked_body_or_stop_its_sibling(db, fault):
    db.save_messages([_message(mid=1), _message(mid=2)])
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    _revival_seed(db, 1, copies=257 if fault == "overflow" else 1)
    with db.db:
        if fault == "meta":
            db.db.execute("UPDATE artifacts SET meta=CAST(substr(meta,1,length(meta)-1) "
                          """|| ',"unused":"' || x'ff' || '"}' AS TEXT)""")
            assert db.db.execute("SELECT json_valid(meta) FROM artifacts").fetchone()[0]
        elif fault in {"content", "model"}:
            db.db.execute(f"UPDATE artifacts SET {fault}=CAST(x'ff' AS TEXT)")
        elif fault == "poison":
            db.db.execute("UPDATE artifacts SET meta=substr(meta,1,length(meta)-1) || ?",
                          (',"unused":' + '9' * 5000 + '}',))
        elif fault in {"cap", "negative"}:
            db.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.auto_retry',?)",
                          (extract_llm.REVIVE_PER_INPUT if fault == "cap" else -1,))
        elif fault == "deferred":
            db.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.attempts',2,'$.next_try',?)", (now + 1,))
    _revival_seed(db, 1)
    _revival_seed(db, 2)
    snapshot = ("SELECT artifact_id,CAST(meta AS BLOB),CAST(content AS BLOB),CAST(model AS BLOB) "
                "FROM artifacts WHERE message_id=1 ORDER BY artifact_id")
    before = db.db.execute(snapshot).fetchall()
    assert extract_llm.revive_failed(db, now)["revived"] == 1
    assert _worker_retries(db, now) == {2: 4}
    assert db.db.execute(snapshot).fetchall() == before
    assert not db.db.in_transaction


@pytest.mark.parametrize("legacy_spent,current_spent,copies", [(5, 0, 1), (0, 5, 1), (0, 0, 40)])
def test_revival_keeps_hashless_budget_separate_from_current_body(db, legacy_spent, current_spent, copies):
    db.save_messages([_message(mid=1)])
    _revival_seed(db, 1, copies=copies, auto_retry=legacy_spent)
    with db.db:
        db.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.hash') WHERE kind='extract_llm'")
    query = "SELECT meta FROM artifacts WHERE kind='extract_llm' ORDER BY artifact_id"
    legacy = db.db.execute(query).fetchall()
    _revival_seed(db, 1, auto_retry=current_spent)
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    capped = current_spent == extract_llm.REVIVE_PER_INPUT
    assert extract_llm.revive_failed(db, now) == {"revived": int(not capped), "skipped_cap": int(capped)}
    rows = db.db.execute(query).fetchall()
    assert rows[:-1] == legacy
    assert json.loads(rows[-1][0])["auto_retry"] == (current_spent if capped else current_spent + 1)
    assert _worker_retries(db, now).get(1) == (None if capped else 4)


@pytest.mark.parametrize("other", ["same", "hashless", "waiting_cap"])
def test_mixed_capped_histories_leave_room_for_a_later_post(db, other):
    count = extract_llm.REVIVE_MAX * 4
    db.save_messages([_message(mid=i) for i in range(1, count + 2)])
    uncapped, capped = [], []
    for mid in range(1, count + 1):
        meta = {inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
                "extract_version": extract_llm.EXTRACT_VERSION, "hash": _hash(db, mid),
                "attempts": 5, "error": True}
        capped.append((mid, json.dumps(dict(meta, auto_retry=extract_llm.REVIVE_PER_INPUT,
                                            attempts=4 if other == "waiting_cap" else 5))))
        if other == "hashless":
            del meta["hash"]
        uncapped.append((mid, json.dumps(meta)))
    # All 120 apparently eligible rows precede the sibling recording the actual cap.
    with db.db:
        db.db.executemany(
            "INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
            "VALUES ('extract_llm',1,?,'{}',?,0)", uncapped + capped)
    _revival_seed(db, count + 1)
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    assert extract_llm.revive_failed(db, now) == {
        "revived": 1, "skipped_cap": count * (2 if other == "same" else 1)}
    assert _worker_retries(db, now).get(count + 1) == 4
    assert [tuple(r) for r in db.db.execute(
        "SELECT message_id,meta FROM artifacts WHERE message_id<=? ORDER BY artifact_id",
        (count,))] == uncapped + capped


@pytest.mark.parametrize("legacy,waiting,expected", [(True, True, [0, 0]), (True, False, [0, 1]),
                                                      (False, False, [1, 1])])
def test_skipped_cap_counts_only_the_preferred_body_on_this_page(db, monkeypatch, legacy, waiting, expected):
    monkeypatch.setattr(extract_llm_errors, "_revival_window",
                        partial(extract_llm_errors._revival_window, limit=1))
    db.save_messages([_message(mid=1)])
    _revival_seed(db, 1, auto_retry=extract_llm.REVIVE_PER_INPUT if waiting else 0)
    if legacy:
        with db.db:
            db.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.hash') WHERE kind='extract_llm'")
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    if waiting:
        _revival_seed(db, 1, attempts=4, auto_retry=0, next_try=now + 60)
    else:
        _revival_seed(db, 1, auto_retry=extract_llm.REVIVE_PER_INPUT)
    before = db.db.execute("SELECT * FROM artifacts ORDER BY artifact_id").fetchall()
    for skipped in expected:
        assert extract_llm.revive_failed(db, now) == {"revived": 0, "skipped_cap": skipped}
    assert db.db.execute("SELECT * FROM artifacts ORDER BY artifact_id").fetchall() == before


@pytest.mark.parametrize("field", ["content", "model", "meta"])
def test_unwritable_prefix_leaves_a_slot_for_the_first_recoverable_post(db, field):
    count = extract_llm.REVIVE_MAX * 4
    db.save_messages([_message(mid=i) for i in range(1, count + 2)])
    with db.db:
        db.db.execute(
            "INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
            "SELECT 'extract_llm',1,message_id,'{}',json_object(?,?,'extract_version',?,"
            "'hash',content_hash,'attempts',5,'error',1),0 FROM messages WHERE message_id<=?",
            (inference_version.VERSION_KEY, inference_version.CURRENT_VERSION, extract_llm.EXTRACT_VERSION, count))
        if field == "meta":
            # Valid JSON that cannot be encoded in the planned UTF-8 update.
            db.db.execute("UPDATE artifacts SET meta=substr(meta,1,length(meta)-1) || ?",
                          (r',"note":"\ud800"}',))
        else:
            db.db.execute(f"UPDATE artifacts SET {field}=CAST(x'ff' AS TEXT)")
    _revival_seed(db, count + 1)
    query = ("SELECT artifact_id,CAST(content AS BLOB),CAST(model AS BLOB),CAST(meta AS BLOB) "
             "FROM artifacts WHERE message_id<=? ORDER BY artifact_id")
    original = db.db.execute(query, (count,)).fetchall()
    assert len(original) == count
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    assert extract_llm.revive_failed(db, now) == {"revived": 1, "skipped_cap": 0}
    assert _worker_retries(db, now).get(count + 1) == 4
    assert extract_llm.revive_failed(db, now)["revived"] == 0
    assert db.db.execute(query, (count,)).fetchall() == original


@pytest.mark.parametrize("age,delay", [(1800, -1), (21599, -1), (21600, 60)])
def test_waiting_siblings_leave_space_for_the_first_due_post(db, age, delay):
    count = extract_llm.REVIVE_MAX * 4
    now = extract_llm.REVIVE_COOLDOWN_S + 100
    db.save_messages([_message(mid=i) for i in range(1, count + 2)])
    with db.db:
        db.db.execute(
            "INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
            "SELECT 'extract_llm',1,message_id,'{}',json_object(?,?,'extract_version',?,"
            "'hash',content_hash,'attempts',5,'error',1),0 FROM messages WHERE message_id<=?",
            (inference_version.VERSION_KEY, inference_version.CURRENT_VERSION, extract_llm.EXTRACT_VERSION, count))
        db.db.execute(
            "INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
            "SELECT kind,project_id,message_id,content,json_set(meta,'$.attempts',4,'$.next_try',?),? "
            "FROM artifacts WHERE kind='extract_llm'", (now + delay, now - age))
    _revival_seed(db, count + 1)
    statements = []
    db.db.set_trace_callback(statements.append)
    try:
        assert extract_llm.revive_failed(db, now) == {"revived": 1, "skipped_cap": 0}
    finally:
        db.db.set_trace_callback(None)
    assert "ROLLBACK" not in statements
    assert _worker_retries(db, now).get(count + 1) == 4
    assert db.db.execute("SELECT COUNT(*) FROM artifacts WHERE message_id<=? "
                         "AND json_type(meta,'$.auto_retry') IS NOT NULL", (count,)).fetchone()[0] == 0


@pytest.mark.parametrize("first,last", [(5, 0), (0, 5), (5, 5)])
def test_duplicate_retry_keys_cannot_prove_a_cap(db, first, last):
    db.save_messages([_message(mid=1)])
    _revival_seed(db, 1, auto_retry=first)
    with db.db:
        db.db.execute("UPDATE artifacts SET meta=substr(meta,1,length(meta)-1) || ?",
                      (',"auto_retry":' + str(last) + '}',))
    original = db.db.execute("SELECT meta FROM artifacts").fetchall()
    assert extract_llm.revive_failed(db, extract_llm.REVIVE_COOLDOWN_S + 1) == {"revived": 0, "skipped_cap": 0}
    assert db.db.execute("SELECT meta FROM artifacts").fetchall() == original


@pytest.mark.parametrize("age,delay,expected", [(1800, -1, 0), (21600, -1, 1), (21601, 60, 0)])
def test_revival_rechecks_waits_when_a_failure_arrives_after_selection(db, monkeypatch, age, delay, expected):
    now = extract_llm.REVIVE_COOLDOWN_S + 100
    db.save_messages([_message(mid=1)])
    _revival_seed(db, 1)
    snapshot = extract_llm_errors._revival_snapshot

    def after_scan(*args):
        if db.db.in_transaction:
            return snapshot(*args)
        monkeypatch.setattr(extract_llm_errors, "_revival_snapshot", snapshot)
        _revival_seed(db, 1, attempts=4, next_try=now + delay)
        with db.db:
            db.db.execute("UPDATE artifacts SET created_at=? WHERE json_extract(meta,'$.attempts')=4",
                          (now - age,))
        return snapshot(*args)

    monkeypatch.setattr(extract_llm_errors, "_revival_snapshot", after_scan)
    assert extract_llm.revive_failed(db, now)["revived"] == expected
    assert _worker_retries(db, now).get(1) == (4 if expected else None)


def test_revival_processes_earliest_multirow_body_before_smaller_histories(db):
    db.save_messages([_message(mid=i) for i in (1, 2, 3)])
    _revival_seed(db, 1, copies=18)
    _revival_seed(db, 2, copies=17)
    _revival_seed(db, 3)
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    assert extract_llm.revive_failed(db, now)["revived"] == 19
    assert _worker_retries(db, now) == {1: 4, 3: 4}
    assert extract_llm.revive_failed(db, now)["revived"] == 17


@pytest.mark.parametrize("grow", [False, True])
def test_revival_estimate_only_defers_and_never_overrides_the_write_limit(db, monkeypatch, grow):
    db.save_messages([_message(mid=i) for i in (1, 2, 3)])
    _revival_seed(db, 1, copies=18)
    _revival_seed(db, 2, copies=17)
    _revival_seed(db, 3, copies=12)
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    snapshot = extract_llm_errors._revival_snapshot
    reads = []

    def observe(con, mid, *args):
        if not con.in_transaction:
            reads.append(mid)
            if grow and mid == 3 and reads.count(mid) == 1:
                _revival_seed(db, 3)
        return snapshot(con, mid, *args)

    monkeypatch.setattr(extract_llm_errors, "_revival_snapshot", observe)
    assert extract_llm.revive_failed(db, now)["revived"] == (18 if grow else 30)
    assert reads == [1, 3]  # the 17-row body cannot fit the remaining 12 slots
    assert extract_llm.revive_failed(db, now)["revived"] == (30 if grow else 17)
    assert _worker_retries(db, now) == {1: 4, 2: 4, 3: 4}


@pytest.mark.parametrize("phase", ["scan", "write", "verify", "cursor"])
def test_revival_deadline_preserves_unfinished_work_and_borrowed_connection(db, monkeypatch, phase):
    db.save_messages([_message(mid=i) for i in (1, 2, 3)])
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    _revival_seed(db, 1, copies=2)
    _revival_seed(db, 2)
    _revival_seed(db, 3)
    clock = SimpleNamespace(value=0.0)
    window = extract_llm_errors._revival_window
    monkeypatch.setattr(extract_llm_errors, "time", SimpleNamespace(monotonic=lambda: clock.value))
    if phase == "cursor":
        monkeypatch.setattr(extract_llm_errors, "_revival_window",
                            partial(extract_llm_errors._revival_window, limit=2))
    starts, elapsed = {
        "scan": ("SELECT artifact_id,project_id,CASE WHEN typeof(created_at)", 1.1),
        "write": ("UPDATE artifacts SET meta=", 1.9),
        "verify": ("SELECT 1 FROM messages m WHERE m.message_id=", 1.9),
        "cursor": ("INSERT OR IGNORE INTO fetch_jobs", 2.1),
    }[phase]

    def slow_sql(sql):
        if sql.startswith(starts):
            clock.value = elapsed

    calls = []

    def progress():
        calls.append(1)
        return 0

    with db.db:
        db.db.execute("UPDATE artifacts SET model='pending'")
        assert extract_llm.revive_failed(db, now)["revived"] == 0 and db.db.in_transaction
        db.db.rollback()
    wait = db.db.execute("PRAGMA busy_timeout").fetchone()[0]
    db.db.set_progress_handler(progress, 10)
    db.db.set_trace_callback(slow_sql)
    try:
        first = extract_llm.revive_failed(db, now)["revived"]
        assert clock.value == elapsed and first == (2 if phase == "cursor" else 0)
        assert not db.db.in_transaction and db.db.execute("PRAGMA busy_timeout").fetchone()[0] == wait
        calls.clear()
        assert db.db.execute("SELECT COUNT(model) FROM artifacts").fetchone()[0] == 0 and calls
    finally:
        db.db.set_trace_callback(None)
        db.db.set_progress_handler(None, 0)
    checkpoint = db.db.execute("SELECT payload FROM fetch_jobs WHERE kind='extract_retry_scan'").fetchone()
    if phase == "cursor":
        assert checkpoint is None
    elif phase == "scan":
        assert json.loads(checkpoint[0])["cursor"] == 0
    else:
        first_id = db.db.execute("SELECT MIN(artifact_id) FROM artifacts WHERE kind='extract_llm'").fetchone()[0]
        assert json.loads(checkpoint[0])["cursor"] == first_id - 1
    monkeypatch.setattr(extract_llm_errors, "_revival_window", window)
    monkeypatch.setattr(extract_llm_errors, "time", time)
    assert extract_llm.revive_failed(db, now)["revived"] == 4 - first
    assert [row[0] for row in db.db.execute("SELECT json_extract(meta,'$.auto_retry') FROM artifacts")] == [1] * 4


@pytest.mark.parametrize("first,later,sparse", [(0.50, 0.80, False), (0.50, 1.55, False),
                                                  (0.30, 1.30, False), (0.40, 1.40, True)])
def test_revival_reserves_time_for_a_body_that_fits_alone(db, monkeypatch, first, later, sparse):
    db.save_messages([_message(mid=i) for i in (1, 2, 3)])
    if sparse:
        _revival_seed(db, 1, attempts=4)
    _revival_seed(db, 2, copies=2)
    _revival_seed(db, 3)
    if sparse:
        with db.db:
            db.db.execute("UPDATE artifacts SET artifact_id=artifact_id*10+1000")
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    clock = SimpleNamespace(value=0.0)
    snapshot = extract_llm_errors._revival_snapshot
    other = "SELECT meta FROM artifacts WHERE message_id<>2 ORDER BY artifact_id"
    before = db.db.execute(other).fetchall()

    def delayed(con, mid, *args):
        rows = snapshot(con, mid, *args)
        clock.value += first if mid == 2 else later
        return rows

    monkeypatch.setattr(extract_llm_errors, "time", SimpleNamespace(monotonic=lambda: clock.value))
    monkeypatch.setattr(extract_llm_errors, "_revival_snapshot", delayed)
    results = []
    for _ in range(3):
        clock.value = 0
        results.append(extract_llm.revive_failed(db, now)["revived"])
        assert clock.value < 2 and not db.db.in_transaction
    assert sorted(results) == [0, 0, 2]
    assert db.db.execute(other).fetchall() == before
    assert _worker_retries(db, now).get(2) == 4


@pytest.mark.parametrize("limit,expected", [(1, 1), (4, 4), (32768, 30)])
def test_resumed_revival_shares_the_scan_and_write_allowances(db, monkeypatch, limit, expected):
    db.save_messages([_message(mid=i) for i in range(1, 123)])
    for mid in range(1, 123):
        _revival_seed(db, mid)
    first, last = db.db.execute("SELECT MIN(artifact_id), MAX(artifact_id) FROM artifacts").fetchone()
    payload = json.dumps({"version": 1, "cursor": first - 1, "highwater": last})
    with db.db:
        db.db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,payload,state) "
                      "VALUES('extract_retry_scan',0,0,?,'done')", (payload,))
    checked = []
    original = extract_llm_errors._revival_group

    def track(con, mid, *args):
        checked.append(mid)
        return original(con, mid, *args)

    monkeypatch.setattr(extract_llm_errors, "_revival_group", track)
    monkeypatch.setattr(extract_llm_errors, "_revival_window", partial(extract_llm_errors._revival_window, limit=limit))
    monkeypatch.setattr(extract_llm_errors, "time", SimpleNamespace(monotonic=lambda: 0.0))
    assert extract_llm.revive_failed(db, extract_llm.REVIVE_COOLDOWN_S + 1)["revived"] == expected
    assert checked == list(range(1, min(limit, 120) + 1))
    row = db.db.execute("SELECT payload FROM fetch_jobs WHERE kind='extract_retry_scan'").fetchone()
    assert json.loads(row[0])["cursor"] == first - 1 + expected


@pytest.mark.parametrize("copies", [2, 30])
def test_resume_tries_the_pending_body_before_a_later_slow_singleton(db, monkeypatch, copies):
    db.save_messages([_message(mid=i) for i in (1, 2, 3)])
    for mid, count in ((1, 1), (2, copies), (3, 1)):
        _revival_seed(db, mid, copies=count)
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    clock = SimpleNamespace(value=0.0)
    write = extract_llm_errors._revive_body
    attempts = []
    slow = "SELECT meta FROM artifacts WHERE message_id IN (1,3) ORDER BY artifact_id"
    before = db.db.execute(slow).fetchall()

    def record(con, mid, *args):
        attempts.append(mid)
        return write(con, mid, *args)

    def delay_singletons(sql):
        if sql.startswith("UPDATE artifacts SET meta=") and attempts[-1] in (1, 3):
            clock.value = 1.9

    with monkeypatch.context() as patch:
        patch.setattr(extract_llm_errors, "time", SimpleNamespace(monotonic=lambda: clock.value))
        patch.setattr(extract_llm_errors, "_revive_body", record)
        db.db.set_trace_callback(delay_singletons)
        try:
            for expected in (0, 0, copies, 0):
                clock.value = 0
                assert extract_llm.revive_failed(db, now)["revived"] == expected
                assert db.db.execute(slow).fetchall() == before
                assert not db.db.in_transaction
        finally:
            db.db.set_trace_callback(None)
        assert attempts[:3] == [1, 1, 2] and attempts.count(2) == 1
        assert _worker_retries(db, now) == {2: 4}
    assert extract_llm.revive_failed(db, now)["revived"] == 2


@pytest.mark.parametrize("phase", ["scan", "estimate", "write"])
def test_stalled_revival_head_yields_to_later_posts_until_next_sweep(db, monkeypatch, phase):
    db.save_messages([_message(mid=i) for i in (1, 2, 3)])
    _revival_seed(db, 1, copies=30)
    _revival_seed(db, 1, copies=226, hash="outdated")
    _revival_seed(db, 2)
    _revival_seed(db, 3, copies=2)
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    head = "SELECT meta FROM artifacts WHERE message_id=1 ORDER BY artifact_id"
    before = db.db.execute(head).fetchall()
    last = db.db.execute("SELECT MAX(artifact_id) FROM artifacts WHERE message_id=1").fetchone()[0]
    checkpoint = "SELECT payload FROM fetch_jobs WHERE kind='extract_retry_scan'"
    clock = SimpleNamespace(value=0.0)
    snapshot = extract_llm_errors._revival_snapshot
    writes = []

    def expensive(con, mid, *args):
        rows = snapshot(con, mid, *args)
        if mid == 1 and con.in_transaction and phase != "write":
            clock.value += 1.1 if phase == "scan" else 0.7
        return rows

    def slow_write(sql):
        if sql.startswith("UPDATE artifacts SET meta="):
            writes.append(1)
            if phase == "write":
                clock.value = 1.9

    with monkeypatch.context() as patch:
        patch.setattr(extract_llm_errors, "time", SimpleNamespace(monotonic=lambda: clock.value))
        patch.setattr(extract_llm_errors, "_revival_snapshot", expensive)
        patch.setattr(extract_llm_errors, "_revival_window", partial(extract_llm_errors._revival_window, limit=256))
        db.db.set_trace_callback(slow_write)
        try:
            for position in (0, last):
                clock.value = 0
                assert extract_llm.revive_failed(db, now)["revived"] == 0
                assert json.loads(db.db.execute(checkpoint).fetchone()[0])["cursor"] == position
                assert db.db.execute(head).fetchall() == before
                assert not db.db.in_transaction
        finally:
            db.db.set_trace_callback(None)
        assert bool(writes) == (phase == "write")
        assert extract_llm.revive_failed(db, now)["revived"] == 3
        assert _worker_retries(db, now) == {2: 4, 3: 4}
        assert db.db.execute(head).fetchall() == before
    assert extract_llm.revive_failed(db, now)["revived"] == 30
    assert _worker_retries(db, now) == {1: 4, 2: 4, 3: 4}
    assert db.db.execute(head).fetchall()[30:] == before[30:]


def test_sibling_probe_budget_resumes_before_the_undecided_post(db, monkeypatch):
    count = extract_llm.REVIVE_MAX * 4
    db.save_messages([_message(mid=i) for i in range(1, count + 2)])
    monkeypatch.setattr(extract_llm_errors, "_revival_window",
                        partial(extract_llm_errors._revival_window, history_limit=1))
    # Each of these oversized histories costs one row plus the lookahead.
    with db.db:
        db.db.execute(
            "INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
            "SELECT 'extract_llm',1,message_id,'{}',json_object(?,?,'extract_version',?,"
            "'hash',content_hash,'attempts',5,'error',1),0 FROM messages CROSS JOIN (VALUES(1),(2)) "
            "WHERE message_id<=? ORDER BY message_id",
            (inference_version.VERSION_KEY, inference_version.CURRENT_VERSION, extract_llm.EXTRACT_VERSION, count))
    _revival_seed(db, count + 1)
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    assert extract_llm.revive_failed(db, now)["revived"] == 0
    assert extract_llm.revive_failed(db, now)["revived"] == 1
    assert _worker_retries(db, now).get(count + 1) == 4


@pytest.mark.parametrize("payload", ["CAST(x'FF' AS TEXT)", "CAST(zeroblob(4096) AS TEXT)", "'{'", "x'00'"])
def test_only_retry_checkpoint_recovers_from_invalid_payload(db, payload):
    db.save_messages([_message(mid=1)])
    _revival_seed(db, 1)
    with db.db:
        for kind in ("extract_retry_scan", "extract_stale_gc"):
            db.db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,payload,state) "
                          f"VALUES(?,0,0,{payload},'done')", (kind,))
    query = "SELECT CAST(payload AS BLOB) FROM fetch_jobs WHERE kind=?"
    original = db.db.execute(query, ("extract_stale_gc",)).fetchone()
    assert extract_llm.revive_failed(db, extract_llm.REVIVE_COOLDOWN_S + 1)["revived"] == 1
    assert db.db.execute(query, ("extract_stale_gc",)).fetchone() == original
    assert json.loads(db.db.execute(query, ("extract_retry_scan",)).fetchone()[0]) == {
        "version": 1, "cursor": 0, "highwater": 0}


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("overflow", ["bytes", "rows"])
def test_revival_rechecks_physical_bounds_during_update(db, when, overflow):
    db.save_messages([_message(mid=1), _message(mid=2)])
    _revival_seed(db, 1)
    _revival_seed(db, 2)
    original = db.db.execute("SELECT meta FROM artifacts WHERE message_id=1").fetchone()[0]
    # All the additional rows concern a *different* body. A LIMIT after the hash filter misses them.
    count = 256 if overflow == "rows" else 1
    extra = "hex(zeroblob(65536))" if overflow == "bytes" else "''"
    with db.db:
        db.db.execute(f"""
            CREATE TRIGGER grow {when} UPDATE OF meta ON artifacts WHEN NEW.message_id=1 BEGIN
            INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at)
            SELECT 'extract_llm',1,1,'{{}}',json_set(NEW.meta,'$.hash','old','$.padding',{extra}),0
            FROM (WITH RECURSIVE rows(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM rows WHERE n<{count})
                  SELECT n FROM rows);
            END""")
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    assert extract_llm.revive_failed(db, now)["revived"] == 1
    assert [r[0] for r in db.db.execute("SELECT meta FROM artifacts WHERE message_id=1")] == [original]
    assert _worker_retries(db, now).get(2) == 4


def test_revival_uses_highest_body_count_and_preserves_room_for_other_posts(db):
    db.save_messages([_message(mid=1), _message(mid=2)])
    _revival_seed(db, 1, copies=extract_llm.REVIVE_MAX - 1)
    _revival_seed(db, 1, auto_retry=extract_llm.REVIVE_PER_INPUT - 1)
    _revival_seed(db, 2)
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    assert extract_llm.revive_failed(db, now)["revived"] == 1
    assert _worker_retries(db, now) == {2: 4}
    assert extract_llm.revive_failed(db, now)["revived"] == extract_llm.REVIVE_MAX
    assert _worker_retries(db, now) == {1: 4, 2: 4}
    assert {json.loads(r[0])["auto_retry"] for r in db.db.execute(
        "SELECT meta FROM artifacts WHERE message_id=1")} == {extract_llm.REVIVE_PER_INPUT}


@pytest.mark.parametrize("encoding", ["UTF-16le", "UTF-16be"])
def test_revival_decodes_checkpoint_and_history_in_database_encoding(tmp_path, monkeypatch, encoding):
    with closing(sqlite3.connect(tmp_path / "ledger.db")) as init:
        init.execute(f"PRAGMA encoding='{encoding}'")
        init.execute("CREATE TABLE synthetic_encoding_anchor(x INTEGER)")
    monkeypatch.setattr(extract_llm_errors, "_revival_window",
                        partial(extract_llm_errors._revival_window, limit=4))
    with closing(make_ledger(tmp_path)) as led:
        assert led.db.execute("PRAGMA encoding").fetchone()[0].lower() == encoding.lower()
        led.ensure_patient(1)
        led.save_messages([_message(mid=i) for i in (1, 2)])
        _revival_seed(led, 1, copies=4, attempts=0, error=False)
        _revival_seed(led, 2)
        with led.db:
            led.db.execute("UPDATE artifacts SET content='合成本文🌸', model='合成モデル', "
                           "meta=json_set(meta,'$.other','合成記録') WHERE message_id=2")
        now = extract_llm.REVIVE_COOLDOWN_S + 1
        assert extract_llm.revive_failed(led, now)["revived"] == 0
        assert extract_llm.revive_failed(led, now)["revived"] == 1
        assert _worker_retries(led, now).get(2) == 4
        content, model, raw = led.db.execute(
            "SELECT content,model,meta FROM artifacts WHERE message_id=2").fetchone()
        meta = json.loads(raw)
        assert (content, model, meta["other"], meta["auto_retry"]) == ("合成本文🌸", "合成モデル", "合成記録", 1)


def test_revival_resumes_after_a_full_clean_page_without_chasing_arrivals(db, monkeypatch):
    monkeypatch.setattr(extract_llm_errors, "_revival_window",
                        partial(extract_llm_errors._revival_window, limit=4))
    db.save_messages([_message(mid=i) for i in (1, 2, 3)])
    _revival_seed(db, 1, copies=4, attempts=0, error=False)
    _revival_seed(db, 2)
    now = extract_llm.REVIVE_COOLDOWN_S + 1
    assert extract_llm.revive_failed(db, now)["revived"] == 0
    _revival_seed(db, 3)
    assert extract_llm.revive_failed(db, now)["revived"] == 1
    selected = _worker_retries(db, now)
    assert selected.get(2) == 4 and 3 not in selected
    assert extract_llm.revive_failed(db, now)["revived"] == 0
    assert extract_llm.revive_failed(db, now)["revived"] == 1
    assert _worker_retries(db, now).get(3) == 4


@pytest.mark.parametrize("updated,posted,expected", [
    ("2026-10-04T10:00:00.900+09:00", "2026-10-04T10:00:00.100+09:00", False),
    ("2026-10-04T01:00:00.900Z", "2026-10-04T10:00:00.100+09:00", False),
    ("2026-10-04T01:00:00.100Z", "2026-10-04T10:00:00.100+09:00", True),
    ("2026-10-04T10:00:00.100+09:00", "2026-10-04T10:00:00.900+09:00", True),
    ("2026-10-04T01:00:00", "2026-10-04T10:00:00+09:00", False),
    ("2026-10-04T00:00:00+09:00", "2026-10-04T01:00:00", False),
    ("2026-10-04", "2026-10-05T00:00:00+09:00", False),
    ("2026-10-04T00:00:00+09:00", "2026-10-05", False),
])
def test_karte_context_uses_explicit_instants_without_rounding(db, updated, posted, expected):
    with db.db:
        db.db.execute("UPDATE patients SET karte_id=1 WHERE project_id=1")
    db.karte_summary_store(1, 1, {"comment": "架空の参考情報", "updated_at": updated})
    block = extract_llm._karte_block(db.db, 1, posted)
    assert bool(block) is expected
    if expected:
        assert "架空の参考情報" in block


@pytest.mark.parametrize("updated,posted", [
    ("2026-10-04T01:00:00.100Z", "2026-10-04T10:00:00.100+09:00"),
    ("2026-10-04T10:00:00.100+09:00", "2026-10-04T01:00:00.100Z"),
    ("2026-10-04T01:00:00.100Z", "2026-10-04T01:00:00.100Z"),
])
def test_karte_utc_suffix_is_an_explicit_instant(db, updated, posted):
    # the runtime floor is Python 3.14, whose fromisoformat reads "Z"
    with db.db:
        db.db.execute("UPDATE patients SET karte_id=1 WHERE project_id=1")
    db.karte_summary_store(1, 1, {"comment": "架空のUTC参考情報", "updated_at": updated})
    assert "架空のUTC参考情報" in extract_llm._karte_block(db.db, 1, posted)


@pytest.mark.parametrize("kind", ["extract_llm", "canonical_projection", "semantic_facts_v4"])
def test_empty_current_fact_source_never_revives_rule_vitals(db, kind):
    db.save_messages([_message(body="酸素10L投与中")])
    db.artifact_add("extract_v1", json.dumps({"vitals": {"spo2": 10}}),
                    project_id=1, message_id=1,
                    meta={inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
                          "hash": _hash(db), "rule_version": extract.RULE_VERSION})
    db.artifact_add(kind, "{}", project_id=1, message_id=1,
                    meta={inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
                          "hash": _hash(db), "extract_version": extract_llm.EXTRACT_VERSION,
                          "engine_version": 4, "projection_version": PROJECTION_VERSION})
    assert mcs_queries.current_message_facts(db.db, 1) == {}
    assert rollup.build_rollup(db.db, 1).get("latest_vitals") is None


def test_rule_vitals_remain_available_without_a_current_fact_source(db):
    body = "本人は2026-09-19に測定したSpO2 96%。"
    db.save_messages([_message(body=body)])
    with db.db:
        db.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1 WHERE project_id=1")
    db.artifact_add("extract_v1", '{"vitals":{"spo2":96}}',
                    project_id=1, message_id=1,
                    meta={inference_version.VERSION_KEY: inference_version.CURRENT_VERSION, "hash": _hash(db)})
    db.artifact_add("extract_llm", "{}", project_id=1, message_id=1,
                    meta={inference_version.VERSION_KEY: inference_version.CURRENT_VERSION, "hash": "stale-body"})
    assert mcs_queries.current_message_facts(db.db, 1) is None
    # The source-bound post view keeps the observed rule value, while the
    # patient-wide latest measurement requires a complete bound LLM extraction.
    assert "バイタル: SpO2 96" in structured_view.structured_lines(db.db, 1)
    result = rollup.build_rollup(db.db, 1, cfg={})
    assert "latest_vitals" not in result
    assert result["measurement_coverage"]["complete"] is False
    assert result["measurement_coverage"]["unbound_sources"] == 1


@pytest.mark.parametrize("suffix", ["ではありません", "疑い", "かもしれません", "extra"])
def test_qualitative_lab_prefix_does_not_confirm_a_different_result(db, suffix):
    body = "合成検査Q 陰性" + suffix
    raw = {"name": "合成検査Q", "value": "陰性", "evidence": body}
    lab = extract_validation.validate({"labs": [raw]}, body)["labs"][0]
    assert lab["value"] == "陰性"
    assert lab["unverified"] is True
    assert lab["normalized"]["confirmation"] == "unverified"
    db.save_messages([_message(body=body)])
    # A stored artifact may claim confirmation: the shared view rechecks the quote.
    db.artifact_add("extract_llm", json.dumps({"labs": [{**raw, "normalized": {
        "confirmation": "quote_supported"}}]}), project_id=1, message_id=1,
        meta={"hash": _hash(db), "extract_version": extract_llm.EXTRACT_VERSION,
              inference_version.VERSION_KEY: inference_version.CURRENT_VERSION})
    lines = structured_view.structured_lines(db.db, 1)
    qualifier = "(条件・可能性の記載)" if suffix == "かもしれません" else ""
    assert "検査候補（未確認）: 合成検査Q 陰性" + qualifier in lines
    assert not any(line.startswith("検査:") for line in lines)


@pytest.mark.parametrize("ending", ["", "。", "です。", "でした。", "、再確認します"])
def test_complete_qualitative_lab_statement_stays_quote_supported(ending):
    body = "合成検査Q 陰性" + ending
    lab = extract_validation.validate({"labs": [{
        "name": "合成検査Q", "value": "陰性", "evidence": body}]}, body)["labs"][0]
    assert lab["normalized"]["confirmation"] == "quote_supported"


def test_complete_negated_lab_result_is_preserved_without_reinterpretation():
    body = "合成検査Q 陰性ではありません"
    raw = {"name": "合成検査Q", "value": "陰性ではありません", "evidence": body}
    lab = extract_validation.validate({"labs": [raw]}, body)["labs"][0]
    assert lab["value"] == raw["value"]
    assert lab["normalized"]["confirmation"] == "quote_supported"


@pytest.mark.parametrize("budget", [float("nan"), float("inf"), -float("inf"), True, "180"])
def test_invalid_budget_is_rejected_before_any_database_or_inference(budget):
    with pytest.raises(ValueError, match="extract_budget_invalid"):
        extract_llm.run_pending(object(), budget_s=budget)


@pytest.mark.parametrize("args", [
    ["--budget", "nan"], ["--budget", "inf"], ["--budget=-inf"],
    ["--all", "--stop-after", "nan"], ["--all", "--stop-after", "inf"],
    ["--all", "--stop-after=-1"],
])
def test_nonfinite_cli_budget_cannot_open_a_database_or_start_a_resident(monkeypatch, capsys, args):
    monkeypatch.setattr(sys, "argv", ["extract_llm.py", *args])
    monkeypatch.setattr(extract_llm, "Ledger", lambda *a: pytest.fail("opened database"))
    monkeypatch.setattr(extract_llm_resident, 'Ledger', extract_llm.Ledger)
    assert extract_llm.main() == 2
    assert json.loads(capsys.readouterr().out)["error"] == "bad_budget"


@pytest.mark.parametrize("changed", ["body", "context", "posted_at", "expect", "unknown"])
def test_bench_cannot_send_unapproved_case_content_to_a_model(tmp_path, monkeypatch, changed):
    case = dict(extract_bench._load_cases(extract_bench.DEFAULT_CASES)[0])
    if changed == "unknown":
        case = {"id": "unknown-fictional-case", "body": "完全合成の未登録本文", "expect": {}}
    else:
        case[changed] = {"events": ["visit"]} if changed == "expect" else "完全合成の差替え"
    path, report = tmp_path / "cases.json", tmp_path / "report.json"
    path.write_text(json.dumps({"source": "fully_synthetic", "cases": [case]}))
    calls = []
    monkeypatch.setattr(extract_llm, "llm_extract", lambda body, **kw: calls.append(body) or {})
    monkeypatch.setattr(extract_llm_runner, 'llm_extract', extract_llm.llm_extract)
    assert extract_bench.cmd_run(SimpleNamespace(
        cases=str(path), out=str(report), tag="synthetic", mock_ok=False)) == 2
    assert calls == [] and not report.exists()


@pytest.mark.parametrize("filename", ["extract_cases.json", "extract_cases_labs.json"])
def test_bench_known_synthetic_case_copies_keep_the_report_contract(tmp_path, monkeypatch, filename):
    approved = extract_bench._load_cases(str(extract_bench.Path(extract_bench.DEFAULT_CASES)
                                           .with_name(filename)))[0]
    path, report = tmp_path / "copied.json", tmp_path / "report.json"
    path.write_text(json.dumps({"cases": [approved]}, ensure_ascii=False, indent=2))
    calls = []
    monkeypatch.setattr(extract_llm, "llm_extract", lambda body, **kw: calls.append(body) or {})
    monkeypatch.setattr(extract_llm_runner, 'llm_extract', extract_llm.llm_extract)
    assert extract_bench.cmd_run(SimpleNamespace(
        cases=str(path), out=str(report), tag="synthetic", mock_ok=False)) == 0
    assert calls == [approved["body"]]
    result = json.loads(report.read_text())
    assert result["n_cases"] == 1 and result["model"] == extract_llm.MODEL
    assert len(result["corpus_sha256"]) == 64


def test_bench_offline_validation_keeps_custom_fully_synthetic_cases(tmp_path):
    path = tmp_path / "custom.json"
    path.write_text(json.dumps({"cases": [
        {"id": "fictional-custom", "body": "架空の検証本文", "expect": {}}]}))
    assert extract_bench.cmd_run(SimpleNamespace(cases=str(path), mock_ok=True)) == 0


@pytest.mark.parametrize("script,args", [
    ("benchmark", ["run", "--mock-ok"]),
    ("review_queue", ["validate"]),
])
def test_offline_entrypoints_bootstrap_outside_the_repository(tmp_path, script, args):
    root = extract_bench.Path(extract_bench.DEFAULT_CASES).parent.parent
    target = (extract_bench.Path(extract_bench.__file__) if script == "benchmark"
              else root / "scripts" / "evaluation" / "request_following_review.py")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    result = subprocess.run([sys.executable, str(target), *args], cwd=tmp_path,
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    if script == "review_queue":
        report = json.loads(result.stdout)
        assert report["human_verified_labels"] == 0 and report["promotion_eligible"] is False
