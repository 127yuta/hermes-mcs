"""Synthetic contracts for the facility board: ledger residents by unit with their patient-board rows."""
import homecare_catalog
import homecare_records
import homecare_store
import ledger
import mcs_view
import facility_board
import followup_items
from views_testkit import board_mark_reads

JST_DAY = 1793631600  # 2026-11-03 00:00 JST
NOW = JST_DAY + 7200
TODAY = "2026-11-03"


def _mcs(tmp_path, *, rooms, items, incomplete=(), drop_items=False, drop_marks=False, archived=(), marks=()):
    """``items``: {project_id: number of open follow-up items}."""
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    with store.db:
        for pid in rooms:
            done = pid not in incomplete
            store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state,last_complete_fetch,is_archived) VALUES(?,?,?,?,?)",
                             (pid, f"合成部屋 {pid}", "complete" if done else "incomplete", NOW if done else None,
                              int(pid in archived)))
        serial = 0
        for pid, count in items.items():
            for _ in range(count):
                serial += 1
                store.db.execute(
                    """INSERT INTO messages(message_id,project_id,posted_at_ts,body_text,body_state,content_hash,first_seen,updated_seen)
                       VALUES(?,?,?,'合成の本文','full',?,?,?)""",
                    (serial, pid, JST_DAY + 60, f"{serial:064d}", JST_DAY + 60, JST_DAY + 60))
                store.db.execute(
                    """INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,first_seen_at,last_seen_at,opened_at)
                       VALUES(?,?,'urgent',?,?,3,?,?,?)""",
                    (f"{serial:032x}", f"urgent:{serial}", pid, serial, JST_DAY + 60, JST_DAY + 60, JST_DAY + 60))
        for pid, mid in marks:
            store.db.executemany(
                "INSERT INTO patient_day_marks(project_id,day,kind,count,source_refs,updated_at) "
                "VALUES(?,?,?,1,?,?)", [(pid, TODAY, kind, f'[{{"message_id":{mid}}}]', NOW)
                                       for kind in ("urgent", "post")])
        if drop_items:
            store.db.execute("DROP TABLE followup_items")
        if drop_marks:
            store.db.execute("DROP TABLE patient_day_marks")
    store.db.commit()
    snap = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots"))
    store.close()
    return mcs_view.View(snap)


def _ledger(tmp_path):
    registry = homecare_catalog.registry(["pharmacy"])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    admin = homecare_records.create(db, "staff", {"name": "合成 管理者"}, actor=None, registry=registry)["staff_id"]
    return db, registry, admin


def _patient(db, registry, admin, name):
    return homecare_records.create(db, "patient", {"name": name, "phone": "000"}, actor=admin, registry=registry)["patient_id"]


def _link(db, admin, patient, project, kind="patient_room"):
    db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,kind,actor_staff_id,at) VALUES(?,?,?,?,?,?)",
               (patient, project, "link", kind, admin, 1000.0))


def _facility(db, name="合成施設", units=(("北棟", 1), ("南棟", 2))):
    facility = db.execute("INSERT INTO facilities(name,created_at,updated_at) VALUES(?,0,0)", (name,)).lastrowid
    ids = [db.execute("INSERT INTO facility_units(facility_id,name,sort_order,created_at,updated_at) VALUES(?,?,?,0,0)",
                      (facility, unit, order)).lastrowid for unit, order in units]
    return facility, ids


def _reside(db, patient, facility, unit, room, order=None):
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,unit_id,started_on,room_label,round_order) "
               "VALUES(?,?,?,?,?,?)", (patient, facility, unit, "2026-01-01", room, order))


def _scenario(tmp_path, incomplete=(3,), **mcs):
    view = _mcs(tmp_path, rooms=(1, 2, 3, 4, 9), items={1: 1, 9: 2, 4: 3}, incomplete=incomplete, **mcs)
    db, registry, admin = _ledger(tmp_path)
    with db:
        facility, (north, south) = _facility(db)
        people = {name: _patient(db, registry, admin, name)
                  for name in ("合成 太郎", "合成 次郎", "別姓 花子", "外部 一郎", "未連携 さくら")}
        _reside(db, people["合成 次郎"], facility, north, "102")
        _reside(db, people["合成 太郎"], facility, north, "101")
        _reside(db, people["別姓 花子"], facility, south, "201")
        _reside(db, people["外部 一郎"], facility, south, "202")
        _reside(db, people["未連携 さくら"], facility, None, "")
        for name, room in (("合成 太郎", 1), ("合成 次郎", 2), ("別姓 花子", 3), ("外部 一郎", 4)):
            _link(db, admin, people[name], room)
        # One shared facility room carries two open items; it must not be counted once per resident.
        for name in ("合成 太郎", "合成 次郎"):
            _link(db, admin, people[name], 9, kind="facility_group")
        db.execute("INSERT INTO patient_absences(patient_id,kind,started_on,created_at,updated_at) VALUES(?,?,?,0,0)",
                   (people["別姓 花子"], "hospital", "2026-11-01"))
    return view, db, facility, people


