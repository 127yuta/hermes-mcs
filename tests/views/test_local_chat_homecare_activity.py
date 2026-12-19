"""Synthetic metadata-only MCS activity reads for the home-care participation list."""
import time

import ledger
import local_chat_homecare as hc


def test_mcs_activity_counts_recent_professions_inside_the_launch_scope(tmp_path):
    path = tmp_path / "ledger.db"
    store = ledger.Ledger(str(path))
    now = time.time()
    try:
        with store.db:
            store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state,history_floor) "
                             "VALUES(1,'合成 花子','complete',-1),(2,'合成 太郎','incomplete',NULL),"
                             "(3,'合成 次郎','complete',-1),(4,'合成 三郎','complete',-1)")
            rows = [
                (1, 1, "医師", now - 3600, "SECRET-ONE"),
                (2, 1, "医師", now - 3500, "SECRET-TWO"),
                (3, 1, "薬剤師", now - 3400, "SECRET-THREE"),
                (4, 1, "看護師", now - 31 * 86400, "SECRET-OLD"),
                (5, 2, "医師", now - 3600, "SECRET-OUTSIDE"),
                (6, 3, "薬剤師, ケアマネジャー", now - 3600, "SECRET-JOINT"),
                (7, 4, "医師", now - 3600, "SECRET-KNOWN"),
                (8, 4, "", now - 3500, "SECRET-UNKNOWN"),
            ]
            store.db.executemany(
                "INSERT INTO messages(message_id,project_id,sender_name,profession,posted_at_ts,body_text,body_state) "
                "VALUES(?,?,?,?,?,?,'full')",
                [(mid, pid, "合成職員", profession, ts, body) for mid, pid, profession, ts, body in rows])
        snapshot = ledger.publish_snapshot(str(path), str(tmp_path / "snapshots"))
    finally:
        store.close()

    activity = {row["project_id"]: row for row in hc.mcs_activity(snapshot, {1})}

    assert set(activity) == {1}
    assert activity[1]["posts"] == 3
    assert activity[1]["professions"] == ["医師", "薬剤師"]
    assert activity[1]["profession_unknown_posts"] is False
    assert activity[1]["fetch_state"] == "complete" and activity[1]["history_floor"] == -1
    assert "body_text" not in activity[1] and "SECRET" not in str(activity)

    requested = {row["project_id"]: row for row in hc.mcs_activity(snapshot, {1, 2}, [2])}
    assert set(requested) == {2}
    assert requested[2]["posts"] == 1 and requested[2]["professions"] == ["医師"]
    assert "SECRET" not in str(requested)

    # A post naming two professions counts both; a post without one leaves the mix unknown.
    split = {row["project_id"]: row for row in hc.mcs_activity(snapshot, {3, 4})}
    assert split[3]["professions"] == ["ケアマネジャー", "薬剤師"] and split[3]["profession_unknown_posts"] is False
    assert split[4]["professions"] == ["医師"] and split[4]["profession_unknown_posts"] is True
    assert split[4]["posts"] == 2 and "SECRET" not in str(split)

    from types import SimpleNamespace
    import homecare_catalog
    import homecare_links
    import homecare_records
    import homecare_store
    registry = homecare_catalog.registry(["pharmacy"])
    homecare_path = tmp_path / "homecare.db"
    db = homecare_store.connect(homecare_path, registry.modules)
    try:
        actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                        actor=None, registry=registry)["staff_id"]
        patient = homecare_records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000-0000-0000"},
                                          actor=actor, registry=registry)["patient_id"]
        homecare_links.link(db, patient, 1, actor=actor)
    finally:
        db.close()
    server = SimpleNamespace(homecare=homecare_path, homecare_registry=registry, snapshot=snapshot,
                             allowed={1}, route_settings=None)

    answer = hc.answer(server, "GET", "participation", "")

    assert answer["projects"] == [1]
    assert answer["narrow"] == [] and answer["unmeasured"]["no_posts"] == 0


def test_batch_pending_scan_never_initializes_rooms_hidden_behind_a_full_batch(tmp_path):
    """A busy room filling the shared scan limit must not cost its quiet neighbors their baseline scan."""
    import sqlite3
    from types import SimpleNamespace

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE messages(message_id INTEGER, project_id INTEGER, sender_id TEXT, sender_name TEXT,"
                 " posted_at_ts REAL, body_text TEXT, body_state TEXT)")
    conn.execute("CREATE TABLE patients(project_id INTEGER, patient_name TEXT)")
    conn.executemany("INSERT INTO patients VALUES(?,?)", [(1, "合成 花子"), (2, "合成 次郎")])
    # Room 1 alone overfills the shared batch; room 2's newer post never reaches the limited scan.
    rows = [(100 + n, 1) for n in range(1, 103)] + [(300, 2)]
    conn.executemany("INSERT INTO messages VALUES(?,?,?,?,?,?,'full')",
                     [(mid, pid, "9001", "合成 職員", 1000.0 + mid, "合成") for mid, pid in rows])
    view = SimpleNamespace(db=conn)

    pending, baselines = hc._batch_pending_messages(view, {1, 2}, {}, global_last_id=100, fs_col="0.0", batch_limit=100)

    assert len(pending) == 101, "the shared scan is capped"
    assert all(int(row["project_id"]) == 1 for row in pending), "the busy room fills the whole limited scan"
    assert baselines.get(1) == (0.0, 100), "the seen room still advances from the global cursor"
    assert 2 not in baselines, "a room hidden behind the limit stays untracked instead of skipping its pending posts"

    # Once the scan comes back whole, a room whose posts all predate the cursor
    # initializes at its latest message instead of rescanning forever.
    conn.execute("INSERT INTO patients VALUES(3,'合成 三郎')")
    conn.execute("INSERT INTO messages VALUES(50,3,'9001','合成 職員',900.0,'合成','full')")
    quiet, baselines = hc._batch_pending_messages(view, {2, 3}, {}, global_last_id=100, fs_col="0.0", batch_limit=100)
    assert 3 in baselines and baselines[3] == (0.0, 50), "a room without newer posts initializes at its latest message"
    assert baselines.get(2) == (0.0, 100), "a room whose newer posts were all scanned starts tracking at the cursor"
    conn.close()
