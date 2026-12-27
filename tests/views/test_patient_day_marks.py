"""Synthetic contracts for the urgent day marks: classification, duplicates and rebuild triggers."""
import json

import clinical_urgency
import extract
import ledger
import patient_day_marks
import pytest

DAY = 1793631600  # 2026-11-03 00:00 JST
TODAY = "2026-11-03"
NOW = DAY + 7200
OWN = "本人が急変、至急ご確認ください"
FAMILY = "ご家族が至急ご確認ください"


def _store(tmp_path):
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    with store.db:
        _patient(store.db, 1)
    return store


def _patient(db, pid, project_type="medical"):
    db.execute("INSERT INTO patients(project_id,patient_name,project_type) VALUES(?,?,?)",
               (pid, f"合成{pid}", project_type))


def _post(db, mid, body=OWN, *, pid=1, ts=DAY + 60, state="full"):
    db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts,body_text,body_state,content_hash,"
               "first_seen,updated_seen) VALUES(?,?,?,?,?,?,?,?)", (mid, pid, ts, body, state, f"{mid:064x}", ts, ts))


def _artifact(db, mid, kind, urgency, *, body=OWN, pid=1, ts=DAY + 90):
    content = {"urgency": urgency}
    meta = {"hash": f"{mid:064x}", "inference_engine_version": "1.0"}
    if kind == "extract_llm":
        content["urgency_evidence"] = [body] if urgency == "high" else []
    else:
        meta["rule_version"] = extract.RULE_VERSION
    db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) VALUES(?,?,?,?,?,?)",
               (kind, pid, mid, json.dumps(content, ensure_ascii=False), json.dumps(meta), ts))


def _followup(db, mid, *, pid=1, ts=DAY + 100, kind="urgent", key=None, signal_key=None, closed_at=None):
    key = key or f"{kind}:{mid}"
    db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,signal_key,priority,"
               "first_seen_at,last_seen_at,opened_at,closed_at) VALUES(lower(hex(randomblob(16))),?,?,?,?,?,1,?,?,?,?)",
               (key, kind, pid, mid, signal_key, ts, ts, ts, closed_at))


def _sync(store, now=NOW):
    with store.db:
        return patient_day_marks.sync(store.db, now=now)


def _marks(db, kind="urgent"):
    return {(row["project_id"], row["day"]): (row["count"], json.loads(row["source_refs"])) for row in db.execute(
        "SELECT project_id,day,count,source_refs FROM patient_day_marks WHERE kind=?", (kind,))}


def _dump(db):
    return [[tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1,2")]
            for table in ("patient_day_marks", "patient_day_marks_state")] + [db.total_changes]


def test_urgent_marks_follow_the_shared_classifier(tmp_path):
    store = _store(tmp_path)
    try:
        db = store.db
        cases = {1: (OWN, "high", None, "full", 1), 2: (FAMILY, "high", None, "full", 1),
                 3: (OWN, "routine", "high", "full", 1), 4: (OWN, None, "high", "full", 1),
                 5: (OWN, "unclear", "high", "full", 1), 6: (FAMILY, None, "high", "full", 1),
                 7: (OWN, "high", "high", "full", 2), 8: (OWN, "high", None, "partial", 1),
                 9: (OWN, None, None, "full", 1)}
        with db:
            _patient(db, 2, "group")
            for mid, (body, model, rule, state, pid) in cases.items():
                _post(db, mid, body, state=state, pid=pid)
                if model:
                    _artifact(db, mid, "extract_llm", model, body=body, pid=pid)
                if rule:
                    _artifact(db, mid, "extract_v1", rule, pid=pid)
        _sync(store)
        assert _marks(db) == {(1, TODAY): (3, [{"message_id": mid} for mid in (1, 4, 5)])}
        assert [mid for mid in cases if clinical_urgency.message_urgency(db, mid)] == [1, 4, 5]
        assert _marks(db, "post")[(1, TODAY)][0] == 8
    finally:
        store.close()


def test_canonical_projection_does_not_hide_the_model_urgency(tmp_path):
    from semantic_projection import PROJECTION_VERSION

    store = _store(tmp_path)
    try:
        db = store.db
        with db:
            _post(db, 1)
            _artifact(db, 1, "extract_llm", "high")
            meta = {"hash": f"{1:064x}", "inference_engine_version": "1.0", "projection_version": PROJECTION_VERSION}
            db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
                       "VALUES('canonical_projection',1,1,?,?,?)",
                       (json.dumps({"events": ["fall"]}), json.dumps(meta), DAY + 95))
        _sync(store)
        assert _marks(db, "fall") == {(1, TODAY): (1, [{"message_id": 1}])}
        assert _marks(db) == {(1, TODAY): (1, [{"message_id": 1}])}
    finally:
        store.close()


