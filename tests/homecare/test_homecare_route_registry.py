"""route registry（#933）: 一覧の機械検査、payloadの形、未登録・actorなし・版不一致の応答 — 完全合成。"""
import pytest

import homecare_api
import homecare_catalog
import homecare_links
import homecare_records
import homecare_registry
import homecare_store
import pharmacy_api

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def actor(db):
    return homecare_records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]


def test_every_entry_carries_the_contract_metadata_and_a_handler():
    for module_api in (homecare_api, pharmacy_api):
        for table in (module_api.READS, module_api.WRITES):
            assert table, "registry must not be empty"
            for name, entry in table.items():
                # Reads additionally carry the declared patient-data subject of #1147 item 2 (#1206).
                expected = {"handler", "actor", "transactional", "idempotent", "kind", "level", "effect"}
                expected = expected | ({"subject"} if entry["kind"] == "read" else {"dated_request_key"})
                assert set(entry) == expected | {"scope"}, name
                assert isinstance(entry["scope"], homecare_registry.Scope)
                assert callable(entry["handler"])
                assert entry["actor"] in ("none", "required", "first_optional")
                assert entry["kind"] in ("read", "write")


def test_the_route_list_is_machine_readable_without_handlers():
    for module_api in (homecare_api, pharmacy_api):
        description = homecare_registry.describe(module_api.READS, module_api.WRITES)
        assert sorted(description["reads"]) == sorted(module_api.READS)
        assert sorted(description["writes"]) == sorted(module_api.WRITES)
        for table in description.values():
            for entry in table.values():
                assert "handler" not in entry
                expected = {"actor", "transactional", "idempotent", "kind", "level", "effect"}
                expected = expected | ({"subject"} if entry["kind"] == "read" else {"dated_request_key"})
                assert set(entry) == expected
    assert len(homecare_api.READS) >= 40 and len(homecare_api.WRITES) >= 80
    assert len(pharmacy_api.READS) >= 25 and len(pharmacy_api.WRITES) >= 25


def test_non_atomic_and_idempotent_and_bootstrap_ops_are_marked_correctly():
    writes = homecare_api.WRITES
    # 行ごとに確定する一括対応付けは単一トランザクションではない
    assert writes["link.bulk"]["transactional"] is False
    assert not writes["inference.start"]["transactional"] and not writes["inference.cancel"]["transactional"]
    # 同じ重複鍵の候補登録は再利用で済む（冪等）
    assert writes["suggestion.propose"]["idempotent"] is True
    # 発行時刻つきの受付番号を使う操作を明示的に固定する
    dated = {"life-rule.save", "life-event.save", "life-exception.save", "onsite.save",
             "home-observation.save", "prescription.create", "prescription.reconcile",
             "prescription.update", "inquiry.resolve", "zero-dispense.save", "zero-dispense.cancel", "zero-dispense.review"}
    assert {op for op, entry in pharmacy_api.WRITES.items() if entry["dated_request_key"]} == dated
    assert not any(entry["dated_request_key"] for entry in writes.values())
    assert REGISTRY.dated_ops == {f"pharmacy/{op}" for op in dated}
    # 最初の職員だけ実行者なしで作れる
    assert writes["staff.create"]["actor"] == "first_optional"
    assert writes["patient.create"]["actor"] == "required"


def test_unknown_routes_and_ops_answer_bad_request_like_before(db, actor):
    with pytest.raises(ValueError, match="bad_request"):
        homecare_api.read(db, "no-such-route", {}, registry=REGISTRY, mcs_patients=list)
    with pytest.raises(ValueError, match="bad_request"):
        homecare_api.write(db, "no.such.op", {"actor": actor}, registry=REGISTRY, allowed=set(), mcs_patients=list)
    with pytest.raises(ValueError, match="bad_request"):
        homecare_api.write(db, "visit.create", ["not-a-dict"], registry=REGISTRY, allowed=set(), mcs_patients=list)
    with pytest.raises(ValueError, match="bad_request"):
        pharmacy_api.read(db, "no-such-route", {}, registry=REGISTRY)
    with pytest.raises(ValueError, match="bad_request"):
        pharmacy_api.write(db, "no.such.op", {}, actor=actor, registry=REGISTRY)


