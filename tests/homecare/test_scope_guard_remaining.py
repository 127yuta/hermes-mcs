"""#1206 item 4: a write of the pharmacy module never reaches a patient outside the launch scope,
while the whole office (allowed=None) keeps every existing behavior — fully synthetic."""
from contextlib import closing
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_visits as visits
import pharmacy_cooperation as cooperation
import pharmacy_coverages as coverages
import pharmacy_episodes as episodes
import pharmacy_records_reports as records_reports
import pharmacy_supply as supply
from homecare_store import transaction
from rx_testkit import historical, line

REGISTRY = homecare_catalog.registry(["pharmacy"])

ROOMS = [{"project_id": 11, "patient_name": "合成 中", "project_type": "patient"},
         {"project_id": 12, "patient_name": "合成 外", "project_type": "patient"},
         {"project_id": 13, "patient_name": None, "project_type": "patient"}]


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    inside = records.create(db, "patient", {"name": "合成 中", "kana": "ゴウセイ ナカ", "phone": "0"},
                            actor=actor, registry=REGISTRY)["patient_id"]
    outside = records.create(db, "patient", {"name": "合成 外", "kana": "ゴウセイ ソト", "phone": "0"},
                             actor=actor, registry=REGISTRY)["patient_id"]
    unlinked = records.create(db, "patient", {"name": "合成 無", "kana": "ゴウセイ ム", "phone": "0"},
                              actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    yield db, actor, inside, outside, unlinked
    db.close()


def _write(db, op, body, allowed):
    return homecare_api.write(db, "pharmacy/" + op, body, registry=REGISTRY, allowed=allowed,
                              mcs_patients=lambda: ROOMS)


def _visit(db, actor, pid):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": "2026-01-10", "start_time": "09:00", "status": "planned"},
                         actor=actor)


@pytest.fixture
def rows(world):
    """One row of every patient-scoped shape for the out-of-scope patient, written by the whole office."""
    db, actor, inside, outside, _ = world
    rx = historical(db, {"patient_id": outside, "issued_on": "2026-01-01",
                         "lines": [{"drug_name": "合成薬", "days": 7, "started_on": "2026-01-02"}]}, actor=actor)
    rx_in = historical(db, {"patient_id": inside, "issued_on": "2026-01-01",
                            "lines": [{"drug_name": "合成薬", "days": 7, "started_on": "2026-01-02"}]}, actor=actor)
    visit = _visit(db, actor, outside)
    episode = episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor)
    item = episodes.create_work_item(db, {"episode_id": episode["episode_id"], "kind": "entry", "title": "合成"},
                                     actor=actor)
    coverage = coverages.create(db, {"patient_id": outside, "kind": "medical", "started_on": "2026-01-01",
                                     "confirmed_on": "2026-01-01", "confirmed_method": "card"}, actor=actor)
    case = cooperation.create_case(db, {"patient_id": outside, "status": "reported",
                                        "requested_at": "2026-01-04T09:00:00+09:00",
                                        "reported_at": "2026-01-04T11:00:00+09:00",
                                        "service_category": "emergency_1", "time_band": "night",
                                        "physician_requested": True, "physician_name": "合成"}, actor=actor)
    contact = cooperation.save_contact(db, {"patient_id": outside, "received_at": "1月4日 9時",
                                            "caller_kind": "patient", "subject": "合成相談", "response_kind": "advice"},
                                       actor=actor)
    incident = cooperation.save_incident(db, {"patient_id": outside, "incident_kind": "near_miss",
                                              "occurred_at": "1月4日 10時", "scene": "mcs", "summary": "合成の文面"},
                                         actor=actor)
    adjustment = supply.adjust(db, {"patient_id": outside, "kind": "next", "adjusted_on": "2026-01-10",
                                    "reason": "合成の補正", "basis_prescription_id": rx["prescription_id"]},
                               actor=actor, registry=REGISTRY)
    with transaction(db):
        record = records_reports.create_tx(db, {"visit_id": visit["visit_id"], "patient_id": outside}, actor=actor)
    import pharmacy_care_plans as care_plans
    with transaction(db):
        plan_out = care_plans.create_tx(db, {"patient_id": outside}, actor=actor)
    return {"rx": rx, "rx_in": rx_in, "visit": visit, "episode": episode, "item": item, "coverage": coverage,
            "case": case, "contact": contact, "incident": incident, "adjustment": adjustment, "record": record,
            "plan": plan_out}


