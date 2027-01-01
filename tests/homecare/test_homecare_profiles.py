"""Patient sheet edits, clinical records, field definitions and migration."""
import dataclasses
import json
import shutil

import pytest

import homecare_api
import homecare_conditions
import homecare_modules
import homecare_profile_fields
import homecare_profiles
import homecare_records as records
import homecare_store
import homecare_testkit as kit


@pytest.fixture
def db(tmp_path):
    conn = kit.connect(tmp_path / "homecare.db")
    yield conn
    conn.close()


def _write(db, op, actor, **body):
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=kit.REGISTRY,
                              allowed=None, mcs_patients=set())


def _read(db, route, **params):
    return homecare_api.read(db, route, params, registry=kit.REGISTRY, mcs_patients=list)


def _registration():
    return {"name": "合成 初回", "phone": "000", "keypersons": [{"name": "合成 家族"}],
            "initial_conditions": [{"name": "合成 主病名", "source": "doctor_document", "primary": True}]}


def _patient(db, pid):
    return _read(db, "patient", patient=pid, profile="1")["patient"]


def test_registration_keeps_reported_information_separate_from_clinical_records(db):
    actor = kit.first_staff(db)["staff_id"]
    fields = {"received_date": "2028-02-29", "received_time": "12:30", "requester": "合成依頼元",
              "allergy": "none", "reaction": "unknown", "reported_condition": "合成 疑い",
              "other_conditions": "合成 疾患乙", "procedures": ["port", "dialysis"], "care": "care3",
              "course": "合成 経過", "documents": ["summary", "insurance"], "needed_time": "10:00"}
    result = _write(db, "patient.create", actor, values=_registration() | {"profile": fields})
    pid = result["record"]["patient_id"]
    assert _patient(db, pid)["profile"] == fields
    assert "profile" not in result["record"]
    assert "profile" not in _read(db, "patient", patient=pid)["patient"]
    assert all("profile" not in row for row in _read(db, "patients")["items"])
    assert homecare_conditions.primary(db, pid)["name"] == "合成 主病名"
    assert len(homecare_conditions.for_patient(db, pid)) == 1
    assert homecare_conditions.allergies_for_patient(db, pid) == {"items": [], "none": {}}
    sections = _read(db, "sheet", patient=pid)["profile_sections"]
    glance = {item["key"]: item["text"] for section in sections for item in section["items"]}
    assert glance.keys() == fields.keys()
    assert glance["reported_condition"] == "合成 疑い"
    assert glance["reaction"] == "不明" and glance["allergy"] == "なし"
    assert {item["code"] for section in sections for item in section["items"] if item["key"] in {"allergy", "reaction"}} == {
        "none", "unknown"}
    assert glance["procedures"] == "CVポート・透析"


def test_request_date_initial_visit_and_end_without_start_remain_separate(db):
    actor = kit.first_staff(db)["staff_id"]
    row = kit.patient(db, actor, profile={"received_date": "2026-11-01"})
    pid = row["patient_id"]

    def change(**values):
        return _write(db, "patient.update", actor, id=pid, expected_version=_patient(db, pid)["version"], values=values)

    change(care_ended_on="2026-11-05", status="ended")
    change(care_ended_on="", status="active")
    kit.visits.create(db, kit.REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": "2026-11-08", "start_time": "12:00", "status": "done"}, actor=actor)
    with pytest.raises(records.InvalidFields):
        change(care_ended_on="2026-11-07")
    change(care_ended_on="2026-11-08")
    now = _patient(db, pid)
    assert now["first_visit_on"] == "2026-11-08" and now["care_started_on"] is None
    assert now["sex"] is None and now["profile"]["received_date"] == "2026-11-01"


@pytest.mark.parametrize("cancel_earlier", [False, True])
def test_end_entered_before_first_visit_does_not_hide_or_block_actual_care(db, cancel_earlier):
    actor = kit.first_staff(db)["staff_id"]
    pid = kit.patient(db, actor, care_ended_on="2026-11-05")["patient_id"]

    def done(day):
        return kit.visits.create(db, kit.REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                 "visit_date": day, "start_time": "12:00", "status": "done"}, actor=actor)

    earlier = done("2026-11-04") if cancel_earlier else None
    done("2026-11-08")
    if earlier:
        assert _patient(db, pid)["first_visit_on"] == "2026-11-04"
        kit.visits.update(db, kit.REGISTRY, earlier["visit_id"], {"status": "cancelled"},
                          expected_version=earlier["version"], actor=actor)
    # Never rewrite the registered period or the first actual visit to make the dates look consistent.
    for patient in (_patient(db, pid), _read(db, "sheet", patient=pid, part="overview")["patient"]):
        assert patient["care_started_on"] is None and patient["first_visit_on"] == "2026-11-08"
        assert patient["care_ended_on"] == "2026-11-05"