def test_facility_board_groups_residents_by_unit_and_keeps_unknown_counts_apart(tmp_path):
    view, db, facility, people = _scenario(tmp_path)
    try:
        found = facility_board.facility_board(view, db, facility, {1, 2, 3, 9}, now=NOW)
        assert found["today"] == TODAY
        assert [unit["name"] for unit in found["units"]] == ["北棟", "南棟", "ユニット未設定"]
        rows = {row["name"]: row for row in found["items"]}
        # Unit order first, then room order inside the unit.
        assert [row["name"] for row in found["items"]] == ["合成 太郎", "合成 次郎", "別姓 花子", "未連携 さくら"]
        # The waiting count equals the inbox count of the same room, and the shared room is not added to anyone.
        inbox = followup_items.count_summary(view, {1})
        assert rows["合成 太郎"]["waiting"] == sum(inbox["counts"].values()) == 1
        assert rows["合成 次郎"]["waiting"] == 0 and rows["合成 次郎"]["complete"] is True
        assert found["totals"]["waiting"] == 1 and found["totals"]["waiting_people"] == 1
        # Same family name: the room goes beside the name; other residents keep their plain name.
        assert rows["合成 太郎"]["display_name"] == "合成 太郎（101）"
        assert rows["別姓 花子"]["display_name"] == "別姓 花子"
        # An incomplete fetch with no item is not a zero, and the hospital stay is named.
        assert rows["別姓 花子"]["complete"] is False and rows["別姓 花子"]["absence_kind"] == "hospital"
        assert all(cell["state"] == "incomplete" for cell in rows["別姓 花子"]["days"])
        # An unlinked resident has no count at all.
        assert rows["未連携 さくら"]["state"] == "unlinked" and rows["未連携 さくら"]["waiting"] is None
        south = found["units"][1]
        assert (south["residents"], south["absent"], south["uncounted"]) == (1, 1, 1)
        assert found["units"][2]["uncounted"] == 1
        # The resident whose room lies outside the session is only a number.
        assert found["outside"] == 1
        assert "外部 一郎" not in str(found) and rows.keys().isdisjoint({"外部 一郎"})
        full = facility_board.facility_board(view, db, facility, None, now=NOW)
        assert full["outside"] == 0 and {row["name"]: row["waiting"] for row in full["items"]}["外部 一郎"] == 3
        picked = facility_board.facility_board(view, db, facility, None, now=NOW,
                                               patient_ids={people["合成 太郎"]})
        assert [row["name"] for row in picked["items"]] == ["合成 太郎"] and picked["not_selected"] == 4
    finally:
        view.close()
        db.close()


def test_facility_summaries_share_the_board_counts_and_name_only_visible_rooms(tmp_path):
    import mcs_local_chat

    view, db, facility, _ = _scenario(tmp_path)
    try:
        queries = []
        view.db.set_trace_callback(queries.append)
        db.set_trace_callback(queries.append)
        summary = facility_board.facility_summaries(view, db, {1, 2, 3, 9}, now=NOW)
        # The trace includes the sqlite_master lookup as well as reads of the marks themselves.
        assert any("followup_items" in sql for sql in queries)
        assert any("patient_absences" in sql for sql in queries)
        assert not any("patient_day_marks" in sql or "from visits" in sql.lower() for sql in queries)
        assert set(summary) == {"snapshot", "today", "items", "open_computed"}
        [item] = summary["items"]
        assert item["facility_id"] == facility
        assert (item["waiting"], item["waiting_people"], item["uncounted"], item["outside"]) == (1, 1, 2, 1)
        assert sorted(item["project_ids"]) == [1, 2, 3]
        # The audit subject includes every visible source room. The directory logs their count.
        _, projects, _ = mcs_local_chat.read_subject("facility-board", "", summary)
        assert sorted(projects) == [1, 2, 3]
        queries.clear()
        board = facility_board.facility_board(view, db, facility, {1, 2, 3, 9}, now=NOW)
        assert any("from patient_day_marks" in sql.lower() for sql in queries)
        assert any("from visits" in sql.lower() for sql in queries)
        assert summary["today"] == board["today"] == TODAY
        assert all(item[key] == value for key, value in board["totals"].items())
        _, projects, _ = mcs_local_chat.read_subject("facility-board", f"facility={facility}", board)
        assert sorted(projects) == [1, 2, 3]
    finally:
        view.close()
        db.close()


