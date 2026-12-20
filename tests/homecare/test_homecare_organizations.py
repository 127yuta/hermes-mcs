"""関係する事業所: 台帳・担当者・患者との関係、期間の重複、終了 — 完全合成。"""
import pytest

import homecare_api
import homecare_catalog
import homecare_facilities
import homecare_organizations as organizations
import homecare_records
import homecare_store

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 職員", "qualifications": []}, actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, pid
    db.close()


def test_picker_does_not_request_other_patients_or_reuse_facility_rows(world, monkeypatch):
    db, actor, pid = world
    facility = homecare_facilities.create_facility(db, {"name": "合成 施設"}, actor=actor)
    fid = facility["facility_id"]

    def read(route, **params):
        return homecare_api.read(db, route, params, registry=REGISTRY, mcs_patients=list)

    def unexpected(*args):
        raise AssertionError("contact picker tried to list other patients")

    assert read("organizations") == {"items": []}
    picker = read("organizations", picker="1")
    assert picker["facilities"] == [{"facility_id": fid, "name": "合成 施設"}]
    assert picker["relations"] == organizations.RELATIONS and picker["kinds"] == organizations.KINDS
    values = {"kind": "other", "facility_id": fid, "name": facility["name"]}
    org = organizations.create(db, values, actor=actor)
    oid = org["organization_id"]
    assert read("organizations", picker="1")["facilities"] == []
    with pytest.raises(homecare_records.InvalidFields):
        organizations.create(db, values, actor=actor)
    assert len(organizations.list_all(db)) == 1
    with homecare_store.transaction(db):
        contact = organizations.add_contact_tx(db, {"organization_id": oid, "name": "合成 職員"}, actor=actor)
        organizations.link_tx(db, {"patient_id": pid, "organization_id": oid, "relation": "other",
                                    "started_on": "2026-01-01"}, actor=actor)
    assert read("organization", id=str(oid))["patients"][0]["patient_id"] == pid
    monkeypatch.setattr(organizations, "patients_of", unexpected)
    details = read("organization", id=str(oid), contacts_only="1")
    assert set(details) == {"contacts"} and details["contacts"][0]["contact_id"] == contact["contact_id"]


def test_create_link_end(world):
    db, actor, pid = world
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical", "phone": "000"}, actor=actor)
    with homecare_store.transaction(db):
        contact = organizations.add_contact_tx(db, {"organization_id": org["organization_id"], "name": "合成 医師",
                                                    "role": "主治医"}, actor=actor)
    with homecare_store.transaction(db):
        link = organizations.link_tx(db, {"patient_id": pid, "organization_id": org["organization_id"],
                                          "contact_id": contact["contact_id"], "relation": "physician",
                                          "started_on": "2026-01-01"}, actor=actor)
    rows = organizations.of_patient(db, pid)
    assert rows[0]["organization_name"] == "合成 医院" and rows[0]["relation_label"] == "主治医"
    assert rows[0]["contact"]["name"] == "合成 医師"
    assert organizations.patients_of(db, org["organization_id"])[0]["patient_id"] == pid
    # 同じ関係の期間の重複は拒まれる
    with pytest.raises(homecare_store.Conflict):
        with homecare_store.transaction(db):
            organizations.link_tx(db, {"patient_id": pid, "organization_id": org["organization_id"],
                                       "relation": "physician", "started_on": "2026-06-01"}, actor=actor)
    with homecare_store.transaction(db):
        organizations.end_link_tx(db, link["link_id"], "2026-06-30", expected_version=link["version"], actor=actor)
    assert organizations.patients_of(db, org["organization_id"]) == []


def _link(db, actor, values):
    with homecare_store.transaction(db):
        return organizations.link_tx(db, values, actor=actor)