def test_refused_initial_answers_roll_back_the_whole_registration(db):
    actor = kit.first_staff(db)["staff_id"]
    before = db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
    for values in (None, [], {"untrusted_key": "x"}, {"received_date": "2026-02-29"},
                   {"received_time": "24:00"}, {"needed_time": "2:1"}, {"reported_age": "-1"},
                   {"mobile": 123}, {"cm_fax": "---"}, {"care": "nope"}, {"course": "あ" * 1001},
                   {"preparations": ["unknown", "sterile"]}, {"procedures": ["port", "port"]}, {"support": [False]},
                   {"allergy": "none", "allergy_details": "合成"}, {"reaction": "none", "reaction_details": "合成"},
                   {"rx_start": "2026-12-20", "rx_end": "2026-12-19"}, {"discharge_rx": "no", "rx_end": "2026-12-19"},
                   {"remaining_until": "none", "remaining_date": "2026-12-20"},
                   {"reply_status": "pending", "replied_time": "10:00"}):
        with pytest.raises(records.InvalidFields) as error:
            _write(db, "patient.create", actor, values=_registration() | {"profile": values})
        assert all(key.startswith("profile") for key in error.value.fields)
        assert "untrusted_key" not in str(homecare_api.error_body(error.value))
    for table in ("patients", "patient_keypersons", "patient_conditions", "patient_profiles"):
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM audit_events").fetchone()[0] == before


def test_update_checks_actor_patient_and_optimistic_lock_and_preserves_omitted_fields(db):
    actor = kit.first_staff(db)["staff_id"]
    other = kit.staff(db, actor)["staff_id"]
    pid, unrelated = (kit.patient(db, actor)["patient_id"] for _ in range(2))
    values = {"course": "合成初回", "requester": "合成依頼元", "procedures": ["iv"], "allergy_details": "確認中"}
    row = _write(db, "patient.update", actor, id=pid, expected_version=1, values={"profile": values})["record"]
    params = {"id": pid, "expected_version": row["version"],
              "values": {"name": "合成 変更", "profile": {"course": "合成追記", "procedures": [],
                                                   "allergy": "none", "allergy_details": ""}}}
    with pytest.raises(ValueError, match="actor_required"):
        _write(db, "patient.update", None, **params)
    with pytest.raises(records.InvalidFields):
        _write(db, "patient.update", other, **(params | {"values": {"profile": {"allergy": "none"}}}))
    assert _patient(db, unrelated)["profile"] == {}
    updated = _write(db, "patient.update", other, **params)["record"]
    assert updated["version"] == 3 and updated["name"] == "合成 変更"
    expected = {"course": "合成追記", "requester": "合成依頼元", "allergy": "none"}
    assert _patient(db, pid)["profile"] == expected
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "patient.update", actor, **params)
    event = db.execute("SELECT * FROM audit_events WHERE kind='patient.profile' ORDER BY rowid DESC").fetchone()
    assert json.loads(event["before_json"]) == values and json.loads(event["after_json"]) == expected
    assert event["actor_staff_id"] == other and event["entity_id"] == pid
    _write(db, "patient.update", actor, id=pid, expected_version=3, values={"profile": dict.fromkeys(expected, "")})
    assert not _read(db, "sheet", patient=pid)["profile_sections"]


def test_sheet_changes_check_each_condition_and_commit_together(db):
    actor = kit.first_staff(db)["staff_id"]
    pid, unrelated = (_write(db, "patient.create", actor, values=_registration())["record"]["patient_id"] for _ in range(2))
    first = homecare_conditions.primary(db, pid)
    before = _patient(db, pid)
    previous = {"condition_id": first["condition_id"], "expected_version": first["version"],
                "primary": False, "ended_on": "2026-12-12"}
    addition = {"name": "合成 疾患乙", "source": "prescription", "primary": True}
    params = {"name": "合成 変更", "profile": {"course": "合成 経過"}, "condition_changes": [previous, addition]}
    for changes, error in [
        ({"condition_changes": [addition]}, homecare_store.Conflict),
        ({"condition_changes": [previous, previous]}, records.InvalidFields),
        ({"condition_changes": [previous | {"expected_version": 123}]}, homecare_store.Conflict),
        ({"condition_changes": [previous | {"condition_id": homecare_conditions.primary(db, unrelated)["condition_id"]}]},
         ValueError),
        ({"profile": {"allergy": "none", "allergy_details": "合成"}}, records.InvalidFields),
    ]:
        with pytest.raises(error):
            _write(db, "patient.update", actor, id=pid, expected_version=1, values=params | changes)
        assert _patient(db, pid) == before
    _write(db, "patient.update", actor, id=pid, expected_version=1, values=params)
    after = _patient(db, pid)
    assert after["version"] == 2 and after["profile"] == params["profile"]
    second, past = after["conditions"]
    assert second["primary_flag"] and second["name"] == addition["name"]
    assert past["ended_on"] == "2026-12-12" and not past["primary_flag"]
    stale = {"condition_id": second["condition_id"], "expected_version": second["version"], "name": "合成修正"}
    homecare_conditions.update_condition(db, second["condition_id"], {"note": "先の更新"},
                                         expected_version=second["version"], actor=actor)
    with pytest.raises(homecare_store.Conflict):
        _write(db, "patient.update", actor, id=pid, expected_version=2, values={"condition_changes": [stale]})