def test_a_late_rule_result_updates_the_post_day(tmp_path):
    store = _store(tmp_path)
    try:
        with store.db:
            _post(store.db, 1)
        _sync(store)
        assert _marks(store.db) == {}
        with store.db:
            _artifact(store.db, 1, "extract_v1", "high")
        assert _sync(store)["days"] == 1
        assert _marks(store.db) == {(1, TODAY): (1, [{"message_id": 1}])}
    finally:
        store.close()


def test_only_the_same_patient_day_and_post_is_counted_once(tmp_path):
    store = _store(tmp_path)
    try:
        db = store.db
        with db:
            _patient(db, 2)
            _post(db, 1)
            _artifact(db, 1, "extract_llm", "high")
            _post(db, 2, ts=DAY - 60)
            _artifact(db, 2, "extract_llm", "high")
            _followup(db, 1)
            _followup(db, 2)
            _followup(db, 1, pid=2, key="urgent:other-room")
            _followup(db, None, key="urgent:signal-a", signal_key="synthetic-a")
            _followup(db, 1, kind="mention")
            _followup(db, None, kind="task", key="task:1")
            _followup(db, None, kind="task", key="task:2")
        _sync(store)
        marks = _marks(db)
        assert marks[(1, TODAY)] == (3, [{"message_id": 1}, {"message_id": 2}, {"signal_key": "synthetic-a"}])
        assert marks[(1, "2026-11-02")] == (1, [{"message_id": 2}])
        assert marks[(2, TODAY)] == (1, [{"message_id": 1}])
        assert _marks(db, "mention")[(1, TODAY)][0] == 1
        assert _marks(db, "task")[(1, TODAY)][0] == 2
    finally:
        store.close()


@pytest.mark.parametrize("extra", [None, "0123456789abcdef-not-a-number"])
def test_first_run_replaces_old_marks_and_the_next_run_writes_nothing(tmp_path, extra):
    store = _store(tmp_path)
    try:
        db = store.db
        with db:
            _post(db, 1, FAMILY)
            _artifact(db, 1, "extract_llm", "high", body=FAMILY)
            # What an earlier release leaves: numeric cursors past every input and a raw-high mark.
            for key, value in (("message_scan", DAY + 5000.0), ("revision_scan", 0.0), ("artifact_scan", 9000)):
                db.execute("INSERT INTO patient_day_marks_state(key,value) VALUES(?,?)", (key, str(value)))
            if extra:
                db.execute("INSERT INTO patient_day_marks_state(key,value) VALUES('future_key',?)", (extra,))
            for day in (TODAY, "2026-10-20", "2026-09-30", "2026-09-29"):
                db.execute("INSERT INTO patient_day_marks(project_id,day,kind,count,source_refs,updated_at) "
                           "VALUES(1,?,'urgent',1,'[{\"message_id\":1}]',1)", (day,))
        _sync(store)
        assert _marks(db) == {}
        assert _marks(db, "post") == {(1, TODAY): (1, [{"message_id": 1}])}
        state = dict(db.execute("SELECT key,value FROM patient_day_marks_state").fetchall())
        assert state.pop("future_key", None) == extra
        assert state["message_scan"] == str(DAY + 5000.0) and float(state["artifact_scan"]) == 9000
        # An earlier release converts every state value to a number.
        assert all(float(value) >= 0 for value in state.values())
        assert "合成" not in json.dumps(state, ensure_ascii=False)
        before = _dump(db)
        assert _sync(store, NOW + 60) == {"days": 0, "rows": 0}
        assert _dump(db) == before
    finally:
        store.close()


def test_a_cursor_moved_by_an_earlier_release_rebuilds_the_kept_days(tmp_path):
    store = _store(tmp_path)
    try:
        db = store.db
        with db:
            _post(db, 1, FAMILY)
        _sync(store)
        with db:
            _artifact(db, 1, "extract_llm", "high", body=FAMILY)
            db.execute("UPDATE patient_day_marks_state SET value='9000' WHERE key='artifact_scan'")
            db.execute("INSERT INTO patient_day_marks(project_id,day,kind,count,source_refs,updated_at) "
                       "VALUES(1,?,'urgent',1,'[{\"message_id\":1}]',1)", (TODAY,))
        _sync(store)
        assert _marks(db) == {}
        assert _sync(store)["days"] == 0
    finally:
        store.close()


