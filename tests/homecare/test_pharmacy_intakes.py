"""Registration, update isolation and the two pages of the synthetic referral call."""
import dataclasses
import json
import shutil

import pytest

import homecare_api
import homecare_conditions
import homecare_modules
import homecare_records as records
import homecare_store
import homecare_testkit as kit
import pharmacy_module


@pytest.fixture
def db(tmp_path):
    conn = kit.connect(tmp_path / "homecare.db")
    yield conn
    conn.close()


def _write(db, op, actor, **body):
    return homecare_api.write(db, "pharmacy/" + op, {"actor": actor, **body}, registry=kit.REGISTRY,
                              allowed=None, mcs_patients=set())


def _read(db, route, **params):
    return homecare_api.read(db, route, params, registry=kit.REGISTRY, mcs_patients=list)


def _registration():
    return {"name": "合成 初回", "phone": "000", "keypersons": [{"name": "合成 家族"}],
            "initial_conditions": [{"name": "合成 主病名", "source": "doctor_document", "primary": True}]}


def _history(db, patient, offset=0):
    return _read(db, "pharmacy/phone-intakes", patient=str(patient), offset=str(offset))


def test_registration_keeps_suspicions_and_phone_answers_separate_from_clinical_records(db):
    actor = kit.first_staff(db)["staff_id"]
    fields = {"received_date": "2028-02-29", "received_time": "12:30", "requester": "合成依頼元",
              "allergy": "none", "reaction": "unknown", "reported_condition": "合成 疑い",
              "other_conditions": "合成 疾患乙", "procedures": ["port", "dialysis"], "care": "care3",
              "course": "合成 経過", "documents": ["summary", "insurance"], "needed_time": "10:00"}
    result = _write(db, "patient-with-intake.create", actor, values=_registration(), intake=fields)
    pid = result["record"]["patient_id"]
    item, = _history(db, pid)["items"]
    assert result["intake"] == {"intake_id": item["intake_id"], "patient_id": pid, "version": 1}
    assert "course" not in result["record"] and item["values"] == fields
    assert homecare_conditions.primary(db, pid)["name"] == "合成 主病名"
    assert len(homecare_conditions.for_patient(db, pid)) == 1
    assert homecare_conditions.allergies_for_patient(db, pid) == {"items": [], "none": {}}
    glance = _read(db, "sheet", patient=pid)["modules"]["pharmacy"]["phone_intake"]
    assert glance["reported_condition"] == "合成 疑い"
    assert "course" not in glance and "reaction" not in glance and "documents" not in glance


def test_refused_initial_answers_roll_back_the_whole_registration(db):
    actor = kit.first_staff(db)["staff_id"]
    before = db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
    for values in (None, {}, [], {"untrusted_key": "x"}, {"number": " "}, {"received_date": "2026-02-29"},
                   {"received_time": "24:00"}, {"needed_time": "2:1"}, {"reported_age": "-1"},
                   {"mobile": 123}, {"cm_fax": "---"}, {"care": "nope"}, {"course": "あ" * 1001},
                   {"preparations": ["unknown", "sterile"]}, {"procedures": ["port", "port"]}, {"support": [False]},
                   {"allergy": "none", "allergy_details": "合成"}, {"reaction": "none", "reaction_details": "合成"},
                   {"rx_start": "2026-12-20", "rx_end": "2026-12-19"}, {"discharge_rx": "no", "rx_end": "2026-12-19"},
                   {"remaining_until": "none", "remaining_date": "2026-12-20"},
                   {"reply_status": "pending", "replied_time": "10:00"}):
        with pytest.raises(records.InvalidFields) as error:
            _write(db, "patient-with-intake.create", actor, values=_registration(), intake=values)
        assert all(key.startswith("intake") for key in error.value.fields)
        assert "untrusted_key" not in str(homecare_api.error_body(error.value))
    for table in ("patients", "patient_keypersons", "patient_conditions", "pharmacy_phone_intakes"):
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM audit_events").fetchone()[0] == before


def test_update_checks_actor_patient_and_optimistic_lock_and_preserves_omitted_fields(db):
    actor = kit.first_staff(db)["staff_id"]
    other = kit.staff(db, actor)["staff_id"]
    pid, unrelated = (kit.patient(db, actor)["patient_id"] for _ in range(2))
    values = {"course": "合成初回", "requester": "合成依頼元", "procedures": ["iv"], "allergy_details": "確認中"}
    row = _write(db, "phone-intake.create", actor, patient=pid, values=values)["record"]
    params = {"id": row["intake_id"], "patient": pid, "expected_version": 1,
              "values": {"course": "合成追記", "procedures": [], "allergy": "none", "allergy_details": ""}}
    with pytest.raises(ValueError, match="actor_required"):
        _write(db, "phone-intake.update", None, **params)
    with pytest.raises(ValueError, match="not_found"):
        _write(db, "phone-intake.update", other, **(params | {"patient": unrelated}))
    with pytest.raises(records.InvalidFields):
        _write(db, "phone-intake.update", other, **(params | {"expected_version": True}))
    with pytest.raises(records.InvalidFields):
        _write(db, "phone-intake.update", other, **(params | {"values": {"allergy": "none"}}))
    assert not _history(db, unrelated)["items"]
    updated = _write(db, "phone-intake.update", other, **params)["record"]
    assert updated["values"] == {"course": "合成追記", "requester": "合成依頼元", "allergy": "none"}
    assert (updated["version"], updated["created_by"], updated["updated_by"]) == (2, actor, other)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "phone-intake.update", actor, **params)
    event, = db.execute("SELECT * FROM audit_events WHERE kind='pharmacy.phone_intake.update'")
    assert json.loads(event["before_json"]) == row and json.loads(event["after_json"]) == updated
    assert event["actor_staff_id"] == other


def test_form_choices_and_patient_history_migrate_without_replacing_existing_records(tmp_path):
    folder = tmp_path / "old"
    folder.mkdir()
    for migration in sorted(pharmacy_module.MODULE.migrations.glob("*.sql"))[:17]:
        shutil.copy(migration, folder / migration.name)
    path = tmp_path / "homecare.db"
    old = dataclasses.replace(pharmacy_module.MODULE, migrations=folder)
    db = homecare_store.connect(path, [homecare_modules.CORE, old])
    actor = kit.first_staff(db)["staff_id"]
    pid = kit.patient(db, actor)["patient_id"]
    db.close()
    db = kit.connect(path)
    try:
        pages = _read(db, "pharmacy/phone-intake-fields")["pages"]
        fields = [field for page in pages for group in page["groups"] for row in group["rows"] for field in row]
        keys = {field["key"]: field for field in fields}
        assert len(keys) == len(fields) and len(pages) == 2
        assert len(keys["procedures"]["options"]) == 16 and len(keys["care"]["options"]) == 10
        assert _history(db, pid) == {"items": [], "more": False}
        for number in range(6):
            _write(db, "phone-intake.create", actor, patient=pid, values={"number": str(number)})
        first, last = _history(db, pid), _history(db, pid, 5)
        assert first["more"] and not last["more"]
        assert [row["values"]["number"] for row in first["items"] + last["items"]] == list("543210")
        _write(db, "phone-intake.update", actor, patient=pid, id=last["items"][0]["intake_id"],
               expected_version=1, values={"reply_status": "done"})
        assert _read(db, "sheet", patient=pid)["modules"]["pharmacy"]["phone_intake"]["number"] == "5"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        db.close()
