"""Synthetic union of MCS rooms and the home-care patient register."""
import ledger
import local_chat_view
import mcs_view
import patient_directory


def test_people_unions_linked_register_and_mcs_rows_once(tmp_path, monkeypatch):
    import homecare_catalog
    import homecare_records
    import homecare_store
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    registry = homecare_catalog.registry(["pharmacy"])
    hc = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    admin = homecare_records.create(hc, "staff", {"name": "合成 管理者"}, actor=None, registry=registry)
    linked = homecare_records.create(hc, "patient", {"name": "合成 両方", "kana": "ゴウセイ リョウホウ", "phone": "000"}, actor=admin["staff_id"], registry=registry)
    homecare_records.create(hc, "patient", {"name": "合成 台帳のみ", "phone": "000"}, actor=admin["staff_id"], registry=registry)
    try:
        with store.db:
            for pid, name in ((1, "合成 両方"), (2, "合成 MCSのみ")):
                store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(?,?,?)",
                                 (pid, name, "complete"))
        with hc:
            hc.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,kind,actor_staff_id,at) VALUES(?,?,?,?,?,?)",
                       (linked["patient_id"], 1, "link", "patient_room", admin["staff_id"], 1000.0))
        snap = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots"))
        view = mcs_view.View(snap)
        try:
            found = patient_directory.people(view, None, hc)
            by_name = patient_directory.people(view, None, hc, query="ごうせい ﾘｮｳ １")
            # The MCS-only name is "合成 MCSのみ". Kana match across all three list orderings.
            query = "ｍｃｓﾉﾐ　２"
            assert [row["project_id"] for row in patient_directory.people(view, None, hc, query=query)["items"]] == [2]
            for sort in ("activity", "waiting", "name"):
                matches = local_chat_view.patients(view, None, query=query, sort=sort)
                assert [row["project_id"] for row in matches["items"]] == [2]
                assert not local_chat_view.patients(view, {1}, query=query, sort=sort)["items"]
            ranked = []
            activity = local_chat_view.directory_activity

            def capture_activity(*args, **kwargs):
                ranked.append(kwargs["matched"])
                return activity(*args, **kwargs)

            monkeypatch.setattr(local_chat_view, "directory_activity", capture_activity)
            waiting = patient_directory.people(view, None, hc, query=query, sort="waiting")
            assert [row["project_id"] for row in waiting["items"]] == [2]
            assert ranked == [[2]]
            by_id = patient_directory.people(view, None, hc, query="２")
            assert [row["patient_id"] for row in by_name["items"]] == [linked["patient_id"]]
            assert {row["key"] for row in by_id["items"]} == {"hc:2", "mcs:2"}
            assert len(homecare_records.patient_list(hc, query="ごうせい　ﾘｮｳ")) == 1
            scoped = patient_directory.people(view, {1}, hc, patient_ids={linked["patient_id"]})
            assert [row["key"] for row in scoped["items"]] == ["hc:1"]
            assert patient_directory.people(view, set(), hc, patient_ids=set())["items"] == []
        finally:
            view.close()
    finally:
        store.close()
        hc.close()
    rows = {row["name"]: row for row in found["items"]}
    assert len(rows) == 3
    assert rows["合成 両方"]["project_id"] == 1 and rows["合成 両方"]["mcs"] is True
    assert rows["合成 台帳のみ"]["mcs"] is False and rows["合成 台帳のみ"]["project_id"] is None
    assert rows["合成 MCSのみ"]["ledger"] is False
    assert found["counts"] == {"total": 3, "both": 1, "ledger_only": 1, "mcs_only": 1}