def test_profile_choices_and_schema_migrate_without_replacing_existing_records(tmp_path):
    folder = tmp_path / "old"
    folder.mkdir()
    for migration in sorted(homecare_modules.CORE.migrations.glob("*.sql"))[:38]:
        shutil.copy(migration, folder / migration.name)
    path = tmp_path / "homecare.db"
    old = dataclasses.replace(homecare_modules.CORE, migrations=folder)
    db = homecare_store.connect(path, [old, kit.pharmacy_before_core_coverages(tmp_path)])
    actor = kit.first_staff(db)["staff_id"]
    pid = kit.old_row(db, "patients", name="合成 花子", phone="000-0000-0000")
    db.close()
    db = kit.connect(path)
    try:
        pages = _read(db, "patient-profile-fields")["pages"]
        fields = [field for page in pages for group in page["groups"] for row in group["rows"] for field in row]
        keys = {field["key"]: field for field in fields}
        assert len(keys) == len(fields) == 109 and len(pages) == 6
        assert len(keys["procedures"]["options"]) == 16 and len(keys["care"]["options"]) == 10
        assert _patient(db, pid)["profile"] == {}
        _write(db, "patient.update", actor, id=pid, expected_version=1, values={"profile": {"care": "care2"}})
        assert _patient(db, pid)["profile"] == {"care": "care2"}
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        db.close()


def test_a_full_width_profile_phone_is_saved_in_half_width(db):
    actor = kit.first_staff(db)["staff_id"]
    pid = kit.patient(db, actor)["patient_id"]
    _write(db, "patient.update", actor, id=pid, expected_version=1,
           values={"profile": {"emergency_phone": "０３－１２３４ー５６７８"}})
    assert _patient(db, pid)["profile"]["emergency_phone"] == "03-1234-5678"


def _write_with(db, registry, op, actor, **body):
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=registry,
                              allowed=None, mcs_patients=set())


def _read_with(db, registry, route, **params):
    return homecare_api.read(db, route, params, registry=registry, mcs_patients=list)


def _field_keys(pages):
    return {field["key"]: field for page in pages for group in page["groups"] for row in group["rows"] for field in row}


def _clinic_module(*, same_label=False):
    label = "処方箋の状況" if same_label else "診療の受付状況"
    return homecare_modules.Module(
        "clinic", "合成診療",
        profile_rows=({
            "page": "medication",
            "group": "prescription_remaining",
            "group_title": "処方・残薬",
            "rows": (({"key": "clinic_receipt", "label": label, "kind": "select",
                       "options": {"received": "受領済", "pending": "確認中"}},),),
        },))