def test_every_write_op_carries_a_scope_decision():
    """The fail-closed pin of the write side: every op is either keyed on a patient (directly or through
    a record id in ``_WRITE_ROW_REFS``), office-wide and refused in a restricted launch, or reference data
    with no patient rows at all. Registering a new op fails this test until the decision is made."""
    import pharmacy_api
    direct = {"building.confirm", "care-plan.create", "count-exception.create", "coverage.create",
              "cooperation/enrollment.save", "cooperation/profile.save", "cooperation/profile.apply-patient",
              "cooperation/case.create", "cooperation/contact.create", "cooperation/incident.create",
              "prescription.preview"}
    reference = {"adopted-drug.add", "adopted-drug.remove", "adopted-drug.preview", "adopted-drug.import",
                 "usage-preset.create", "usage-preset.update", "usage-preset.remove", "usage-preset.restore",
                 "usage-preset.reorder", "usage-preset.preview", "usage-preset.import"}
    classified = direct | reference | pharmacy_api._OFFICE_WIDE_WRITES | set(pharmacy_api._WRITE_ROW_REFS)
    assert set(pharmacy_api.WRITES) == classified
    # 表の重複は分類の曖昧さなので許さない（office-wide と参照は indirect 参照を持たない）
    assert not (direct | reference) & set(pharmacy_api._WRITE_ROW_REFS)
    assert not pharmacy_api._OFFICE_WIDE_WRITES & set(pharmacy_api._WRITE_ROW_REFS)


def test_direct_patient_writes_are_refused_outside_the_scope(world):
    db, actor, inside, outside, unlinked = world
    before = db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0]
    probes = (
        ("prescription.create", {"actor": actor, "values": {"patient_id": outside, "issued_on": "2026-02-01",
                                                            "lines": [{"drug_name": "合成薬"}]}}),
        ("prescription.create", {"actor": actor, "values": {"patient_id": unlinked, "issued_on": "2026-02-01",
                                                            "lines": [{"drug_name": "合成薬"}]}}),
        ("coverage.create", {"actor": actor, "values": {"patient_id": outside, "kind": "medical",
                                                        "started_on": "2026-02-01", "confirmed_on": "2026-02-01",
                                                        "confirmed_method": "card"}}),
        ("count-exception.create", {"actor": actor, "patient": outside, "values": {"started_on": "2026-02-01"}}),
        ("care-plan.create", {"actor": actor, "values": {"patient_id": outside}}),
        ("cooperation/enrollment.save", {"actor": actor, "values": {"patient_id": outside, "status": "active"}}),
        ("cooperation/profile.save", {"actor": actor, "values": {"patient_id": outside}}),
        ("cooperation/profile.apply-patient", {"actor": actor, "patient": outside, "expected_version": 1}),
        ("cooperation/case.create", {"actor": actor, "values": {"patient_id": outside}}),
        ("cooperation/contact.create", {"actor": actor, "values": {"patient_id": outside}}),
        ("cooperation/incident.create", {"actor": actor, "values": {"patient_id": outside}}),
        ("supply.adjust", {"actor": actor, "patient": outside, "kind": "next", "date": "2026-02-01",
                           "reason": "合成", "basis_prescription": 1}),
        ("building.confirm", {"actor": actor, "patient_a": inside, "patient_b": outside, "same_building": True}),
        ("building.confirm", {"actor": actor, "patient_a": outside, "patient_b": inside, "same_building": True}),
    )
    for op, body in probes:
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, body, {11})
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == before, "拒否された登録は残らない"
    assert not db.execute("SELECT 1 FROM pharmacy_patient_coverages WHERE patient_id=?", (outside,)).fetchone()
    assert not db.execute("SELECT 1 FROM pharmacy_building_confirmations").fetchone()