def test_facility_board_without_the_item_table_never_reports_zero(tmp_path):
    view, db, facility, _ = _scenario(tmp_path, drop_items=True)
    try:
        found = facility_board.facility_board(view, db, facility, None, now=NOW)
        assert found["open_computed"] is False
        assert all(row["waiting"] is None for row in found["items"])
        assert found["totals"]["uncounted"] == found["totals"]["residents"] == 5
        assert found["totals"]["waiting_people"] == 0
        summary = facility_board.facility_summaries(view, db, None, now=NOW)
        assert summary["open_computed"] is False
        assert summary["items"][0]["uncounted"] == 5
    finally:
        view.close()
        db.close()


def test_facility_summary_requires_count_reads_and_audit_but_not_detail_reads(tmp_path):
    import sqlite3
    from types import SimpleNamespace
    from unittest.mock import ANY, patch

    import homecare_visits
    import mcs_local_chat
    import patient_board

    view, db, facility, _ = _scenario(tmp_path)
    server = SimpleNamespace(snapshot=view.path, homecare=tmp_path / "homecare.db",
                             allowed={1, 2, 3, 9}, tailnet_host="synthetic.invalid")
    view.close()
    db.close()

    def read(query="", *, logged=True):
        handler = mcs_local_chat.ChatHandler.__new__(mcs_local_chat.ChatHandler)
        with (patch.object(handler, "server", server, create=True),
              patch.object(handler, "_audit", return_value=logged),
              patch.object(handler, "_json") as sent):
            handler._mcs("facility-board", query)
            sent.assert_called_once()
            return sent.call_args.args

    with patch.object(patient_board, "time", SimpleNamespace(time=lambda: NOW)):
        healthy = read()
        assert healthy[0] == 200 and healthy[1]["items"][0]["waiting"] == 1
        with patch.object(homecare_visits, "next_planned", side_effect=sqlite3.OperationalError):
            assert read() == healthy
            assert read(f"facility={facility}") == (503, {"error": "snapshot_unavailable"})
            assert read(logged=False) == (503, {"error": "access_log_unavailable"})
        with patch.object(patient_board, "table_exists", side_effect=sqlite3.OperationalError) as lookup:
            assert read() == (503, {"error": "snapshot_unavailable"})
            lookup.assert_called_once_with(ANY, "followup_items")


def test_facility_board_route_validates_its_arguments(tmp_path):
    import pytest

    import mcs_local_chat

    view, db, facility, _ = _scenario(tmp_path)
    snapshot = view.path
    view.close()
    db.close()
    for query in ("facility=abc", "facility=0", "project=1"):
        with pytest.raises(ValueError):
            mcs_local_chat.response(snapshot, None, "facility-board", query, homecare_path=tmp_path / "homecare.db")
    with pytest.raises(ValueError, match="bad_arguments"):
        mcs_local_chat.response(snapshot, None, "board", f"facility={facility}", homecare_path=tmp_path / "homecare.db")
    with pytest.raises(ValueError, match="bad_request"):
        mcs_local_chat.response(snapshot, None, "facility-board", f"facility={facility}", homecare_path=None)
    path = tmp_path / "homecare.db"
    board = mcs_local_chat.response(snapshot, {1, 2, 3, 9}, "facility-board", f"facility={facility}", homecare_path=path)
    assert board["facility"]["facility_id"] == facility and board["outside"] == 1
    summary = mcs_local_chat.response(snapshot, {1, 2, 3, 9}, "facility-board", "", homecare_path=path)
    assert [item["facility_id"] for item in summary["items"]] == [facility]
    # A restricted launch also excludes unlinked residents. An office user
    # choosing the very same rooms as a display filter can still see them.
    for launch, count in (({1, 2, 3, 9}, 3), (None, 4), (set(), 0)):
        selected = set() if launch == set() else {1, 2, 3, 9}
        board = mcs_local_chat.response(snapshot, selected, "facility-board", f"facility={facility}",
                                        homecare_path=path, launch_scope=launch)
        assert board["totals"]["residents"] == count
        assert board["outside"] == 5 - count and board["not_selected"] == 0
        assert ("未連携 さくら" in str(board)) == (launch is None)
        summary = mcs_local_chat.response(snapshot, selected, "facility-board", "", homecare_path=path,
                                          launch_scope=launch)
        assert summary["items"][0]["residents"] == count
    # A scope narrower than the launch needs its resolved patients, like the patient board.
    with pytest.raises(ValueError, match="bad_scope"):
        mcs_local_chat.response(snapshot, None, "facility-board", f"facility={facility}&scope=unit:1", homecare_path=path)
    # The read-only resident viewer has no ledger, so it never reaches this route.
    assert not mcs_local_chat.reader_route("api/facility-board", write=False)


