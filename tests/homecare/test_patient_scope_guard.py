"""Restricted launches refuse patient-specific endpoints for patients outside their scope (#1147)."""
import pytest

import homecare_api
import homecare_files
import homecare_links as links
import homecare_catalog
import homecare_records as records
import homecare_store
import homecare_visits as visits
from rx_testkit import historical

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _jpeg():
    """A minimal synthetic JPEG accepted by the file store."""
    out = bytearray(b"\xff\xd8")
    out += b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sos = b"\x01\x01\x00\x00\x3f\x00"
    out += b"\xff\xda" + (len(sos) + 2).to_bytes(2, "big") + sos
    out += b"\x11\x22\x33\xff\x00\x44\xff\xd9"
    return bytes(out)


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _staff(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor, name="合成 花子", kana="ゴウセイ ハナコ"):
    return records.create(db, "patient", {"name": name, "kana": kana, "phone": "000-0000-0000"},
                          actor=actor, registry=REGISTRY)["patient_id"]


ROOMS = [{"project_id": 11, "patient_name": "合成 中", "project_type": "patient"},
         {"project_id": 12, "patient_name": "合成 外", "project_type": "patient"},
         {"project_id": 13, "patient_name": None, "project_type": "patient"}]


def _read(db, route, params, allowed):
    return homecare_api.read(db, route, params, registry=REGISTRY, allowed=allowed,
                             mcs_patients=lambda: ROOMS)


def _write(db, op, body, allowed):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=allowed,
                              mcs_patients=lambda: ROOMS)


@pytest.fixture
def linked(db):
    """A patient linked to project 11, another to 12, and one unlinked."""
    actor = _staff(db)
    inside, outside, unlinked = (_patient(db, actor, name=n, kana=k) for n, k in
                                 (("合成 中", "ゴウセイ ナカ"), ("合成 外", "ゴウセイ ソト"), ("合成 無", "ゴウセイ ム")))
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    return {"actor": actor, "inside": inside, "outside": outside, "unlinked": unlinked}


def test_direct_patient_reads_follow_the_launch_scope(db, linked):
    scope, other = {11}, {12}
    answer = _read(db, "visits", {"patient": str(linked["inside"])}, scope)
    assert "items" in answer
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "visits", {"patient": str(linked["outside"])}, scope)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "visits", {"patient": str(linked["unlinked"])}, scope)
    # 全体事業所（allowed=None）では従来どおり全員に届く
    assert "items" in _read(db, "visits", {"patient": str(linked["outside"])}, None)
    # 反対側のスコープからは中・外が入れ替わる
    assert "items" in _read(db, "visits", {"patient": str(linked["outside"])}, other)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "visits", {"patient": str(linked["inside"])}, other)


def test_malformed_and_missing_ids_keep_the_endpoints_own_answers(db, linked):
    with pytest.raises(ValueError, match="bad_request|not_found"):
        _read(db, "visits", {"patient": "abc"}, {11})
    with pytest.raises(ValueError, match="bad_request|not_found"):
        _read(db, "visits", {}, {11})


def test_writes_follow_the_same_launch_scope(db, linked):
    """#1206: the write side refuses an out-of-scope patient too (tests/homecare/test_core_write_scope.py)."""
    version = records.get(db, "patient", linked["outside"])["version"]
    body = {"actor": linked["actor"], "id": linked["outside"], "expected_version": version, "values": {"phone": "111"}}
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, "patient.update", dict(body), {11})
    assert _write(db, "patient.update", dict(body), None) is not None


def test_held_room_does_not_grant_clinical_access(db, linked):
    db.execute("""INSERT INTO mcs_patient_channels(project_id, karte_id, project_type, created_at, hold_reason)
                  VALUES(11, 11, 'patient', 0, 'inactive')""")
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "visits", {"patient": str(linked["inside"])}, {11})


def test_register_and_sheet_keep_link_decisions_but_no_clinical_details(db, linked):
    for subject in ("outside", "unlinked"):
        pid = linked[subject]
        for route in ("sheet", "patient"):
            answer = _read(db, route, {"patient": str(pid), "register": "1", "profile": "1"}, {11})
            assert answer["clinical_restricted"] and answer["patient"]["patient_id"] == pid
            assert set(answer["patient"]) <= {"patient_id", "version", "name"}
            assert not ({"team", "files", "modules", "recent_visits", "absences", "register"} & answer.keys())
        assert "history" in answer and "candidates" in answer
    inside = _read(db, "patient", {"patient": str(linked["inside"]), "register": "1"}, {11})
    assert "pharmacy/prescriptions" in inside["register"]


