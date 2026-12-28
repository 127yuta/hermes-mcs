"""#1206: a core write, a printed day list or a route plan never reaches a patient outside the launch
scope, while the whole office (allowed=None) keeps every existing behavior — fully synthetic."""
from contextlib import closing
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_conditions as conditions
import homecare_contacts as contacts
import homecare_facilities as facilities
import homecare_files
import homecare_keypersons as keypersons
import homecare_links as links
import homecare_local_route as local_route
import homecare_messages
import homecare_records as records
import homecare_route as route
import homecare_store
import homecare_tasks
import homecare_visit_map as visit_map
import homecare_visits as visits
from homecare_testkit import confirm_place, day_route

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = "2026-06-10"


def _jpeg():
    """A minimal synthetic JPEG accepted by the file store."""
    out = bytearray(b"\xff\xd8")
    out += b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sos = b"\x01\x01\x00\x00\x3f\x00"
    out += b"\xff\xda" + (len(sos) + 2).to_bytes(2, "big") + sos
    out += b"\x11\x22\x33\xff\x00\x44\xff\xd9"
    return bytes(out)


@pytest.fixture
def world(db):
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    patients = {}
    for key, name, address in (("inside", "合成 中", "合成市中1-1"), ("outside", "合成 外", "合成市外2-2"),
                               ("unlinked", "合成 無", "合成市無3-3")):
        patients[key] = records.create(db, "patient", {"name": name, "phone": "000", "address": address},
                                       actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, patients["inside"], 11, actor=actor)
    links.link(db, patients["outside"], 12, actor=actor)
    return db, actor, patients


def _write(db, op, body, allowed):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=allowed, mcs_patients=lambda: [])


def _visit(db, actor, pid, start_time="10:00"):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": DAY, "start_time": start_time}, actor=actor)


def test_every_core_write_op_is_placed_in_exactly_one_scope_group():
    """A new op has to decide how its patient is found before it can be registered."""
    groups = [set(homecare_api._LINK_WRITES), set(homecare_api._WRITE_ROW_REFS),
              set(homecare_api._DIRECT_OR_NO_PATIENT_WRITES)]
    assert set().union(*groups) == set(homecare_api.WRITES)
    assert sum(len(group) for group in groups) == len(homecare_api.WRITES)


def test_direct_patient_writes_are_refused_outside_the_scope(world):
    db, actor, p = world
    for target in (p["outside"], p["unlinked"]):
        for op, body in (
                ("inference.start", {"patient": target, "id": 1, "purpose": "sample.sort"}),
                ("inference.cancel", {"patient": target, "run": "synthetic"}),
                ("condition.create", {"patient": target, "values": {"name": "合成疾患", "source": "other"}}),
                ("allergy.create", {"patient": target, "values": {"kind": "allergy", "cause": "合成薬"}}),
                ("allergy.none", {"patient": target, "kind": "allergy", "confirmed_on": DAY}),
                ("keyperson.create", {"patient": target, "values": {"name": "合成 家族"}}),
                ("visit.create", {"values": {"patient_id": target, "kind": "pharmacy.home_visit", "visit_date": DAY}}),
                ("message.create", {"values": {"channel": "patient", "patient_id": target, "body": "合成"}}),
                ("task.create", {"values": {"title": "合成", "patient_id": target}}),
                ("meeting.create", {"patient": target, "values": {}}),
                ("external-visit.create", {"values": {"patient_id": target}}),
                ("patient-preferences.update", {"patient": target, "values": {}}),
                ("patient-organization.link", {"values": {"patient_id": target}}),
                ("series.create", {"values": {"patient_id": target}}),
                ("residency.start", {"values": {"patient_id": target}}),
                ("absence.start", {"values": {"patient_id": target}}),
                ("team.assign", {"patient": target, "staff": actor, "role": "pharmacy.primary_pharmacist",
                                 "assignments": []}),
                ("keyperson.reorder", {"patient": target, "keypersons": []}),
                ("round.create", {"values": {"patient_ids": [p["inside"], target]}}),
                ("suggestion.propose", {"patient_id": target}),
                ("coverage.create", {"values": {"patient_id": target}}),
                ("contact.record", {"patient": target, "values": {}}),
                ("contact.text", {"patient": target, "values": {}}),
                ("communication.record", {"values": {"patient_id": target}}),
                ("workflow.start", {"patient": target, "expected_round": 0, "values": {"kind": "sample.steps"}}),
                ("received-document.record", {"values": {"patient_id": target, "kind": "sample.copy"}}),
                ("delivered-document.record", {"values": {"patient_id": target, "doc_kind": "pharmacy.emergency_contact_doc"}}),
                ("patient-tags.save", {"patient": target, "tag_ids": [1], "expected_revision": "4:"}),
                ("facility.import", {"values": {"residents": [{"patient_id": p["inside"]}, {"patient_id": target}]}})):
            with pytest.raises(ValueError, match="project_not_allowed"):
                _write(db, op, {"actor": actor, **body}, {11})
    assert not db.execute("SELECT 1 FROM patient_conditions").fetchone()
    assert not db.execute("SELECT 1 FROM patient_allergies").fetchone()
    assert not db.execute("SELECT 1 FROM patient_keypersons").fetchone()
    assert not db.execute("SELECT 1 FROM visits").fetchone()
    # 範囲内の患者と、事業所全体の起動では従来どおり書ける
    _write(db, "condition.create", {"actor": actor, "patient": p["inside"],
                                    "values": {"name": "合成疾患", "source": "other"}}, {11})
    _write(db, "condition.create", {"actor": actor, "patient": p["outside"],
                                    "values": {"name": "合成疾患", "source": "other"}}, None)
    assert db.execute("SELECT count(*) FROM patient_conditions").fetchone()[0] == 2