def test_patient_attribute_changes_rebuild_and_unchanged_saves_do_not(tmp_path):
    store = _store(tmp_path)
    try:
        db = store.db
        with db:
            _post(db, 1)
            _artifact(db, 1, "extract_llm", "high")
        _sync(store)
        urgent = {(1, TODAY): (1, [{"message_id": 1}])}
        assert _marks(db) == urgent

        def save(name, project_type, seen):
            with db:
                db.execute("INSERT INTO patients(project_id,patient_name,project_type,last_seen) VALUES(1,?,?,?) "
                           "ON CONFLICT(project_id) DO UPDATE SET patient_name=excluded.patient_name,"
                           "project_type=excluded.project_type,last_seen=excluded.last_seen", (name, project_type, seen))
            return _sync(store)["days"]
        assert save("合成1", "medical", 5) == 0
        assert save("合成1", "group", 6) == patient_day_marks.KEEP_DAYS
        assert _marks(db) == {}
        assert save("合成改", "group", 7) == patient_day_marks.KEEP_DAYS
        assert save("合成1", "medical", 8) == patient_day_marks.KEEP_DAYS
        assert _marks(db) == urgent
        assert save("合成1", "medical", 9) == 0
    finally:
        store.close()


def test_new_followup_rows_survive_a_failed_stage_and_a_shared_timestamp(tmp_path, monkeypatch):
    store = _store(tmp_path)
    try:
        db = store.db
        with db:
            _post(db, 1, ts=DAY - 60)
            _post(db, 2, ts=DAY - 50)
        _sync(store)
        with db:
            _followup(db, 1)
        real = patient_day_marks._rebuild_day

        def broken(*args, **kwargs):
            real(*args, **kwargs)
            raise RuntimeError("synthetic")

        monkeypatch.setattr(patient_day_marks, "_rebuild_day", broken)
        with pytest.raises(RuntimeError):
            _sync(store)
        assert _marks(db) == {}
        monkeypatch.setattr(patient_day_marks, "_rebuild_day", real)
        assert _sync(store)["days"] == 1
        assert _marks(db)[(1, TODAY)] == (1, [{"message_id": 1}])
        with db:  # the same first-seen time as the row already recorded
            _followup(db, 2)
        assert _sync(store)["days"] == 1
        assert _marks(db)[(1, TODAY)] == (2, [{"message_id": 1}, {"message_id": 2}])
    finally:
        store.close()


def test_closed_and_purged_followups_keep_their_recorded_day(tmp_path):
    store = _store(tmp_path)
    try:
        db = store.db
        with db:
            _followup(db, 1, ts=DAY - 86400 * 3, closed_at=DAY - 86400 * 2)
        _sync(store)
        recorded = {(1, "2026-10-31"): (1, [{"message_id": 1}])}
        assert _marks(db) == recorded
        with db:
            db.execute("DELETE FROM followup_items")
        assert _sync(store)["days"] == 0
        assert _marks(db) == recorded
        assert not db.execute("SELECT 1 FROM patient_day_marks_state WHERE key LIKE 'followup_rows:%'").fetchall()
    finally:
        store.close()


def test_a_rebuild_reads_the_source_only_for_posts_that_may_be_urgent(tmp_path):
    store = _store(tmp_path)
    try:
        db = store.db

        def count(call):
            queries = []
            db.set_trace_callback(queries.append)
            call()
            db.set_trace_callback(None)
            return len([query for query in queries if not query.lstrip().startswith(("INSERT", "DELETE", "BEGIN"))])

        def cost(offset, **posts):
            ts, mid = DAY - offset * 86400, offset * 100
            with db:
                for reading, number in posts.items():
                    for _ in range(number):
                        mid += 1
                        _post(db, mid, ts=ts + 60)
                        if reading == "rule":
                            _artifact(db, mid, "extract_v1", "high")
                        else:
                            _artifact(db, mid, "extract_llm", reading)
            return count(lambda: patient_day_marks._rebuild_day(db, patient_day_marks._day(ts), now=NOW))
        empty = cost(0)
        assert cost(1, routine=10) - empty == cost(2, routine=20) - cost(3, routine=10)
        import mcs_queries
        facts = count(lambda: mcs_queries.current_message_facts(db, 101))
        # A routine verdict costs its facts reading only; the other posts stay within a fixed number each.
        assert cost(4, routine=10) - empty == 10 * facts
        assert cost(5, high=10) - empty <= 10 * (facts + 8)
        assert cost(6, rule=10) - empty <= 10 * (facts + 14)
    finally:
        store.close()