def test_record_id_writes_are_refused_outside_the_scope(world, rows):
    db, actor, inside, outside, _ = world
    rx = rows["rx"]
    probes = (
        ("prescription.update", {"actor": actor, "id": rx["prescription_id"], "expected_version": 1, "values": {}}),
        ("prescription.void", {"actor": actor, "id": rx["prescription_id"], "kind": "mistake"}),
        ("prescription.restore", {"actor": actor, "id": rx["prescription_id"]}),
        ("prescription.confirm-periods", {"actor": actor, "id": rx["prescription_id"], "expected_version": 1}),
        ("prescription.copy-text", {"actor": actor, "id": rx["prescription_id"], "format": "full",
                                    "expected_digest": "x"}),
        ("coverage.update", {"actor": actor, "id": rows["coverage"]["coverage_id"], "expected_version": 1,
                             "values": {}}),
        ("cooperation/case.update", {"actor": actor, "id": rows["case"]["case_id"], "expected_version": 1,
                                     "values": {}}),
        ("cooperation/contact.update", {"actor": actor, "id": rows["contact"]["contact_id"], "expected_version": 1,
                                        "values": {}}),
        ("cooperation/incident.update", {"actor": actor, "id": rows["incident"]["incident_id"], "expected_version": 1,
                                         "values": {}}),
        ("supply.clear", {"actor": actor, "id": rows["adjustment"]["adjustment_id"]}),
        ("episode.update", {"actor": actor, "id": rows["episode"]["episode_id"], "expected_version": 1,
                            "values": {}}),
        ("work_item.update", {"actor": actor, "id": rows["item"]["work_item_id"], "expected_version": 1,
                              "values": {}}),
        ("work_item.assign", {"actor": actor, "id": rows["item"]["work_item_id"], "expected_version": 1,
                              "staff_id": actor}),
        ("episode.transition", {"actor": actor, "episode_id": rows["episode"]["episode_id"], "expected_version": 1,
                                "to_phase": "departed"}),
        ("work_item.transition", {"actor": actor, "id": rows["item"]["work_item_id"], "expected_version": 1,
                                  "to_status": "in_progress"}),
        ("care-plan.update", {"actor": actor, "id": rows["plan"]["plan_id"], "expected_version": 1, "values": {}}),
        ("care-plan.confirm", {"actor": actor, "id": rows["plan"]["plan_id"], "expected_version": 1}),
        ("care-plan.revise", {"actor": actor, "id": rows["plan"]["plan_id"], "expected_version": 1, "values": {}}),
        ("care-plan-document.issue", {"actor": actor, "patient": outside, "plan_id": rows["plan"]["plan_id"]}),
        ("report.draft", {"actor": actor, "record_id": rows["record"]["record_id"], "recipient_kind": "care_manager"}),
        ("visit-record.update", {"actor": actor, "id": rows["record"]["record_id"], "expected_version": 1,
                                 "values": {}}),
        ("visit-record.confirm", {"actor": actor, "id": rows["record"]["record_id"], "expected_version": 1}),
        ("visit-record.correct", {"actor": actor, "id": rows["record"]["record_id"], "expected_version": 1,
                                  "values": {}, "reason": "合成"}),
    )
    for op, body in probes:
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, body, {11})


def test_nested_id_writes_are_refused_outside_the_scope(world, rows):
    db, actor, inside, outside, _ = world
    probes = (
        # values の中の visit・episode・copied_from が範囲外の行を指す書込み
        ("episode.create", {"actor": actor, "values": {"visit_id": rows["visit"]["visit_id"]}}),
        ("work_item.create", {"actor": actor, "values": {"episode_id": rows["episode"]["episode_id"],
                                                         "kind": "entry", "title": "合成"}}),
        ("visit-record.create", {"actor": actor, "values": {"visit_id": rows["visit"]["visit_id"],
                                                            "patient_id": outside}}),
        # 範囲内の患者への登録でも、複写元が範囲外なら内容が漏れ込むので拒否
        ("prescription.create", {"actor": actor, "values": {"patient_id": inside, "issued_on": "2026-02-01",
                                                            "copied_from": rows["rx"]["prescription_id"],
                                                            "lines": [{"drug_name": "合成薬"}]}}),
        # 範囲内の処方の消去でも、引き継ぎ先が範囲外の処方なら拒否
        ("prescription.void", {"actor": actor, "id": rows["rx_in"]["prescription_id"], "kind": "mistake",
                               "superseded_by": rows["rx"]["prescription_id"]}),
    )
    for op, body in probes:
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, body, {11})
    # 間接 id の不在は従来どおり経路自身の応答（not_found か invalid_fields）。存在する範囲外 id とは応答が異なる
    with pytest.raises(ValueError) as missing:
        _write(db, "prescription.update", {"actor": actor, "id": 99999, "expected_version": 1, "values": {}}, {11})
    assert "project_not_allowed" not in str(missing.value)