def test_people_hides_which_room_a_link_names_when_it_is_outside_the_scope(tmp_path):
    import homecare_catalog
    import homecare_records
    import homecare_store
    import mcs_local_chat
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    registry = homecare_catalog.registry(["pharmacy"])
    hc = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    admin = homecare_records.create(hc, "staff", {"name": "合成 管理者"}, actor=None, registry=registry)
    inside = homecare_records.create(hc, "patient", {"name": "合成 範囲内", "phone": "000"},
                                     actor=admin["staff_id"], registry=registry)
    outside = homecare_records.create(hc, "patient", {"name": "合成 範囲外", "phone": "000"},
                                      actor=admin["staff_id"], registry=registry)
    try:
        with store.db:
            for pid, name in ((1, "合成 範囲内"), (222, "合成 範囲外")):
                store.db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(?,?,?)",
                                 (pid, name, "complete"))
        with hc:
            for patient, pid in ((inside, 1), (outside, 222)):
                hc.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,kind,actor_staff_id,at) "
                           "VALUES(?,?,?,?,?,?)",
                           (patient["patient_id"], pid, "link", "patient_room", admin["staff_id"], 1000.0))
                hc.execute("INSERT INTO visits(patient_id,kind,visit_date,status,note,created_at,updated_at) "
                           "VALUES(?, 'core.visit', '2099-01-02', 'planned', '', 1, 1)", (patient["patient_id"],))
        snap = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots"))
        view = mcs_view.View(snap)
        try:
            found = patient_directory.people(view, {1}, hc)
            restricted = mcs_local_chat.response(snap, {1}, "people", "", homecare_path=tmp_path / "homecare.db",
                                                  launch_scope={1})
            assert [row["patient_id"] for row in restricted["items"] if row.get("next_visit")] == [inside["patient_id"]]
            assert all(row.get("next_visit") for row in found["items"])
            assert patient_directory.people(view, {1}, hc, query="222")["items"] == []
            assert patient_directory.people(view, None, hc, query="222")["items"][0]["name"] == "合成 範囲外"
            assert patient_directory.people(view, None, hc, query="22")["items"] == []
        finally:
            view.close()
    finally:
        store.close()
        hc.close()
    rows = {row["name"]: row for row in found["items"]}
    assert rows["合成 範囲内"]["linked_project_id"] == 1 and rows["合成 範囲内"]["link_kind"] == "patient_room"
    hidden = rows["合成 範囲外"]
    assert hidden["mcs_state"] == "out_of_scope" and hidden["mcs"] is False
    assert hidden["project_id"] is None and hidden["linked_project_id"] is None and hidden["link_kind"] is None
    assert found["counts"]["mcs_only"] == 0


def test_directory_dates_match_next_planned_for_visible_patients():
    import sqlite3
    from contextlib import closing
    import homecare_visits

    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE visits(visit_id INTEGER PRIMARY KEY, patient_id INTEGER, "
                   "visit_date TEXT, start_time TEXT, status TEXT, kind TEXT NOT NULL DEFAULT 'pharmacy.home_visit')")
        db.executemany("INSERT INTO visits(patient_id,visit_date,start_time,status) VALUES(?,?,?,?)", [
            (1, "2026-01-01", None, "planned"), (1, "2026-01-02", None, "planned"),
            (1, "2026-01-02", "09:00", "planned"), (2, "2026-01-02", None, "cancelled"),
            (2, "2026-01-03", None, "done"), (3, "2026-01-04", None, "planned"),
            (2001, "2026-01-05", None, "planned")])
        db.executemany("INSERT INTO visits(patient_id,visit_date,start_time,status,kind) VALUES(?,?,?,'planned',?)", [
            (1, "2026-01-02", "08:00", "pharmacy.task.collection"),
            (2, "2026-01-03", None, "pharmacy.task.bereavement"),
            (2001, "2026-01-03", "10:00", "pharmacy.task.contract")])
        today = "2026-01-02"
        planned = homecare_visits.next_planned(db, today)
        assert planned[1]["start_time"] == "09:00"
        assert 2 not in planned
        assert planned[2001]["visit_date"] == "2026-01-05"
        assert homecare_visits.next_planned_dates(db, today, []) == {}
        visible = [1, 2, *range(4, 2002)]
        assert homecare_visits.next_planned_dates(db, today, visible) == {
            pid: planned[pid]["visit_date"] for pid in (1, 2001)}
