"""予定の変更の履歴の読取り: 変わった項目だけ、束の種類、知らない列を落とさない — 完全合成。"""
import json

import pytest

import homecare_api
import homecare_catalog
import homecare_history
import homecare_records
import homecare_store
import homecare_visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    conn = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield conn
    conn.close()


@pytest.fixture
def world(db):
    actor = homecare_records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    return actor, pid


def _visit(db, actor, pid):
    return homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                 "visit_date": "2026-06-01", "start_time": "10:00", "status": "planned"},
                                  actor=actor)


def test_three_changes_newest_first_with_only_changed_fields(db, world):
    actor, pid = world
    visit = _visit(db, actor, pid)
    vid = visit["visit_id"] if isinstance(visit, dict) else visit
    homecare_visits.update(db, REGISTRY, vid, {"start_time": "11:00"}, expected_version=1, actor=actor)
    homecare_visits.update(db, REGISTRY, vid, {"note": "メモ"}, expected_version=2, actor=actor)
    homecare_visits.update(db, REGISTRY, vid, {"visit_date": "2026-06-02"}, expected_version=3, actor=actor)
    history = homecare_history.of_visit(db, vid)
    assert len(history["items"]) == 4  # create + 3 updates
    newest = history["items"][0]
    assert newest["fields"] == [{"field": "日付", "before": "2026-06-01", "after": "2026-06-02"}]
    note_change = history["items"][1]
    assert note_change["fields"] == [{"field": "備考", "changed": True}]
    assert history["items"][-1]["kind"] == "visit.create"
    assert all(item["actor"] == "合成 職員" for item in history["items"])


def test_unknown_columns_are_not_dropped(db, world):
    actor, pid = world
    visit = _visit(db, actor, pid)
    vid = visit["visit_id"] if isinstance(visit, dict) else visit
    # a column the screen does not know: appended as a later version's write would carry it (the table is append-only)
    import time
    db.execute("INSERT INTO audit_events(at,actor_staff_id,kind,entity_id,before_json,after_json) VALUES(?,?,?,?,?,?)",
               (time.time(), actor, "visit.update", vid,
                json.dumps({"visit_date": "2026-06-01", "future_column": "x"}),
                json.dumps({"visit_date": "2026-06-01", "future_column": "y"})))
    history = homecare_history.of_visit(db, vid)
    fields = history["items"][0]["fields"]
    names = [f["field"] for f in fields]
    assert "future_column" in names  # not dropped, shown under its column name
    assert fields[names.index("future_column")]["before"] == "x"


def test_patient_and_day_reads_and_no_writes(db, world):
    actor, pid = world
    visit = _visit(db, actor, pid)
    vid = visit["visit_id"] if isinstance(visit, dict) else visit
    homecare_visits.update(db, REGISTRY, vid, {"start_time": "09:00"}, expected_version=1, actor=actor)
    before = db.execute("SELECT count(*) AS n FROM audit_events").fetchone()["n"]
    patient_history = homecare_history.of_patient(db, pid)
    day_history = homecare_history.of_day(db, "2026-06-01")
    assert len(patient_history["items"]) == 2 and len(day_history["items"]) == 2
    after = db.execute("SELECT count(*) AS n FROM audit_events").fetchone()["n"]
    assert before == after  # reading writes nothing
    assert not homecare_history.of_day(db, "2026-06-02")["items"]
    assert not homecare_history.of_patient(db, pid + 99)["items"]


def test_batch_changes_carry_the_batch_kind(db, world):
    actor, pid = world
    import homecare_visit_batches
    result = homecare_visit_batches.apply(db, REGISTRY, "core.series", [
        {"op": "create", "values": {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                    "visit_date": "2026-06-03", "start_time": "10:00", "status": "planned"}}],
        actor=actor)
    batch_id = result["batch"]["batch_id"]
    vid = result["visits"][0]["visit_id"]
    history = homecare_history.of_visit(db, vid)
    batches = history["items"][-1].get("batches") or []
    assert batches and batches[0]["batch_id"] == batch_id
    assert batches[0]["kind_label"] == "繰り返しの生成"
    batch_view = homecare_history.of_batch(db, batch_id)
    assert batch_view["kind_label"] == "繰り返しの生成" and vid in batch_view["visits"]

    homecare_visits.update(db, REGISTRY, vid, {"start_time": "15:30", "note": "変更した備考"},
                           actor=actor, expected_version=1)
    first = homecare_history.of_patient(db, pid, limit=1)
    assert first["more"] and first["items"][0]["start_time"] == "15:30"
    assert "batches" not in first["items"][0] and "変更した備考" not in str(first)
    # A different device edits while this reader is moving to page two.
    homecare_visits.update(db, REGISTRY, vid, {"visit_date": "2026-06-04"}, actor=actor, expected_version=2)
    second = homecare_history.of_patient(db, pid, limit=1, offset=first["offset"], through=first["through"])
    assert not second["more"] and second["items"][0]["version"] == 1
    assert second["items"][0]["batches"] == batches
    assert not any(item["field"] == "備考" for item in second["items"][0]["fields"])


def test_history_routes_check_the_offset_like_other_lists(db, world):
    """負の数・数字でない値・空の offset は、他の一覧 API と同じ bad_request になる。"""
    actor, pid = world
    vid = _visit(db, actor, pid)["visit_id"]
    routes = {"history/visit": {"id": str(vid)}, "history/patient": {"patient": str(pid)},
              "history/day": {"date": "2026-06-01"}}
    for route, params in routes.items():
        for offset in ("-1", "abc", "", "1.5", str(10**9 + 1)):
            with pytest.raises(ValueError, match="^bad_request$"):
                homecare_api.read(db, route, {**params, "offset": offset}, registry=REGISTRY, mcs_patients=list)
        first = homecare_api.read(db, route, params, registry=REGISTRY, mcs_patients=list)
        assert len(first["items"]) == 1 and first["offset"] == 50
        later = homecare_api.read(db, route, {**params, "offset": "1"}, registry=REGISTRY, mcs_patients=list)
        assert later["items"] == [] and later["offset"] == 51