def test_writes_through_a_record_id_are_refused_outside_the_scope(world):
    db, actor, p = world
    out = p["outside"]
    condition = conditions.create_condition(db, out, {"name": "合成疾患", "source": "other"}, actor=actor)
    allergy = conditions.create_allergy(db, out, {"kind": "allergy", "cause": "合成薬", "source": "other"},
                                        actor=actor)
    keyperson = keypersons.create(db, out, {"name": "合成 家族"}, actor=actor)
    file = homecare_files.add(db, {"patient_id": out, "kind": "document", "title": "合成書類"}, _jpeg(), actor=actor)
    visit = _visit(db, actor, out)
    patient = records.get(db, "patient", out)
    with homecare_store.transaction(db):
        contact = contacts.record_tx(db, homecare_catalog.registry(["pharmacy"]), out, {
            "purpose": "core.other", "recipient_kind": "patient", "recipient_id": out, "channel": "phone",
            "direction": "out", "result": "absent", "contacted_at": DAY + "T09:00"}, actor=actor)
    refused = (
        ("contact.reverse", {"id": contact["contact_id"], "reason": "合成"}),
        ("visit-contact.record", {"visit": visit["visit_id"], "expected_version": visit["version"], "values": {}}),
        ("patient.update", {"id": out, "expected_version": patient["version"], "values": {"phone": "111"}}),
        ("condition.update", {"id": condition["condition_id"], "expected_version": condition["version"],
                              "values": {"name": "合成変更"}}),
        ("condition.end", {"id": condition["condition_id"], "expected_version": condition["version"],
                           "ended_on": DAY}),
        ("allergy.update", {"id": allergy["allergy_id"], "expected_version": allergy["version"],
                            "values": {"cause": "合成変更"}}),
        ("allergy.end", {"id": allergy["allergy_id"], "expected_version": allergy["version"]}),
        ("keyperson.update", {"id": keyperson["keyperson_id"], "expected_version": keyperson["version"],
                              "values": {"name": "合成 変更"}}),
        ("keyperson.deactivate", {"id": keyperson["keyperson_id"], "expected_version": keyperson["version"]}),
        ("file.withdraw", {"id": file["file_id"]}),
        ("visit_memo.add", {"visit": visit["visit_id"], "body": "合成メモ"}),
    )
    before = db.execute("SELECT max(event_id) FROM audit_events").fetchone()[0]
    for op, body in refused:
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, {"actor": actor, **body}, {11})
    assert db.execute("SELECT max(event_id) FROM audit_events").fetchone()[0] == before, "何も書かれない"
    assert records.get(db, "patient", out)["phone"] == "000"
    # 事業所全体の起動では従来どおり変えられる
    _write(db, "patient.update", {"actor": actor, "id": out, "expected_version": patient["version"],
                                  "values": {"phone": "111"}}, None)
    _write(db, "file.withdraw", {"actor": actor, "id": file["file_id"]}, None)
    assert records.get(db, "patient", out)["phone"] == "111"