def test_active_module_projection_controls_schema_write_sheet_and_search(db):
    import care_search
    import homecare_search

    clinic = _clinic_module(same_label=True)
    pharmacy = kit.REGISTRY.modules[1]
    clinic_only = homecare_modules.Registry([clinic], bundled=[pharmacy])
    mixed = homecare_modules.Registry([clinic, pharmacy], bundled=[pharmacy])

    clinic_schema = _read_with(db, clinic_only, "patient-profile-fields")["pages"]
    clinic_keys = _field_keys(clinic_schema)
    assert "parking" in clinic_keys and clinic_keys["parking"]["owner"] == "core"
    assert "clinic_receipt" in clinic_keys and clinic_keys["clinic_receipt"]["owner"] == "clinic"
    assert not [key for key, field in clinic_keys.items() if field["owner"] == "pharmacy"]
    assert not {"rx_status", "preparations", "remaining_until"} & set(clinic_keys)

    pharmacy_schema = _read_with(db, kit.REGISTRY, "patient-profile-fields")["pages"]
    pharmacy_keys = _field_keys(pharmacy_schema)
    assert len(pharmacy_schema) == 6 and len(pharmacy_keys) == 109
    assert sum(field["owner"] == "pharmacy" for field in pharmacy_keys.values()) == 15
    assert pharmacy_keys["rx_status"]["owner"] == "pharmacy"
    medication_titles = [group["title"] for page in pharmacy_schema if page["key"] == "medication"
                         for group in page["groups"]]
    assert medication_titles == ["服薬管理", "処方・残薬", "医療処置・必要物品"]

    mixed_schema = _read_with(db, mixed, "patient-profile-fields")["pages"]
    mixed_keys = _field_keys(mixed_schema)
    assert mixed_keys["rx_status"]["owner"] == "pharmacy"
    assert mixed_keys["clinic_receipt"]["owner"] == "clinic"
    assert mixed_keys["rx_status"]["label"] == mixed_keys["clinic_receipt"]["label"] == "処方箋の状況"
    mixed_titles = [group["title"] for page in mixed_schema if page["key"] == "medication"
                    for group in page["groups"]]
    assert mixed_titles == medication_titles

    actor = kit.first_staff(db)["staff_id"]
    legacy = {"parking": "no", "rx_status": "received", "preparations": ["sterile"],
              "remaining_until": "morning", "rx_start": "2026-12-01", "rx_end": "2026-12-14"}
    pid = kit.patient(db, actor, profile=legacy)["patient_id"]
    assert homecare_profiles.stored(db, pid) == legacy

    projected = _read_with(db, clinic_only, "patient", patient=pid, profile="1")["patient"]["profile"]
    assert projected == {"parking": "no"}
    with pytest.raises(records.InvalidFields):
        _write_with(db, clinic_only, "patient.update", actor, id=pid, expected_version=1,
                    values={"profile": {"rx_status": "expected"}})
    assert homecare_profiles.stored(db, pid) == legacy

    _write_with(db, clinic_only, "patient.update", actor, id=pid, expected_version=1,
                values={"profile": {"parking": "yes"}})
    assert homecare_profiles.stored(db, pid) == legacy | {"parking": "yes"}
    assert _read_with(db, clinic_only, "patient", patient=pid, profile="1")["patient"]["profile"] == {"parking": "yes"}
    sheet = _read_with(db, clinic_only, "sheet", patient=pid)["profile_sections"]
    sheet_keys = {item["key"] for section in sheet for item in section["items"]}
    assert sheet_keys == {"parking"}

    def found(registry, query):
        results = care_search.Results(query)
        homecare_search.LedgerSearch(db, results, registry=registry, allowed=None, patients=None, projects=None,
                                     actor=actor).profiles()
        return results.response()["items"]

    assert not found(clinic_only, "無菌調剤")
    assert found(kit.REGISTRY, "無菌調剤")
    assert not found(clinic_only, "受領済")
    assert found(kit.REGISTRY, "受領済")

    reactivated = _read_with(db, mixed, "patient", patient=pid, profile="1")["patient"]["profile"]
    assert reactivated == legacy | {"parking": "yes"}
    reopened = _read_with(db, mixed, "sheet", patient=pid)["profile_sections"]
    reopened_keys = {item["key"] for section in reopened for item in section["items"]}
    assert {"rx_status", "preparations", "parking"} <= reopened_keys


def test_disabled_owner_keeps_audit_labels_and_other_terminal_conflict_still_protects_hidden_values(db):
    pharmacy = kit.REGISTRY.modules[1]
    clinic_only = homecare_modules.Registry([_clinic_module()], bundled=[pharmacy])
    actor = kit.first_staff(db)["staff_id"]
    pid = kit.patient(db, actor, profile={"rx_status": "received", "parking": "no"})["patient_id"]

    events = _read_with(db, clinic_only, "audit-log", actor=str(actor), kind="patient.profile")["items"]
    assert any("処方箋の状況" in row["summary"] and "駐車" in row["summary"] for row in events)

    _write_with(db, clinic_only, "patient.update", actor, id=pid, expected_version=1,
                values={"profile": {"parking": "yes"}})
    stale = {"id": pid, "expected_version": 1, "values": {"profile": {"parking": "no"}}}
    with pytest.raises(homecare_store.Conflict):
        _write_with(db, clinic_only, "patient.update", actor, **stale)
    assert homecare_profiles.stored(db, pid)["rx_status"] == "received"
    assert _read_with(db, clinic_only, "patient", patient=pid, profile="1")["patient"]["profile"] == {"parking": "yes"}


def test_malformed_or_duplicate_profile_declarations_are_refused():
    valid = {"page": "medication", "group": "prescription_remaining", "group_title": "処方・残薬",
             "rows": (({"key": "clinic_note", "label": "合成欄", "kind": "text", "limit": 20},),)}
    with pytest.raises(ValueError, match="malformed patient profile rows"):
        homecare_modules.Module("clinic", "合成診療", profile_rows=({"page": "missing", "group": "synthetic", "rows": ()},))
    owner = homecare_modules.Module("clinic", "合成診療", profile_rows=(valid,))
    duplicate = homecare_modules.Module("nursing", "合成看護", profile_rows=(valid,))
    with pytest.raises(ValueError, match="duplicate profile field"):
        homecare_profile_fields.projection(homecare_modules.Registry([owner, duplicate]))