def _bounded(tmp_path, residents):
    tmp_path.mkdir()
    view = _mcs(tmp_path, rooms=range(1, residents + 1), items={pid: 1 for pid in range(1, residents + 1)})
    db, registry, admin = _ledger(tmp_path)
    try:
        with db:
            facility, units = _facility(db)
            for pid in range(1, residents + 1):
                patient = _patient(db, registry, admin, f"合成 入居者{pid}")
                _reside(db, patient, facility, units[pid % 2], f"{pid:03d}", pid)
                _link(db, admin, patient, pid)
        mcs_queries, ledger_queries = [], []
        view.db.set_trace_callback(mcs_queries.append)
        db.set_trace_callback(ledger_queries.append)
        found = facility_board.facility_board(view, db, facility, None, now=NOW)
        view.db.set_trace_callback(None)
        db.set_trace_callback(None)
        assert len(found["items"]) == residents and found["totals"]["waiting"] == residents
        return len(mcs_queries), len(ledger_queries)
    finally:
        view.close()
        db.close()


def test_facility_board_reads_do_not_grow_with_the_residents(tmp_path):
    small = _bounded(tmp_path / "five", 5)
    large = _bounded(tmp_path / "thirty", 30)
    assert small == large
    assert large[0] <= 8 and large[1] <= 20


def test_held_and_inactive_rooms_show_no_counts_like_the_patient_directory(tmp_path):
    view = _mcs(tmp_path, rooms=(1, 5, 6), items={1: 1, 5: 2, 6: 4}, archived=(6,))
    db, registry, admin = _ledger(tmp_path)
    try:
        with db:
            facility, (north, _) = _facility(db)
            people = {}
            for name, room in (("合成 一", 1), ("合成 保留", 5), ("合成 終了", 6)):
                people[name] = _patient(db, registry, admin, name)
                _reside(db, people[name], facility, north, str(room))
                _link(db, admin, people[name], room)
            db.execute("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,created_at,hold_reason) "
                       "VALUES(5,500,'medical',0,'identity_changed')")
        for allowed in (None, {1, 5, 6}, {1, 5}):
            found = facility_board.facility_board(view, db, facility, allowed, now=NOW)
            rows = {row["name"]: row for row in found["items"]}
            assert rows["合成 一"]["waiting"] == 1
            held = rows["合成 保留"]
            assert held["state"] == "on_hold" and held["waiting"] is None and held["days"] == []
            if allowed is not None and 6 not in allowed:
                assert "合成 終了" not in rows and found["outside"] == 1
            else:
                assert rows["合成 終了"]["state"] == "on_hold" and rows["合成 終了"]["waiting"] is None
            assert found["totals"]["waiting"] == 1
    finally:
        view.close()
        db.close()


def test_a_count_from_an_incomplete_fetch_is_flagged_as_a_lower_bound(tmp_path):
    view, db, facility, _ = _scenario(tmp_path, incomplete=(1, 3))
    try:
        found = facility_board.facility_board(view, db, facility, {1, 2, 3, 9}, now=NOW)
        assert found["totals"]["waiting_people"] == 1 and found["totals"]["incomplete"] == 1
        [item] = facility_board.facility_summaries(view, db, {1, 2, 3, 9}, now=NOW)["items"]
        assert item["incomplete"] == 1
    finally:
        view.close()
        db.close()


