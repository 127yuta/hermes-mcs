"""Restricted launches refuse patient-specific endpoints for patients outside their scope (#1147)."""
import pytest


import homecare_api
import homecare_files
import homecare_links as links
import homecare_catalog
import homecare_records as records
import homecare_store
import homecare_visits as visits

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
    # 臨床系経路（visits）で: スコープ内は読める、スコープ外とリンクなしは project_not_allowed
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


def test_writes_are_not_part_of_this_guard(db, linked):
    """The write side keeps its existing scope mechanisms (#1147 is about reads returning data);
    reconciling writes with the write-request scope recording is a separate design."""
    version = records.get(db, "patient", linked["outside"])["version"]
    answer = _write(db, "patient.update", {"actor": linked["actor"], "id": linked["outside"],
                                           "expected_version": version, "values": {"phone": "111"}}, {11})
    assert answer is not None


def test_the_register_stays_scope_aware_instead_of_refusing(db, linked):
    # 登録系は独自の scrubbing 設計（mcs_state）— ガードは拒否せず既存の答えを残す
    answer = _read(db, "patient", {"patient": str(linked["outside"])}, {11})
    assert answer["patient"]["patient_id"] == linked["outside"]


def test_file_serving_is_refused_outside_the_scope(db, linked, tmp_path):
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


def test_pharmacy_endpoints_follow_the_guard_through_the_core_dispatch(db, linked):
    actor = linked["actor"]
    # 処方をスコープ外の患者に作り、直接キーと間接キーの両方で拒否を確かめる
    rx_body = {"actor": actor,
               "values": {"patient_id": linked["outside"], "issued_on": "2026-01-01",
                          "lines": [{"drug_name": "合成薬"}]}}
    rx = _write(db, "pharmacy/prescription.create", rx_body, None)["record"]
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

def test_no_pharmacy_read_route_returns_an_out_of_scope_patients_data(db, linked):
    """The structural completion check of #1147: every pharmacy read route is probed through the core
    dispatch with the out-of-scope patient's id in both direct keys. A route that answers at all must
    not have that id anywhere in its answer — the central guard fires before dispatch, so this holds
    however the route shapes its parameters."""
    import json as _json
    import pharmacy_api
    outside = str(linked["outside"])
    leaked, answered = [], []
    for route in sorted(pharmacy_api.READS):
        try:
            answer = _read(db, f"pharmacy/{route}", {"patient": outside, "patient_id": outside}, {11})
        except ValueError:
            continue  # project_not_allowed か経路自身の検証 — どちらでも漏れない
        except Exception:
            continue  # 患者と無関係な必須引数の不足など — この試験の関心外
        answered.append(route)
        if outside in _json.dumps(answer, default=str):
            leaked.append(route)
    assert leaked == []
    # 少なくとも患者キーを持つ代表経路がプローブで成功応答を返していないことを固定する
    assert not {"prescriptions", "previsit-sheet", "coverages"} & set(answered)

def test_no_core_read_route_returns_an_out_of_scope_patients_data(db, linked):
    """The same structural probe for the core reads: every route outside the scope-aware exemption set
    is called through the dispatch with the out-of-scope patient in both direct keys."""
    import json as _json
    outside = str(linked["outside"])
    leaked = []
    for route in sorted(homecare_api.READS):
        if route in homecare_api._SCOPE_AWARE_READS:
            continue
        try:
            answer = _read(db, route, {"patient": outside, "patient_id": outside}, {11})
        except ValueError:
            continue
        except Exception:
            continue
        if outside in _json.dumps(answer, default=str):
            leaked.append(route)
    assert leaked == []


def test_indirect_id_reads_follow_the_same_rule(db, linked):
    """Record-id references resolve to their patient: prescription, visit, absence and copy review."""
    actor = linked["actor"]
    rx = _write(db, "pharmacy/prescription.create",
                {"actor": actor, "values": {"patient_id": linked["outside"], "issued_on": "2026-01-01",
                                            "lines": [{"drug_name": "合成薬"}]}}, None)["record"]
    visit = visits.create(db, REGISTRY, {"patient_id": linked["outside"], "kind": "pharmacy.home_visit",
                                         "visit_date": "2026-11-24", "staff_id": actor}, actor=actor)
    absence = homecare_api.write(db, "absence.start",
                                 {"actor": actor, "values": {"patient_id": linked["outside"], "kind": "hospital",
                                                             "started_on": "2026-11-20"}},
                                 registry=REGISTRY, allowed=None, mcs_patients=lambda: ROOMS)["record"]
    probes = (
        ("pharmacy/prescription-copy", {"id": str(rx["prescription_id"]), "format": "full"}),
        ("pharmacy/visit-candidates", {"prescription_id": str(rx["prescription_id"])}),
        ("pharmacy/episodes", {"visit": str(visit["visit_id"])}),
        ("history/visit", {"id": str(visit["visit_id"])}),
        ("visit-batches", {"visit": str(visit["visit_id"])}),
        ("absence-visits", {"absence": str(absence["absence_id"])}),
    )
    for route, params in probes:
        with pytest.raises(ValueError, match="project_not_allowed"):
            _read(db, route, params, {11})
    # スコープ内患者の同じ参照は通ること（誤拒否がないこと）を処方で確認
    rx_in = _write(db, "pharmacy/prescription.create",
                   {"actor": actor, "values": {"patient_id": linked["inside"], "issued_on": "2026-01-01",
                                               "lines": [{"drug_name": "合成薬"}]}}, None)["record"]
    answer = _read(db, "pharmacy/prescription-copy", {"id": str(rx_in["prescription_id"]), "format": "full"}, {11})
    assert answer is not None