def test_links_check_their_references_dates_and_the_contact_of_the_organization(world):
    db, actor, pid = world
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=actor)
    other = organizations.create(db, {"name": "合成 訪問看護", "kind": "nursing"}, actor=actor)
    with homecare_store.transaction(db):
        foreign = organizations.add_contact_tx(db, {"organization_id": other["organization_id"], "name": "合成 看護師"},
                                               actor=actor)
    base = {"patient_id": pid, "organization_id": org["organization_id"], "relation": "physician",
            "started_on": "2026-01-01"}
    with pytest.raises(homecare_records.InvalidFields) as error:
        _link(db, actor, {**base, "contact_id": foreign["contact_id"]})
    assert error.value.fields == ["contact_id"]
    for values, fields in (({"started_on": "2026-02-30"}, ["started_on"]), ({"ended_on": "2025-12-31"}, ["ended_on"]),
                           ({"contact_id": True}, ["contact_id"])):
        with pytest.raises(homecare_records.InvalidFields) as error:
            _link(db, actor, {**base, **values})
        assert error.value.fields == fields
    for values in ({"patient_id": pid + 100}, {"organization_id": 999}):
        with pytest.raises(ValueError, match="not_found"):
            _link(db, actor, {**base, **values})
    with pytest.raises(ValueError, match="not_found"):
        organizations.create(db, {"name": "合成 施設", "kind": "other", "facility_id": 999}, actor=actor)
    with pytest.raises(ValueError, match="not_found"):
        with homecare_store.transaction(db):
            organizations.add_contact_tx(db, {"organization_id": 999, "name": "合成"}, actor=actor)


def test_ending_a_link_needs_an_actor_and_a_real_day_not_before_the_start(world):
    db, actor, pid = world
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=actor)
    link = _link(db, actor, {"patient_id": pid, "organization_id": org["organization_id"], "relation": "physician",
                             "started_on": "2026-03-01"})
    for ended_on in ("", "2026-02-28", "2026-04-31"):
        with pytest.raises(homecare_records.InvalidFields):
            with homecare_store.transaction(db):
                organizations.end_link_tx(db, link["link_id"], ended_on, expected_version=1, actor=actor)
    with pytest.raises(ValueError, match="actor_required"):
        with homecare_store.transaction(db):
            organizations.end_link_tx(db, link["link_id"], "2026-03-31", expected_version=1, actor=None)


def test_a_non_string_kind_is_a_validation_error_on_create_and_update(world):
    db, actor, _pid = world
    with pytest.raises(homecare_records.InvalidFields) as error:
        organizations.create(db, {"name": "合成 医院", "kind": []}, actor=actor)
    assert error.value.fields == ["kind"]
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=actor)
    with pytest.raises(homecare_records.InvalidFields) as error:
        organizations.update(db, org["organization_id"], {"kind": []}, expected_version=org["version"], actor=actor)
    assert error.value.fields == ["kind"]


def test_updates_keep_unchanged_legacy_phone_formats_but_reject_new_invalid_ones(world):
    db, actor, _pid = world
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical", "phone": "03-0000-0000",
                                    "fax": "03-0000-0001"}, actor=actor)
    oid = org["organization_id"]
    with homecare_store.transaction(db):
        contact = organizations.add_contact_tx(db, {"organization_id": oid, "name": "合成 医師", "phone": "03-0000-0002"},
                                               actor=actor)
    db.execute("UPDATE organizations SET phone='内線123',fax='FAX123' WHERE organization_id=?", (oid,))
    db.execute("UPDATE organization_contacts SET phone='内線124' WHERE contact_id=?", (contact["contact_id"],))

    # 編集画面は未変更の項目も送る。無効化や別項目の更新が、旧形式のままの番号に阻まれない。
    values = {"name": "合成 医院", "kana": "", "kind": "medical", "phone": "内線123", "fax": "FAX123",
              "address": "", "note": "午前に連絡", "active": True}
    updated = organizations.update(db, oid, values, expected_version=org["version"], actor=actor)
    assert updated["phone"] == "内線123" and updated["fax"] == "FAX123" and updated["note"] == "午前に連絡"
    with homecare_store.transaction(db):
        updated_contact = organizations.update_contact_tx(
            db, contact["contact_id"], {"name": "合成 医師", "role": "主治医", "phone": "内線124", "hours": "", "note": ""},
            expected_version=contact["version"], actor=actor)
    assert updated_contact["phone"] == "内線124" and updated_contact["role"] == "主治医"

    with pytest.raises(homecare_records.InvalidFields) as error:
        organizations.update(db, oid, {"phone": "外線123"}, expected_version=updated["version"], actor=actor)
    assert error.value.fields == ["phone"]
    with pytest.raises(homecare_records.InvalidFields) as error:
        with homecare_store.transaction(db):
            organizations.update_contact_tx(db, contact["contact_id"], {"phone": "外線124"},
                                            expected_version=updated_contact["version"], actor=actor)
    assert error.value.fields == ["phone"]
