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


def test_restricted_admin_sees_devices_but_not_office_audit_reasons_or_output_details(db, world):
    actor, patient = world
    params = {"actor": str(actor)}
    homecare_store.audit(db, actor, "visit.cancel", 1, None, {"patient_id": patient, "reason": "合成の理由"})
    db.commit()
    assert "合成の理由" in str(homecare_api.read(db, "audit-log", params, registry=REGISTRY))
    for scope in ({101}, set()):
        for more in ({}, {"tab": "audit"}, {"tab": "output"}):
            with pytest.raises(ValueError, match="project_not_allowed"):
                homecare_api.read(db, "audit-log", {**params, **more}, registry=REGISTRY, allowed=scope)
        devices = homecare_api.read(db, "audit-log", {**params, "tab": "device"}, registry=REGISTRY, allowed=scope)
        assert devices["tab"] == "device" and "合成の理由" not in str(devices)


@pytest.mark.parametrize("field", ["offset", "through"])
def test_audit_log_rejects_values_beyond_sqlite_range(db, world, field):
    actor, _ = world
    for value in (str(2**63), "9" * 5000):
        with pytest.raises(ValueError, match="^bad_request$"):
            homecare_api.read(db, "audit-log", {"actor": str(actor), field: value}, registry=REGISTRY)


def test_audit_log_end_day_at_the_calendar_maximum_does_not_overflow(db, world):
    """Finding: end_day 9999-12-31 must not overflow datetime.date when the exclusive bound is computed."""
    actor, pid = world
    _visit(db, actor, pid)
    result = homecare_history.audit_log(db, end_day="9999-12-31")
    assert result["items"], "the visit write is far below the upper bound"
    bounded = homecare_history.audit_log(db, start_day="2026-06-01", end_day="9999-12-31")
    assert len(bounded["items"]) == len(result["items"])
    # A single-day range on the maximum day itself is valid and empty.
    assert homecare_history.audit_log(db, start_day="9999-12-31", end_day="9999-12-31")["items"] == []


def test_audit_kind_prefix_is_a_literal_prefix_not_a_like_pattern(db, world):
    """Finding: `%`/`_` inside the kind prefix must not widen the match as LIKE wildcards."""
    actor, pid = world
    _visit(db, actor, pid)
    prefix = homecare_history.audit_log(db, kind="visit.")
    assert prefix["items"], "the plain prefix still matches visit.create"
    # `v%.` is literal text no real kind starts with; as a LIKE pattern it matched every visit.* row.
    assert homecare_history.audit_log(db, kind="v%.")["items"] == []
    assert homecare_history.audit_log(db, kind="v_isit.")["items"] == []


def test_audit_pages_do_not_repeat_rows_when_new_events_arrive(db, world):
    """Finding: OFFSET paging of the audit tab repeats/skips rows as events append; the through cursor pins the boundary."""
    actor, pid = world
    for _day in range(3):
        _visit(db, actor, pid)
    first = homecare_history.audit_log(db, limit=2)
    assert len(first["items"]) == 2 and first["more"] and first["through"]
    first_ids = [item["event_id"] for item in first["items"]]
    # A new event arrives while the reader moves to the next page.
    _visit(db, actor, pid)
    second = homecare_history.audit_log(db, limit=2, offset=first["offset"] + len(first["items"]), through=first["through"])
    second_ids = [item["event_id"] for item in second["items"]]
    assert second_ids, "rows below the first page boundary are still returned"
    assert not set(first_ids) & set(second_ids), "no row appears on two pages"
    assert max(second_ids) <= min(first_ids), "page two continues strictly below page one"
    # A fresh first page still sees the new event.
    again = homecare_history.audit_log(db, limit=2)
    assert again["items"][0]["event_id"] > max(first_ids)