def test_file_serving_is_refused_outside_the_scope(db, linked, monkeypatch):
    pid_in, pid_out = linked["inside"], linked["outside"]
    actor = linked["actor"]
    record_in = homecare_files.add(db, {"patient_id": pid_in, "kind": "document", "title": "合成書類"},
                                   _jpeg(), actor=actor)
    record_out = homecare_files.add(db, {"patient_id": pid_out, "kind": "document", "title": "合成書類"},
                                    _jpeg(), actor=actor)
    answer = _read(db, "file", {"id": str(record_in["file_id"]), "actor": str(actor)}, {11})
    assert answer is not None
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "file", {"id": str(record_out["file_id"]), "actor": str(actor)}, {11})

    read_content = homecare_files.read_verified

    def unlink_while_reading(*args):
        content = read_content(*args)
        links.unlink(db, pid_in, 11, actor=actor)
        return content

    monkeypatch.setattr(homecare_files, "read_verified", unlink_while_reading)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "file", {"id": str(record_in["file_id"]), "actor": str(actor)}, {11})


def test_pharmacy_endpoints_follow_the_guard_through_the_core_dispatch(db, linked):
    actor = linked["actor"]
    # 処方をスコープ外の患者に作り、直接キーと間接キーの両方で拒否を確かめる
    rx_body = {"actor": actor,
               "values": {"patient_id": linked["outside"], "issued_on": "2026-01-01",
                          "lines": [{"drug_name": "合成薬"}]}}
    rx = historical(db, rx_body["values"], actor=actor)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "pharmacy/prescriptions", {"patient": str(linked["outside"])}, {11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "pharmacy/visit-candidates", {"prescription_id": str(rx["prescription_id"])}, {11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "pharmacy/coverages", {"patient": str(linked["outside"])}, {11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "pharmacy/previsit-sheet", {"patient": str(linked["outside"])}, {11})


def test_scope_enforcement_is_silent_for_office_wide_launches(db, linked):
    # allowed=None ではガードは何もしない（コストも拒否もゼロ）
    for route, params in (("visits", {"patient": str(linked["outside"])}),
                          ("pharmacy/previsit-sheet", {"patient": str(linked["outside"])})):
        try:
            _read(db, route, params, None)
        except ValueError as error:
            assert "project_not_allowed" not in str(error)


def test_all_clinical_routes_reject_direct_references_before_dispatch(db, linked):
    import pharmacy_api
    routes = {route for route, spec in homecare_api.READS.items() if spec["subject"] != "self"}
    routes.update(f"pharmacy/{route}" for route in pharmacy_api.READS)
    for route in sorted(routes):
        for keys in (("patient",), ("patient_id",), ("patient", "patient_id")):
            with pytest.raises(ValueError, match="project_not_allowed"):
                _read(db, route, {key: str(linked["outside"]) for key in keys}, {11})


def test_no_pharmacy_read_route_returns_an_out_of_scope_patients_data(db, linked):
    """The structural completion check of #1147: every pharmacy read route is probed through the core
    dispatch with the out-of-scope patient's id in both direct keys. A route that answers at all must
    not have that id anywhere in its answer — the central guard fires before dispatch, so this holds
    however the route shapes its parameters."""
    import json as _json
    import pharmacy_api
    outside = str(linked["outside"])
    leaked, answered, unprobeable = [], [], {}
    for route in sorted(pharmacy_api.READS):
        try:
            answer = _read(db, f"pharmacy/{route}", {"patient": outside, "patient_id": outside}, {11})
        except ValueError:
            continue  # project_not_allowed か経路自身の検証 — どちらでも漏れない
        except Exception as error:
            unprobeable[route] = type(error).__name__  # 患者と無関係な失敗は漏れの見逃しに化けるので黙って飛ばさない
            continue
        answered.append(route)
        if outside in _json.dumps(answer, default=str):
            leaked.append(route)
    assert leaked == []
    assert unprobeable == {}
    # 少なくとも患者キーを持つ代表経路がプローブで成功応答を返していないことを固定する
    assert not {"prescriptions", "previsit-sheet", "coverages"} & set(answered)


def test_no_core_read_route_returns_an_out_of_scope_patients_data(db, linked):
    """The same structural probe for the core reads: every route outside the scope-aware exemption set
    is called through the dispatch with the out-of-scope patient in both direct keys."""
    import json as _json
    outside = str(linked["outside"])
    leaked, unprobeable = [], {}
    for route in sorted(homecare_api.READS):
        if homecare_api.READS[route]["subject"] == "self":
            continue
        try:
            answer = _read(db, route, {"patient": outside, "patient_id": outside}, {11})
        except ValueError:
            continue
        except Exception as error:
            unprobeable[route] = type(error).__name__
            continue
        if outside in _json.dumps(answer, default=str):
            leaked.append(route)
    assert leaked == []
    assert unprobeable == {}


def test_every_read_route_declares_its_subject():
    """The fail-closed registration of #1147 item 2: a read without a subject declaration cannot register,
    an unknown subject is refused, and every registered read of the core and the modules carries one that
    describe() publishes (#1206)."""
    import pharmacy_api
    import homecare_registry
    with pytest.raises(TypeError):
        homecare_registry.read(lambda db, params, ctx: None)
    with pytest.raises(ValueError, match="unknown read subject"):
        homecare_registry.read(lambda db, params, ctx: None, subject="everything")
    for route, spec in sorted(homecare_api.READS.items()):
        assert spec["subject"] in homecare_registry.SUBJECTS, route
    for route, spec in sorted(pharmacy_api.READS.items()):
        assert spec["subject"] in homecare_registry.SUBJECTS, route
    described = homecare_registry.describe(homecare_api.READS, {})
    assert all("subject" in spec for spec in described["reads"].values())


def test_self_scoped_reads_are_exactly_the_scrubbing_register_and_collab_routes():
    """``self`` skips the central refusal, so the set is pinned: adding one is a conscious, reviewed decision."""
    import pharmacy_api
    assert {route for route, spec in homecare_api.READS.items() if spec["subject"] == "self"} == {
        "patient", "patients", "sheet", "patient-workspace", "linked", "link-candidates", "mcs-context", "scope",
        "tasks", "task", "patient-collab", "messages", "message", "professional-candidates"}
    # A module's clinical data never reaches outside the launch scope on its own.
    assert not {route for route, spec in pharmacy_api.READS.items() if spec["subject"] == "self"}


def test_indirect_id_reads_follow_the_same_rule(db, linked):
    """Record-id references resolve to their patient: prescription, visit, absence and copy review."""
    actor = linked["actor"]
    rx = historical(db, {"patient_id": linked["outside"], "issued_on": "2026-01-01",
                            "lines": [{"drug_name": "合成薬"}]}, actor=actor)
    visit = visits.create(db, REGISTRY, {"patient_id": linked["outside"], "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-11-24", "staff_id": actor}, actor=actor)
    absence = homecare_api.write(db, "absence.start",
                                 {"actor": actor, "values": {"patient_id": linked["outside"], "kind": "hospital",
                                                             "started_on": "2026-11-20"}},
                                 registry=REGISTRY, allowed=None, mcs_patients=lambda: ROOMS)["record"]
    for body in ({"id": rx["prescription_id"]}, {"values": {"patient_id": linked["outside"]}},
                 {"values": {"patient_id": linked["inside"], "copied_from": rx["prescription_id"]}}):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, "pharmacy/prescription.preview", body, {11})
    probes = (
        ("pharmacy/prescription-copy", {"id": str(rx["prescription_id"]), "format": "full"}),
        ("pharmacy/visit-candidates", {"prescription_id": str(rx["prescription_id"])}),
        ("pharmacy/episodes", {"visit": str(visit["visit_id"])}),
        ("history/visit", {"id": str(visit["visit_id"])}),
        ("visit-move-preview", {"id": str(visit["visit_id"])}),
        ("visit-move-slots", {"id": str(visit["visit_id"])}),
        ("visit-batches", {"visit": str(visit["visit_id"])}),
        ("absence-visits", {"absence": str(absence["absence_id"])}),
    )
    for route, params in probes:
        with pytest.raises(ValueError, match="project_not_allowed"):
            _read(db, route, params, {11})
    # スコープ内患者の同じ参照は通ること（誤拒否がないこと）を処方で確認
    rx_in = historical(db, {"patient_id": linked["inside"], "issued_on": "2026-01-01",
                            "lines": [{"drug_name": "合成薬"}]}, actor=actor)
    answer = _read(db, "pharmacy/prescription-copy", {"id": str(rx_in["prescription_id"]), "format": "full"}, {11})
    assert answer is not None

def test_office_wide_patient_lists_are_filtered_to_the_launch_scope(db, linked):
    """#1206: office-wide patient-row lists drop every out-of-scope row in a restricted launch,
    while the whole office keeps them all. Rows exist for both patients, so a missing filter shows."""
    import pharmacy_cooperation as cooperation
    actor = linked["actor"]
    for pid in (linked["inside"], linked["outside"]):
        historical(db, {"patient_id": pid, "issued_on": "2026-01-01",
                                  "lines": [{"drug_name": "合成薬"}]}, actor=actor)
        cooperation.save_enrollment(db, {"patient_id": pid, "status": "active"}, actor=actor)
        cooperation.create_case(db, {"patient_id": pid, "status": "reported", "requested_at": "2026-01-04T09:00:00+09:00",
                                     "reported_at": "2026-01-04T11:00:00+09:00",
                                     "service_category": "emergency_1", "time_band": "night",
                                     "physician_requested": True, "physician_name": "合成"}, actor=actor)
        cooperation.save_contact(db, {"patient_id": pid, "received_at": "1月4日 9時",
                                      "caller_kind": "patient", "subject": "合成相談", "response_kind": "advice"},
                                 actor=actor)
        cooperation.save_incident(db, {"patient_id": pid, "incident_kind": "near_miss",
                                       "occurred_at": "1月4日 10時", "scene": "mcs", "summary": "合成の文面"}, actor=actor)
    scoped = {11}
    inside, outside = linked["inside"], linked["outside"]

    for route in ("pharmacy/missing-starts", "pharmacy/pending-periods", "pharmacy/usage-review"):
        rows = _read(db, route, {}, scoped)["items"]
        assert rows and all(row["patient_id"] == inside for row in rows), route
        office_rows = _read(db, route, {}, None)["items"]
        assert {row["patient_id"] for row in office_rows} == {inside, outside}, route

    for route in ("pharmacy/cooperation/cases", "pharmacy/cooperation/incidents",
                  "pharmacy/cooperation/enrollments", "pharmacy/cooperation/contacts"):
        rows = _read(db, route, {}, scoped)["items"]
        assert rows and all(row["patient_id"] == inside for row in rows), route
        office_rows = _read(db, route, {}, None)["items"]
        assert {row["patient_id"] for row in office_rows} == {inside, outside}, route

    assert _read(db, "pharmacy/cooperation/contacts", {"offset": "1"}, scoped)["items"] == []
    settlement = _read(db, "pharmacy/cooperation/settlement", {"month": "2026-01"}, scoped)
    assert settlement["items"] and all(row["patient_id"] == inside for row in settlement["items"])
    assert settlement["case_count"] == len(settlement["items"])
    office_settlement = _read(db, "pharmacy/cooperation/settlement", {"month": "2026-01"}, None)
    assert {row["patient_id"] for row in office_settlement["items"]} == {inside, outside}

    # 範囲内に患者がいない起動では全経路が空を返す
    for route in ("pharmacy/missing-starts", "pharmacy/pending-periods", "pharmacy/usage-review",
                  "pharmacy/cooperation/cases", "pharmacy/cooperation/incidents",
                  "pharmacy/cooperation/enrollments", "pharmacy/cooperation/contacts"):
        assert _read(db, route, {}, {13})["items"] == [], route
    empty_settlement = _read(db, "pharmacy/cooperation/settlement", {"month": "2026-01"}, {13})
    assert empty_settlement["items"] == [] and empty_settlement["case_count"] == 0

    # 確認文・実績報告の写しは事業所全体の文書 — 制限した起動では一部だけの文書が全体に見えるため作らせない
    for kind in ("settlement", "performance_report"):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _read(db, "pharmacy/cooperation/template", {"kind": kind, "month": "2026-01"}, scoped)
    text_office = _read(db, "pharmacy/cooperation/template", {"kind": "settlement", "month": "2026-01"}, None)["text"]
    assert "合計 2件" in text_office
    # 患者単位の文書は範囲内なら従来どおり作れる
    plan = _read(db, "pharmacy/cooperation/template", {"kind": "plan_share", "patient": str(inside)}, scoped)
    assert plan["text"]


def test_holiday_prep_lists_drop_out_of_scope_rows(db, linked, monkeypatch):
    """#1206: holiday-prep and expected-overdue remove out-of-scope rows instead of blanking their names."""
    actor = linked["actor"]
    for pid in (linked["inside"], linked["outside"]):
        historical(db, {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成医院",
                                  "lines": [{"drug_name": "合成薬", "days": 28, "started_on": "2026-12-01"}]},
                             actor=actor)
    inside, outside = linked["inside"], linked["outside"]

    prep = _read(db, "pharmacy/holiday-prep", {"start": "2026-12-28", "end": "2027-01-04"}, {11})["prep"]
    assert [row["patient_id"] for row in prep["patients"]] == [inside]
    assert all(row.get("name") for row in prep["patients"])  # 範囲内の行は氏名つきのまま
    office = _read(db, "pharmacy/holiday-prep", {"start": "2026-12-28", "end": "2027-01-04"}, None)["prep"]
    assert {row["patient_id"] for row in office["patients"]} == {inside, outside}

    monkeypatch.setattr(visits, "site_today", lambda: "2027-01-10")
    overdue = _read(db, "pharmacy/expected-overdue", {}, {11})["overdue"]
    assert [row["patient_id"] for row in overdue["patients"]] == [inside]
    assert [row["patient_id"] for row in overdue["past_by_source"]] == [inside]
    monkeypatch.setattr(visits, "site_today", lambda: "2026-12-29")
    near = _read(db, "pharmacy/expected-overdue", {}, {11})["overdue"]
    assert [row["patient_id"] for row in near["upcoming"]] == [inside]