def test_a_patients_relations_read_their_contacts_at_once(world):
    db, actor, pid = world
    expected = []
    for index, relation in enumerate(("physician", "nursing", "caremanager")):
        org = organizations.create(db, {"name": f"合成 機関{index}", "kind": "other"}, actor=actor)
        with homecare_store.transaction(db):
            contact = organizations.add_contact_tx(db, {"organization_id": org["organization_id"],
                                                        "name": f"合成 担当{index}"}, actor=actor)
            values = {"patient_id": pid, "organization_id": org["organization_id"], "relation": relation,
                      "started_on": "2026-01-01"}
            organizations.link_tx(db, values if index == 2 else {**values, "contact_id": contact["contact_id"]},
                                  actor=actor)
        expected.append((relation, contact["name"] if index != 2 else None))
    statements = []
    db.set_trace_callback(statements.append)
    rows = organizations.of_patient(db, pid)
    db.set_trace_callback(None)
    assert len(statements) == 2  # the relations, then every named contact together
    assert sorted((row["relation"], (row.get("contact") or {}).get("name")) for row in rows) == sorted(expected)
    assert "contact" not in next(row for row in rows if row["relation"] == "caremanager")


def test_relations_naming_the_same_contact_get_separate_contact_rows(world):
    db, actor, pid = world
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=actor)
    with homecare_store.transaction(db):
        contact = organizations.add_contact_tx(db, {"organization_id": org["organization_id"], "name": "合成 医師"},
                                               actor=actor)
        for relation in ("physician", "nursing"):
            organizations.link_tx(db, {"patient_id": pid, "organization_id": org["organization_id"],
                                       "contact_id": contact["contact_id"], "relation": relation,
                                       "started_on": "2026-01-01"}, actor=actor)
    first, second = organizations.of_patient(db, pid)
    assert first["contact"] == second["contact"] and first["contact"]["name"] == "合成 医師"
    assert first["contact"] is not second["contact"]
    first["contact"]["name"] = "変更"
    assert second["contact"]["name"] == "合成 医師"


@pytest.mark.parametrize("changed", ["organization", "contact", "removed"])
def test_link_checks_displayed_directory_versions(world, changed):
    db, actor, pid = world
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=actor)
    oid = org["organization_id"]
    with homecare_store.transaction(db):
        person = organizations.add_contact_tx(db, {"organization_id": oid, "name": "合成 A"}, actor=actor)
    cid = person["contact_id"]
    values = {"patient_id": pid, "organization_id": oid, "organization_version": org["version"],
              "contact_id": cid, "contact_version": person["version"], "relation": "other", "started_on": "2026-01-01"}
    with homecare_store.transaction(db):
        if changed == "organization":
            organizations.update_tx(db, oid, {"name": "合成 別医院"}, expected_version=1, actor=actor)
        elif changed == "contact":
            organizations.update_contact_tx(db, cid, {"name": "合成 B"}, expected_version=1, actor=actor)
        else:
            db.execute("DELETE FROM organization_contacts WHERE contact_id=?", (cid,))
    with pytest.raises(homecare_store.Conflict, match="version_conflict"), homecare_store.transaction(db):
        organizations.link_tx(db, values, actor=actor)
    assert organizations.of_patient(db, pid) == []
    if changed == "removed":
        values.update(contact_id=None, contact_version=None)
    else:
        values[f"{changed}_version"] = 2
    with homecare_store.transaction(db):
        record = organizations.link_tx(db, values, actor=actor)
    assert record["contact_id"] == organizations.of_patient(db, pid)[0]["contact_id"] == values["contact_id"]