def test_output_and_device_tabs_pin_the_same_through_boundary(db, world):
    actor, pid = world
    import time
    now = time.time()
    with homecare_store.transaction(db):
        for index in range(3):
            db.execute(
                "INSERT INTO output_events(at,actor_staff_id,report,scope_json,format,fieldset,row_count) "
                "VALUES(?,?,?,?,?,?,?)", (now + index, actor, "合成帳票", "{}", "print", "standard", 1))
        db.execute(
            "INSERT INTO staff_devices(device_key,owner_key,label,mode,staff_id,changed_at) "
            "VALUES(?,?,?,?,?,?)", ("ab" * 32, "cd" * 32, "合成端末", "personal", actor, now))
        for index in range(3):
            db.execute(
                "INSERT INTO staff_device_events(device_key,mode,staff_id,source,at) VALUES(?,?,?,?,?)",
                ("ab" * 32, "personal", actor, "合成", now + index))
    for tab in ("output", "device"):
        first = homecare_history.audit_log(db, tab=tab, limit=2)
        assert len(first["items"]) == 2 and first["more"] and first["through"], tab
        with homecare_store.transaction(db):
            if tab == "output":
                db.execute(
                    "INSERT INTO output_events(at,actor_staff_id,report,scope_json,format,fieldset,row_count) "
                    "VALUES(?,?,?,?,?,?,?)", (now + 9, actor, "合成帳票", "{}", "print", "standard", 1))
            else:
                db.execute(
                    "INSERT INTO staff_device_events(device_key,mode,staff_id,source,at) VALUES(?,?,?,?,?)",
                    ("ab" * 32, "personal", actor, "合成", now + 9))
        key = "output_id" if tab == "output" else "event_id"
        first_ids = [item[key] for item in first["items"]]
        second = homecare_history.audit_log(
            db, tab=tab, limit=2, offset=first["offset"] + len(first["items"]), through=first["through"])
        second_ids = [item[key] for item in second["items"]]
        assert second_ids and not set(first_ids) & set(second_ids), tab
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


def test_audit_kind_labels_never_show_the_internal_code():
    assert homecare_history.kind_label("session.revoke_staff") == "全端末ログアウト"
    assert homecare_history.kind_label("allergy.create") == "アレルギーの登録"
    assert homecare_history.kind_label("import.mcs_patient.create") == "MCSの患者の登録"
    assert homecare_history.kind_label("pharmacy.prescription.void") == "処方の取消し"
    for unknown in ("synthetic.unheard_of", "nodot", "", None):
        assert homecare_history.kind_label(unknown) == "その他の操作"


def test_every_document_operation_has_a_name():
    """文書の操作は、内部の符号でも「その他の操作」でもない名前で監査ログに出る。"""
    names = {"create": "登録", "save": "保存", "generate": "生成", "confirm": "確定", "correct": "訂正",
             "correct_cancel": "訂正の取りやめ", "retarget": "担当者の変更", "withdraw": "取下げ", "provided": "提供の記録"}
    for verb, name in names.items():
        assert homecare_history.kind_label(f"document.{verb}") == f"文書の{name}"


def test_audit_kinds_sharing_a_name_are_one_choice_that_reads_them_all(db, world):
    """Two kinds this version cannot name are both 「その他の操作」: one choice, both read, no code on the list."""
    actor, pid = world
    _visit(db, actor, pid)
    for at, kind in ((5000.0, "synthetic.unheard_of"), (5001.0, "another.unknown_kind")):
        db.execute("INSERT INTO audit_events(at,actor_staff_id,kind,entity_id,before_json,after_json) VALUES(?,?,?,?,?,?)",
                   (at, actor, kind, 1, None, None))
    whole = homecare_history.audit_log(db)
    labels = [row["label"] for row in whole["kinds"]]
    assert labels.count("その他の操作") == 1 and len(labels) == len(set(labels))
    assert "synthetic.unheard_of" not in json.dumps(whole["kinds"], ensure_ascii=False)
    other = homecare_history.audit_log(db, label="その他の操作")
    assert sorted(row["kind"] for row in other["items"]) == ["another.unknown_kind", "synthetic.unheard_of"]
    visits = homecare_history.audit_log(db, label=homecare_history.kind_label("visit.create"))
    assert visits["items"] and {row["kind"] for row in visits["items"]} == {"visit.create"}
    assert homecare_history.audit_log(db, label="合成の存在しない種別")["items"] == []
    # The exact and prefix kinds keep working as before.
    assert [row["kind"] for row in homecare_history.audit_log(db, kind="synthetic.unheard_of")["items"]] == ["synthetic.unheard_of"]
    with pytest.raises(ValueError):
        homecare_history.audit_log(db, label="あ" * 81)
    # The browser's read gate lets the name through.
    import local_chat_homecare
    assert local_chat_homecare._read_params("audit-log", "kind_label=x")["kind_label"] == "x"