def test_board_rows_carry_the_next_visit_and_name_kinds_in_the_shared_words(tmp_path):
    import local_chat_vocabulary
    import patient_board

    view, db, facility, people = _scenario(tmp_path)
    try:
        with db:
            admin = db.execute("SELECT min(staff_id) FROM staff").fetchone()[0]
            for visit_id, day, status in ((1, "2026-11-09", "planned"), (2, "2026-11-05", "planned"),
                                          (3, "2026-11-04", "cancelled"), (4, "2026-11-01", "planned")):
                db.execute("INSERT INTO visits(visit_id,patient_id,staff_id,kind,visit_date,start_time,status,created_at,updated_at)"
                           " VALUES(?,?,?,'pharmacy.home_visit',?,NULL,?,0,0)", (visit_id, people["合成 太郎"], admin, day, status))
        found = facility_board.facility_board(view, db, facility, {1, 2, 3, 9}, now=NOW)
        rows = {row["name"]: row for row in found["items"]}
        # The earliest planned visit from today on: a cancelled or past one is not next.
        assert rows["合成 太郎"]["next_visit"] == "2026-11-05"
        assert rows["合成 次郎"]["next_visit"] is None and rows["未連携 さくら"]["next_visit"] is None
        assert rows["合成 太郎"]["open"] == {"urgent": 1}
        # The patient board, the inbox titles and the browser vocabulary use one set of words for the kinds.
        words = local_chat_vocabulary.ITEM_KINDS
        assert {kind: title for kind, (title, _) in followup_items.KIND_TITLES.items()} == words
        assert local_chat_vocabulary.payload()["item_kinds"] == words
        board = patient_board.board(view, {1}, homecare_db=db, now=NOW)
        [item] = board["items"]
        assert item["status"].startswith(f"{words['urgent']}1") and item["next_visit"] == "2026-11-05"
    finally:
        view.close()
        db.close()


def test_a_resident_with_one_room_unread_is_never_a_known_zero(tmp_path):
    # Two personal rooms: room 1 has no open item, room 5 is held. The held room stays out of the count,
    # but it was not read, so the zero from room 1 alone is not a known count.
    view = _mcs(tmp_path, rooms=(1, 5), items={5: 2})
    db, registry, admin = _ledger(tmp_path)
    try:
        with db:
            facility, (north, _) = _facility(db)
            patient = _patient(db, registry, admin, "合成 二部屋")
            _reside(db, patient, facility, north, "101")
            _link(db, admin, patient, 1)
            _link(db, admin, patient, 5)
            db.execute("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,created_at,hold_reason) "
                       "VALUES(5,500,'medical',0,'identity_changed')")
        found = facility_board.facility_board(view, db, facility, None, now=NOW)
        [row] = found["items"]
        assert row["state"] == "ok" and row["waiting"] == 0
        assert row["complete"] is False and not facility_board._known(row)
        assert found["totals"]["uncounted"] == 1
        [summary] = facility_board.facility_summaries(view, db, None, now=NOW)["items"]
        assert summary["uncounted"] == 1 and summary["project_ids"] == [1]
    finally:
        view.close()
        db.close()


def test_a_resident_with_a_room_outside_the_session_is_never_a_known_zero(tmp_path):
    # Two personal rooms: room 1 (inside, no open item) and room 7 (outside, two open items). Room 7 is not read
    # and not named, so the zero from room 1 alone is not a known count.
    view = _mcs(tmp_path, rooms=(1, 7), items={7: 2})
    db, registry, admin = _ledger(tmp_path)
    try:
        with db:
            facility, (north, _) = _facility(db)
            patient = _patient(db, registry, admin, "合成 範囲跨ぎ")
            _reside(db, patient, facility, north, "101")
            _link(db, admin, patient, 1)
            _link(db, admin, patient, 7)
        found = facility_board.facility_board(view, db, facility, {1}, now=NOW)
        [row] = found["items"]
        assert row["state"] == "ok" and row["waiting"] == 0 and row["project_id"] == 1
        assert row["complete"] is False and not facility_board._known(row)
        assert found["totals"]["uncounted"] == 1 and found["outside"] == 0
        assert "project_ids" not in row and 7 not in [pid for item in found["items"] for pid in item.get("project_ids", [])]
        [summary] = facility_board.facility_summaries(view, db, {1}, now=NOW)["items"]
        assert summary["uncounted"] == 1 and summary["project_ids"] == [1]
        # Without a session limit both rooms are read and the count is known.
        [whole] = facility_board.facility_board(view, db, facility, None, now=NOW)["items"]
        assert whole["waiting"] == 2 and whole["complete"] is True
    finally:
        view.close()
        db.close()