def test_in_scope_writes_still_work(world, rows):
    db, actor, inside, outside, _ = world
    created = _write(db, "prescription.create",
                     {"actor": actor, "values": {"patient_id": inside, "issued_on": "2026-02-01",
                                                 "lines": [line(days=7)]}}, {11})
    assert created["record"]["patient_id"] == inside
    coverage = _write(db, "coverage.create",
                      {"actor": actor, "values": {"patient_id": inside, "kind": "medical", "started_on": "2026-02-01",
                                                  "confirmed_on": "2026-02-01", "confirmed_method": "card"}}, {11})
    assert coverage["record"]["patient_id"] == inside
    version = coverage["record"]["version"]
    updated = _write(db, "coverage.update",
                     {"actor": actor, "id": coverage["record"]["coverage_id"], "expected_version": version,
                      "values": {"note": "合成"}}, {11})
    assert updated["record"]["note"] == "合成"
    case = _write(db, "cooperation/case.create",
                  {"actor": actor, "values": {"patient_id": inside, "status": "reported",
                                              "requested_at": "2026-01-04T09:00:00+09:00",
                                              "reported_at": "2026-01-04T11:00:00+09:00",
                                              "service_category": "emergency_1", "time_band": "night",
                                              "physician_requested": True, "physician_name": "合成"}}, {11})
    assert case["record"]["patient_id"] == inside
    # Nested record ids of an in-scope row pass the central guard as well (no false positive).
    visit = _visit(db, actor, inside)
    episode = _write(db, "episode.create", {"actor": actor, "values": {"visit_id": visit["visit_id"]}}, {11})
    assert episode["record"]["visit_id"] == visit["visit_id"]
    item = _write(db, "work_item.create",
                  {"actor": actor, "values": {"episode_id": episode["record"]["episode_id"],
                                              "kind": "entry", "title": "合成"}}, {11})
    assert item["record"]["episode_id"] == episode["record"]["episode_id"]
    record = _write(db, "visit-record.create",
                    {"actor": actor, "values": {"visit_id": visit["visit_id"], "patient_id": inside}}, {11})
    assert record["record"]["patient_id"] == inside


def test_scope_check_holds_the_write_lock_until_the_write(world, tmp_path, monkeypatch):
    """範囲の確認と書込みを1つのトランザクションで行い、その間に連携解除などの別の書込みを挟ませない。"""
    db, actor, inside, outside, _ = world
    raced = []
    checked = links.require_params_in_scope

    def check_then_race(db_, allowed, params):
        checked(db_, allowed, params)
        # 確認の直後に別の接続が連携を変えようとする。確認がまだ書込みのロックを持っていれば割り込めない。
        with closing(sqlite3.connect(tmp_path / "homecare.db", timeout=0)) as other:
            try:
                other.execute("BEGIN IMMEDIATE")
                other.execute("ROLLBACK")
                raced.append("interleaved")
            except sqlite3.OperationalError:
                raced.append("blocked")

    monkeypatch.setattr(links, "require_params_in_scope", check_then_race)
    created = _write(db, "prescription.create",
                     {"actor": actor, "values": {"patient_id": inside, "issued_on": "2026-02-01",
                                                 "lines": [line(days=7)]}}, {11})
    assert created["record"]["patient_id"] == inside
    assert raced and set(raced) == {"blocked"}
    assert not db.in_transaction


def test_office_wide_writes_are_refused_in_a_restricted_launch(world, rows):
    """A source merge or backfill rewrites prescriptions of every patient; a restricted launch cannot
    run them at all, while the whole office keeps them."""
    db, actor, inside, outside, _ = world
    rx_out = rows["rx"]
    other = historical(db, {"patient_id": inside, "issued_on": "2026-01-02", "institution": "合成B医院",
                            "lines": [{"drug_name": "合成薬"}]}, actor=actor)
    for op, body in (("source.merge", {"actor": actor, "from": rx_out["source_id"], "into": other["source_id"],
                                       "expected_version": 1}),
                     ("source.unmerge", {"actor": actor, "id": rx_out["source_id"], "expected_version": 1}),
                     ("source.backfill", {"actor": actor})):
        with pytest.raises(ValueError, match="project_not_allowed"):
            _write(db, op, body, {11})
    # 事業所全体の起動では従来どおり動く
    answer = _write(db, "source.backfill", {"actor": actor}, None)
    assert answer is not None


def test_reference_writes_are_not_refused(world):
    """Drug adoption and usage presets carry no patient rows: a restricted launch keeps them."""
    db, actor, inside, outside, _ = world
    for op in ("usage-preset.create", "usage-preset.reorder", "adopted-drug.add", "adopted-drug.preview",
               "usage-preset.preview"):
        try:
            _write(db, op, {"actor": actor, "lines": [], "rows": [], "ids": []}, {11})
        except ValueError as error:
            assert "project_not_allowed" not in str(error), op


def test_the_whole_office_is_never_refused(world, rows):
    db, actor, inside, outside, _ = world
    created = _write(db, "prescription.create",
                     {"actor": actor, "values": {"patient_id": outside, "issued_on": "2026-02-01",
                                                 "lines": [line(days=7)]}}, None)
    assert created["record"]["patient_id"] == outside
    updated = _write(db, "cooperation/case.update",
                     {"actor": actor, "id": rows["case"]["case_id"], "expected_version": 1, "values": {}}, None)
    assert updated is not None