def test_a_round_picks_only_residents_inside_the_scope(world):
    """Without ``patient_ids`` a round picks every active resident; a restricted launch picks only
    those inside its scope, so it never reaches past it through that choice."""
    db, actor, p = world
    facility = facilities.create_facility(db, {"name": "合成施設"}, actor=actor)["facility_id"]
    for pid in (p["inside"], p["outside"]):
        facilities.start_residency(db, {"patient_id": pid, "facility_id": facility, "started_on": "2026-06-01"},
                                   actor=actor)
    values = {"facility_id": facility, "round_date": DAY, "kind": "pharmacy.home_visit"}
    created = _write(db, "round.create", {"actor": actor, "values": dict(values)}, {11})
    assert [visit["patient_id"] for visit in created["record"]["visits"]] == [p["inside"]]
    assert not db.execute("SELECT 1 FROM visits WHERE patient_id=?", (p["outside"],)).fetchone()
    # 範囲外の入居者を含む巡回は、id経由の操作も拒否する
    other = _write(db, "round.create", {"actor": actor, "values": {**values, "start_time": "15:00"}}, None)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, "round.cancel", {"actor": actor, "id": other["record"]["round_id"],
                                    "expected_version": other["record"]["version"]}, {11})


def test_file_upload_is_refused_outside_the_scope(world):
    db, actor, p = world
    # Even unreadable content must fail at the scope gate before the image parser or file count.
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_files.add(db, {"patient_id": p["outside"], "kind": "document", "title": "合成書類"}, b"",
                           actor=actor, allowed={11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_files.add(db, {"patient_id": p["outside"], "kind": "document", "title": "合成書類"}, _jpeg(),
                           actor=actor, allowed={11})
    assert not db.execute("SELECT 1 FROM patient_files").fetchone()
    homecare_files.add(db, {"patient_id": p["inside"], "kind": "document", "title": "合成書類"}, _jpeg(),
                       actor=actor, allowed={11})
    homecare_files.add(db, {"patient_id": p["outside"], "kind": "document", "title": "合成書類"}, _jpeg(),
                       actor=actor)
    assert db.execute("SELECT count(*) FROM patient_files").fetchone()[0] == 2


def test_scope_check_holds_the_write_lock_until_the_write(world, tmp_path, monkeypatch):
    """範囲の確認と書込みを1つのトランザクションで行い、その間に連携解除などの別の書込みを挟ませない。"""
    db, actor, p = world
    raced = []
    checked = links.require_params_in_scope

    def check_then_race(db_, allowed, params):
        checked(db_, allowed, params)
        with closing(sqlite3.connect(tmp_path / "homecare.db", timeout=0)) as other:
            try:
                other.execute("BEGIN IMMEDIATE")
                other.execute("ROLLBACK")
                raced.append("interleaved")
            except sqlite3.OperationalError:
                raced.append("blocked")

    monkeypatch.setattr(links, "require_params_in_scope", check_then_race)
    _write(db, "condition.create", {"actor": actor, "patient": p["inside"],
                                    "values": {"name": "合成疾患", "source": "other"}}, {11})
    assert raced and set(raced) == {"blocked"}
    assert not db.in_transaction


def test_daily_output_prints_only_the_launch_scope(world):
    db, actor, p = world
    for pid in (p["inside"], p["outside"]):
        _visit(db, actor, pid)
    body = {"actor": actor, "report": "daily-visits", "format": "print", "scope": {"date": DAY}}
    restricted = _write(db, "output", dict(body), {11})
    assert restricted["count"] == 1 and restricted["rows"][0][1] == "合成 中"
    csv_answer = _write(db, "output", {**body, "format": "csv"}, {11})
    assert "合成 外" not in csv_answer.data.decode("utf-8-sig")
    assert _write(db, "output", dict(body), None)["count"] == 2


def test_route_plan_names_no_patient_outside_the_scope(world):
    db, actor, p = world
    for pid in (p["inside"], p["outside"]):
        confirm_place(db, actor, f"p-{pid}", DAY)
        _visit(db, actor, pid)
    planned = day_route(db, actor, DAY, allowed={11})
    assert planned["targets"] == 1 and [stop["patient_id"] for stop in planned["choices"]] == [p["inside"]]
    assert "合成 中" in str(planned) and "合成 外" not in str(planned)
    assert day_route(db, actor, DAY)["targets"] == 2


def test_route_plan_op_passes_the_launch_scope_and_stays_outside_a_transaction(world, monkeypatch):
    db, actor, _ = world
    seen = {}

    def plan(db_, settings, visit_date, **kwargs):
        seen.update(kwargs, in_transaction=db_.in_transaction)
        return {"stops": []}

    monkeypatch.setattr(route, "plan", plan)
    _write(db, "route.plan", {"actor": actor, "date": DAY}, {11})
    assert seen["allowed"] == {11} and seen["in_transaction"] is False
    assert homecare_api.WRITES["route.plan"]["transactional"] is False


def test_unroomed_patient_messages_and_tasks_stay_out_of_a_restricted_launch(world):
    """#1206: a row without a room is office-wide only when it names no patient either."""
    db, actor, p = world
    office = homecare_messages.create(db, {"channel": "general", "body": "合成の全体連絡"}, actor=actor)
    about = homecare_messages.create(db, {"channel": "patient", "patient_id": p["unlinked"], "body": "合成の患者連絡"},
                                     actor=actor)
    assert db.execute("SELECT project_id FROM tenant_messages WHERE message_id=?",
                      (about["message_id"],)).fetchone()[0] is None
    task = homecare_tasks.create(db, {"title": "合成の患者タスク", "patient_id": p["unlinked"]}, actor=actor)
    shown = {row["message_id"] for row in homecare_messages.listing(db, actor=actor, allowed_projects={11})["items"]}
    assert office["message_id"] in shown and about["message_id"] not in shown
    tasks = {row["task_id"] for row in homecare_tasks.listing(db, actor=actor, view="all",
                                                                         allowed_projects={11})["items"]}
    assert task["task_id"] not in tasks
    # 部屋のない行も、患者が範囲内の部屋につながれば見える（共有の施設部屋の入居者など）
    links.link(db, p["unlinked"], 13, actor=actor)
    shown = {row["message_id"] for row in homecare_messages.listing(db, actor=actor, allowed_projects={13})["items"]}
    assert about["message_id"] in shown
    assert task["task_id"] in {row["task_id"] for row in homecare_tasks.listing(db, actor=actor, view="all",
                                                                                 allowed_projects={13})["items"]}
    # 事業所全体では従来どおりすべて見える
    shown = {row["message_id"] for row in homecare_messages.listing(db, actor=actor)["items"]}
    assert {office["message_id"], about["message_id"]} <= shown
    assert task["task_id"] in {row["task_id"] for row in homecare_tasks.listing(db, actor=actor, view="all")["items"]}


def test_suggestions_list_only_candidates_whose_patient_is_in_scope(world):
    """候補一覧は採否の書込みと同じ規則: 患者付きの候補は患者が範囲内のときだけ、ページ分割の前に絞る。"""
    import homecare_suggestions as suggestions
    db, actor, p = world
    made = {}
    with homecare_store.transaction(db):
        for key, pid in (("inside", p["inside"]), ("outside", p["outside"]), ("none", None)):
            made[key] = suggestions.propose_tx(db, "visit.move", pid, {"op": "visit.update", "body": {}}, [],
                                               f"合成の重複キー {key}", mechanism="manual", actor=actor)["record"]

    def listed(allowed):
        items = homecare_api.read(db, "suggestions", {}, registry=REGISTRY, allowed=allowed,
                                  mcs_patients=lambda: [])["items"]
        return {item["suggestion_id"] for item in items}

    ids = {key: row["suggestion_id"] for key, row in made.items()}
    assert listed({11}) == {ids["inside"], ids["none"]}
    assert listed(None) == set(ids.values())
    # 連携を解除すると一覧からも消え、一覧に出るのに不採用が拒否される食い違いがない
    links.unlink(db, p["inside"], 11, actor=actor)
    assert listed({11}) == {ids["none"]}
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, "suggestion.reject", {"actor": actor, "id": ids["inside"], "expected_version": 1,
                                         "reason": "not_needed"}, {11})


def test_task_ids_without_a_room_follow_the_patient_scope(world):
    """一覧から隠した部屋なしのタスクは、IDを知っていても読めず変えられない（not_found）。"""
    db, actor, p = world
    task = homecare_tasks.create(db, {"title": "合成の患者タスク", "patient_id": p["unlinked"]}, actor=actor)
    tid, version = task["task_id"], task["version"]
    attempts = (
        lambda: homecare_tasks.detail(db, tid, actor=actor, allowed_projects={11}),
        lambda: homecare_tasks.comment(db, tid, "合成のコメント", actor=actor, allowed_projects={11}),
        lambda: homecare_tasks.update(db, tid, {"version": version, "title": "合成の変更"}, actor=actor,
                                      allowed_projects={11}),
        lambda: homecare_tasks.bulk_update(db, [{"task_id": tid, "version": version}], {"status": "done"},
                                           actor=actor, allowed_projects={11}),
    )
    for attempt in attempts:
        with pytest.raises(ValueError, match="not_found"):
            attempt()
    row = db.execute("SELECT title,status,version FROM tenant_tasks WHERE task_id=?", (tid,)).fetchone()
    assert tuple(row) == ("合成の患者タスク", task["status"], version)
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind LIKE 'tenant_task.comment%'").fetchone()
    # 患者が範囲内の部屋につながれば見える。事業所全体では従来どおり
    links.link(db, p["unlinked"], 13, actor=actor)
    assert homecare_tasks.detail(db, tid, actor=actor, allowed_projects={13})["task_id"] == tid
    assert homecare_tasks.detail(db, tid, actor=actor)["task_id"] == tid


@pytest.mark.parametrize("destination", ["patient", "facility", "round"])
def test_route_plan_rechecks_the_scope_before_answering(world, monkeypatch, destination):
    """訪問を選んだ後、計算の間に連携が解除されたら、その患者を含む結果を返さず監査にも残さない。"""
    db, actor, p = world
    target = f"p-{p['inside']}"
    if destination != "patient":
        fid = facilities.create_facility(db, {"name": "合成施設", "address": "合成市施設4"}, actor=actor)["facility_id"]
        facilities.start_residency(db, {"patient_id": p["inside"], "facility_id": fid, "started_on": DAY},
                                   actor=actor)
        target = f"f-{fid}"
    confirm_place(db, actor, target, DAY)
    if destination == "round":
        values = {"facility_id": fid, "round_date": DAY, "kind": "pharmacy.home_visit", "staff_id": actor}
        _write(db, "round.create", {"actor": actor, "values": values}, {11})
    else:
        _visit(db, actor, p["inside"])
    assert day_route(db, actor, DAY, allowed={11})["targets"] == 1
    calculate, audited = local_route.calculate, "SELECT count(*) FROM audit_events WHERE kind='route.plan'"
    before = db.execute(audited).fetchone()[0]

    def unlinked_meanwhile(*args):
        result = calculate(*args)
        links.unlink(db, p["inside"], 11, actor=actor)
        return result

    monkeypatch.setattr(local_route, "calculate", unlinked_meanwhile)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        day_route(db, actor, DAY, allowed={11})
    assert db.execute(audited).fetchone()[0] == before
    monkeypatch.setattr(local_route, "calculate", calculate)
    assert day_route(db, actor, DAY, allowed={11})["targets"] == 0


def test_route_residency_lookup_is_bounded_before_the_stop_limit(world, monkeypatch):
    db, actor, p = world
    fid = facilities.create_facility(db, {"name": "合成施設"}, actor=actor)["facility_id"]
    facilities.start_residency(db, {"patient_id": p["inside"], "facility_id": fid, "started_on": DAY}, actor=actor)
    if hasattr(db, "setlimit"):
        db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
    monkeypatch.setattr(visit_map, "patient_ids", lambda *args: {p["inside"], *range(100, 1200)})
    places = visit_map.targets(db, REGISTRY, actor, DAY, allowed=None, population="patients")
    assert list(places) == [f"f-{fid}"]


def test_every_non_transactional_write_checks_the_scope_before_its_handler(world, monkeypatch):
    """transactional=False の操作は書込みのトランザクションを開かずに run() へ入る。今後この形の操作が
    増えても、範囲外の患者を指定すれば処理の前に project_not_allowed で拒否されることを固定する。"""
    import pharmacy_api
    db, actor, p = world
    ops = [(table, op) for table in (homecare_api.WRITES, pharmacy_api.WRITES)
           for op, spec in table.items()
           if not spec["transactional"] and not (table is homecare_api.WRITES and op in homecare_api._LINK_WRITES)]
    assert ("route.plan" in {op for table, op in ops if table is homecare_api.WRITES}), "列挙が空になっていない"
    called = []
    for table, op in ops:
        monkeypatch.setitem(table[op], "handler", lambda *args, _op=op, **kwargs: called.append(_op))
    for table, op in ops:
        name = op if table is homecare_api.WRITES else f"pharmacy/{op}"
        for target in (p["outside"], p["unlinked"]):
            for body in ({"patient_id": target}, {"patient": target}, {"values": {"patient_id": target}}):
                with pytest.raises(ValueError, match="project_not_allowed"):
                    _write(db, name, {"actor": actor, "date": DAY, **body}, {11})
    assert called == [], "範囲外の患者では処理本体を呼ばない"
    # 範囲内の患者と事業所全体の起動では処理本体まで届く
    for table, op in ops:
        name = op if table is homecare_api.WRITES else f"pharmacy/{op}"
        _write(db, name, {"actor": actor, "date": DAY, "patient_id": p["inside"]}, {11})
        _write(db, name, {"actor": actor, "date": DAY, "patient_id": p["outside"]}, None)
    assert called == [op for _table, op in ops for _ in range(2)]