def test_separate_personal_rooms_keep_jump_sources_and_share_one_visit(tmp_path):
    rooms = (31, 75, 89)
    view = _mcs(tmp_path, rooms=rooms, items={31: 1, 75: 1}, marks=[(pid, pid + 100) for pid in rooms])
    db, registry, admin = _ledger(tmp_path)
    try:
        with db:
            facility, (north, _) = _facility(db)
            patient = _patient(db, registry, admin, "合成 複数室")
            _reside(db, patient, facility, north, "101")
            for pid in rooms:
                _link(db, admin, patient, pid)
            db.execute("INSERT INTO visits(patient_id,kind,visit_date,status,note,created_at,updated_at) "
                       "VALUES(?, 'core.visit', ?, 'planned', '', 1, 1)", (patient, TODAY))
        stored = view.db.execute("SELECT project_id FROM patient_day_marks WHERE kind='post'")
        assert {mark[0] for mark in stored} == set(rooms)
        for allowed in (set(rooms), {75, 89}, {75}):
            with board_mark_reads(view.db) as fetched:
                [row] = facility_board.facility_board(view, db, facility, allowed, now=NOW)["items"]
            assert sorted(fetched) == [(pid, "urgent") for pid in sorted(allowed)]
            [summary] = facility_board.facility_summaries(view, db, allowed, now=NOW)["items"]
            assert set(summary["project_ids"]) == allowed and summary["waiting"] == row["waiting"]
            assert summary["incomplete"] == int(len(allowed) < len(rooms)) and summary["uncounted"] == 0
            assert row["status"].count("次回訪問") == 1
            marks = row["days"][-1]["marks"]
            [visit] = [mark for mark in marks if mark["kind"] == "visit"]
            assert visit["count"] == 1
            [urgent] = [mark for mark in marks if mark["kind"] == "urgent"]
            assert urgent["count"] == urgent["ref_count"] == len(allowed)
            assert row.get("multiple_channels", False) == (len(allowed) > 1)
            assert {(ref.get("project_id", row["project_id"]), ref["message_id"])
                    for ref in urgent["refs"]} == {(pid, pid + 100) for pid in allowed}
    finally:
        view.close()
        db.close()


def test_facility_detail_keeps_visits_without_the_daily_marks_table(tmp_path):
    view, db, facility, people = _scenario(tmp_path, drop_marks=True)
    try:
        with db:
            db.executemany("INSERT INTO visits(patient_id,kind,visit_date,status,note,created_at,updated_at) "
                           "VALUES(?, 'core.visit', ?, 'planned', '', 1, 1)",
                           [(people[name], TODAY) for name in ("合成 太郎", "未連携 さくら")])
        board = facility_board.facility_board(view, db, facility, None, now=NOW)
        rows = {row["name"]: row for row in board["items"]}
        assert board["computed"] is False
        assert rows["未連携 さくら"]["next_visit"] == rows["合成 太郎"]["next_visit"] == TODAY
        assert len(rows["合成 太郎"]["days"]) == 7
        assert [mark["kind"] for mark in rows["合成 太郎"]["days"][-1]["marks"]] == ["visit"]
    finally:
        view.close()
        db.close()


def test_facility_next_visit_needs_no_individual_mcs_room(tmp_path):
    view = _mcs(tmp_path, rooms=(), items={})
    db, registry, admin = _ledger(tmp_path)
    try:
        with db:
            facility, (north, _) = _facility(db)
            person = _patient(db, registry, admin, "合成 未連携")
            _reside(db, person, facility, north, "101")
            # An errand on the way, such as collecting money, is not the next visit.
            for kind, day, status in (("core.visit", "2026-11-02", "planned"), ("core.visit", TODAY, "cancelled"),
                                      ("pharmacy.task.collection", TODAY, "planned"),
                                      ("core.visit", "2026-12-01", "planned")):
                db.execute("INSERT INTO visits(patient_id,kind,visit_date,status,note,created_at,updated_at) "
                           "VALUES(?, ?, ?, ?, '', 1, 1)", (person, kind, day, status))
        found = facility_board.facility_board(view, db, facility, None, now=NOW)
        [row] = found["items"]
        assert row["next_visit"] == "2026-12-01" and row["waiting"] is None and row["state"] == "unlinked"
        assert facility_board.facility_board(view, db, facility, None, patient_ids=set(), now=NOW)["items"] == []
    finally:
        view.close()
        db.close()