def test_missing_actor_and_version_mismatch_keep_their_error_codes(db, actor):
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    # actorなし: 訪問の作成は actor_required のまま
    with pytest.raises(Exception) as missing:
        homecare_api.write(db, "visit.create",
                           {"values": {"patient_id": pid, "kind": "pharmacy.home_visit",
                                       "visit_date": "2026-01-12", "start_time": "10:00"}},
                           registry=REGISTRY, allowed={11}, mcs_patients=list)
    assert "actor" in str(missing.value)
    # 版の不一致: version_conflict のまま
    made = homecare_api.write(db, "visit.create",
                              {"actor": actor, "values": {"patient_id": pid, "kind": "pharmacy.home_visit",
                                                          "visit_date": "2026-01-12", "start_time": "10:00"}},
                              registry=REGISTRY, allowed={11}, mcs_patients=list)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        homecare_api.write(db, "visit.update",
                           {"actor": actor, "id": made["record"]["visit_id"], "expected_version": 9,
                            "values": {"start_time": "11:00"}},
                           registry=REGISTRY, allowed={11}, mcs_patients=list)
    # error_body の変換も既存どおり
    body = homecare_api.error_body(homecare_store.Conflict("version_conflict"))
    assert body == {"error": "version_conflict"}


def test_representative_payload_shapes_are_fixed(db, actor):
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    patient = homecare_api.read(db, "patient", {"patient": str(pid)}, registry=REGISTRY, mcs_patients=list)
    assert {"patient", "mcs", "history", "team", "absences", "candidates"} <= set(patient)
    assert {"patient_id", "name"} <= set(patient["patient"])
    patients = homecare_api.read(db, "patients", {}, registry=REGISTRY, mcs_patients=list)
    assert set(patients) == {"items"}
    assert {"patient_id", "name", "project_id", "next_visit"} <= set(patients["items"][0])
    days = homecare_api.read(db, "days", {"from": "2026-01-12"}, registry=REGISTRY, mcs_patients=list)
    assert set(days) == {"days"}
    coverages = pharmacy_api.read(db, "coverages", {"patient": str(pid)}, registry=REGISTRY)
    assert {"items", "kinds", "methods", "care_levels"} <= set(coverages)
    sources_read = pharmacy_api.read(db, "sources", {}, registry=REGISTRY)
    assert {"items", "patient_items", "candidates"} <= set(sources_read)
    created = homecare_api.write(db, "visit.create",
                                 {"actor": actor, "values": {"patient_id": pid, "kind": "pharmacy.home_visit",
                                                             "visit_date": "2026-01-12", "start_time": "10:00"}},
                                 registry=REGISTRY, allowed={11}, mcs_patients=list)
    assert {"record", "warnings"} <= set(created)
    assert {"visit_id", "version"} <= set(created["record"])
    updated = homecare_api.write(db, "visit.update",
                                 {"actor": actor, "id": created["record"]["visit_id"], "expected_version": 1,
                                  "values": {"start_time": "11:00"}},
                                 registry=REGISTRY, allowed={11}, mcs_patients=list)
    assert {"record", "warnings"} <= set(updated)


def test_suggestion_reject_roundtrip_through_the_api(db, actor):
    import homecare_suggestions as suggestions
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    with homecare_store.transaction(db):
        made = suggestions.propose_tx(db, "visit.move", pid, {"op": "visit.update", "body": {}}, [], "合成 dedupe", mechanism="manual", actor=actor)
    sid, version = made["record"]["suggestion_id"], made["record"]["version"]
    result = homecare_api.write(db, "suggestion.reject", {"actor": actor, "id": sid, "expected_version": version, "reason": "not_needed"},
                                registry=REGISTRY, allowed=None, mcs_patients=list)
    assert result["record"]["status"] == "rejected"


def test_module_sub_routes_still_delegate_through_the_core_dispatcher(db, actor):
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    direct = pharmacy_api.read(db, "coverages", {"patient": str(pid)}, registry=REGISTRY)
    through = homecare_api.read(db, "pharmacy/coverages", {"patient": str(pid)}, registry=REGISTRY, mcs_patients=list)
    assert through == direct