@pytest.mark.parametrize("late_post", [False, True])
@pytest.mark.parametrize("trigger", ["upgrade", "room", "followup", "rule"])
def test_urgency_refresh_keeps_unrelated_history_after_retention(tmp_path, trigger, late_post):
    store = _store(tmp_path)
    try:
        db = store.db
        past = DAY - 3 * 86400
        with db:
            _patient(db, 2)
            _post(db, 1, FAMILY, ts=past + 30)
            _followup(db, 1, ts=past, kind="mention", closed_at=past + 60)
            _followup(db, 1, ts=past, closed_at=past + 60)
            _followup(db, 2, pid=2, ts=past)
        _sync(store)
        history = _marks(db, "mention")
        assert history == {(1, "2026-10-31"): (1, [{"message_id": 1}])}
        with db:
            db.execute("DELETE FROM followup_items WHERE closed_at IS NOT NULL")
            if trigger == "upgrade":
                db.execute("DELETE FROM patient_day_marks_state WHERE key LIKE 'followup_rows:%' OR key='inputs_digest'")
            elif trigger == "room":
                _patient(db, 3)
            elif trigger == "followup":
                _followup(db, 3, pid=2, ts=past)
            else:
                _artifact(db, 1, "extract_v1", "routine", body=FAMILY)
            if late_post:
                _post(db, 4, FAMILY, ts=past + 120)
        _sync(store, NOW + 60)
        assert _marks(db, "mention") == history
        assert db.execute("SELECT updated_at FROM patient_day_marks WHERE kind='mention'").fetchone()[0] == NOW
        assert (1, "2026-10-31") not in _marks(db)
        expected = [2, 3] if trigger == "followup" else [2]
        assert _marks(db)[(2, "2026-10-31")] == (len(expected), [{"message_id": mid} for mid in expected])
        assert _sync(store, NOW + 120)["days"] == 0
    finally:
        store.close()


def test_extra_refreshes_only_track_urgent_followups(tmp_path):
    store = _store(tmp_path)
    try:
        db = store.db
        with db:
            _post(db, 1)
            _post(db, 2)
            _followup(db, 1, kind="mention")
            _followup(db, None, kind="task", key="task:1")
            _followup(db, None, kind="task", key="task:2")
        _sync(store)
        history = _marks(db, "mention"), _marks(db, "task")
        with db:
            _followup(db, 2, kind="mention")
        assert _sync(store)["days"] == 0
        with db:
            _followup(db, 2)
        assert _sync(store)["days"] == 1
        assert _marks(db) == {(1, TODAY): (1, [{"message_id": 2}])}
        assert (_marks(db, "mention"), _marks(db, "task")) == history
        # The original post trigger still rebuilds all kinds, including repeated task references.
        with db:
            _post(db, 3, ts=DAY + 120)
        _sync(store)
        assert _marks(db, "mention") == {(1, TODAY): (2, [{"message_id": 1}, {"message_id": 2}])}
        assert _marks(db, "task") == {(1, TODAY): (2, [{"signal_key": None}])}
    finally:
        store.close()


def test_ordinary_rebuild_keeps_expired_tasks_but_replaces_post_facts(tmp_path, monkeypatch):
    import mcs_queries

    store = _store(tmp_path)
    try:
        db = store.db
        facts = {"requests": [{"kind": "request", "action": "合成の確認"}]}
        monkeypatch.setattr(mcs_queries, "current_message_facts", lambda db, mid: facts if mid == 1 else {})
        with db:
            _post(db, 1)
            _followup(db, None, kind="task", key="task:1", closed_at=DAY + 120)
            _followup(db, None, kind="task", key="task:2")
            _followup(db, 1, kind="mention", closed_at=DAY + 120)
        _sync(store)
        assert _marks(db, "task")[(1, TODAY)][0] == 3
        history = _marks(db, "mention")
        with db:
            db.execute("DELETE FROM followup_items WHERE closed_at IS NOT NULL")
            facts.clear()
            _artifact(db, 1, "extract_llm", "routine")
        _sync(store, NOW + 86400 * 2)
        assert _marks(db, "mention") == history
        assert _marks(db, "task") == {(1, TODAY): (2, [{"signal_key": None}])}
        with db:
            _post(db, 2, ts=DAY + 150)
            facts["requests"] = [{"kind": "request", "action": "合成の再確認"}]
        _sync(store, NOW + 86400 * 2 + 60)
        assert _marks(db, "task")[(1, TODAY)] == (3, [{"message_id": 1}, {"signal_key": None}])
    finally:
        store.close()


def test_empty_first_sync_is_read_only_but_an_orphan_mark_needs_review(tmp_path):
    store = _store(tmp_path)
    try:
        db = store.db
        before = _dump(db)
        assert _sync(store) == {"days": 0, "rows": 0}
        assert _dump(db) == before
        with db:
            db.execute("INSERT INTO patient_day_marks(project_id,day,kind,count,source_refs,updated_at) "
                       "VALUES(1,?,'urgent',1,'[]',1)", (TODAY,))
        _sync(store)
        assert _marks(db) == {}
    finally:
        store.close()
