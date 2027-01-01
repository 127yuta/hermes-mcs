"""Synthetic patient fields, validation, updates and version checks."""
import json

import pytest

import homecare_records as records
import homecare_store

from homecare_testkit import REGISTRY, first_staff, patient


@pytest.mark.parametrize("values, fields", [
    ({"name": " "}, ["name"]),
    ({"phone": "abc"}, ["phone"]),
    ({"postal_code": "1234"}, ["postal_code"]),
    ({"birth_date": "2026/01/01"}, ["birth_date"]),
    ({"birth_date": "2026-02-31"}, ["birth_date"]),
    ({"birth_date": "2999-01-01"}, ["birth_date"]),  # a day after the site's today
    ({"birth_date": "1899-12-31"}, ["birth_date"]),
    ({"preferred_contact": "keyperson"}, ["preferred_contact"]),
    ({"preferred_contact": "facility"}, ["contact_phone"]),
    ({"phone": "", "preferred_contact": "patient"}, ["phone"]),
    ({"phone": "-", "preferred_contact": "patient"}, ["phone"]),
    ({"status": "deleted"}, ["status"]),
    ({"primary_pharmacist_id": 1}, ["values"]),  # an unknown key is never echoed
    ({"address": "あ" * 201}, ["address"])])
def test_patient_fields_are_validated_by_name(db, values, fields):
    me = first_staff(db)
    with pytest.raises(records.InvalidFields) as error:
        patient(db, me["staff_id"], **values)
    assert error.value.fields == fields
    assert db.execute("SELECT count(*) FROM patients").fetchone()[0] == 0


def test_dates_must_name_a_real_day():
    assert records.calendar_date("2028-02-29") and not records.calendar_date("2026-02-29")
    assert not any(map(records.calendar_date, ("2026-04-31", "20260101", "2026-1-01", None, 20260101)))


def test_full_width_numbers_are_saved_in_half_width(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"], phone="０９０ー１２３４－５６７８", postal_code="１２３−４５６７",
                  contact_phone="（０３）　１２３４", birth_date=records.EARLIEST_BIRTH)
    assert (row["phone"], row["postal_code"], row["contact_phone"]) == ("090-1234-5678", "123-4567", "(03) 1234")
    with pytest.raises(records.InvalidFields) as error:
        patient(db, me["staff_id"], phone="０９０あ", postal_code="１２３４")
    assert error.value.fields == ["phone", "postal_code"]


def test_a_number_saved_with_other_decimal_digits_does_not_block_other_edits(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    db.execute("UPDATE patients SET phone='٠٩٠١٢٣٤', postal_code='١٢٣٤٥٦٧' WHERE patient_id=?", (row["patient_id"],))
    after = records.update(db, "patient", row["patient_id"], {"caution_note": "合成の注意"},
                           expected_version=1, actor=me["staff_id"], registry=REGISTRY)
    assert (after["phone"], after["postal_code"], after["caution_note"]) == ("0901234", "1234567", "合成の注意")


def test_a_stored_birth_date_out_of_range_does_not_block_other_edits(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    db.execute("UPDATE patients SET birth_date='1890-01-01' WHERE patient_id=?", (row["patient_id"],))
    after = records.update(db, "patient", row["patient_id"], {"caution_note": "合成の注意"},
                           expected_version=1, actor=me["staff_id"], registry=REGISTRY)
    assert after["birth_date"] == "1890-01-01"
    with pytest.raises(records.InvalidFields) as error:
        records.update(db, "patient", row["patient_id"], {"birth_date": "1891-01-01"},
                       expected_version=2, actor=me["staff_id"], registry=REGISTRY)
    assert error.value.fields == ["birth_date"]


def test_the_sex_is_male_female_or_left_unregistered(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    assert row["sex"] is None  # 未登録のまま、どちらかに決め込まない
    after = records.update(db, "patient", row["patient_id"], {"sex": "female"},
                           expected_version=1, actor=me["staff_id"], registry=REGISTRY)
    assert after["sex"] == "female"
    cleared = records.update(db, "patient", row["patient_id"], {"sex": ""},
                             expected_version=2, actor=me["staff_id"], registry=REGISTRY)
    assert cleared["sex"] is None
    with pytest.raises(records.InvalidFields) as error:
        records.update(db, "patient", row["patient_id"], {"sex": "other"},
                       expected_version=3, actor=me["staff_id"], registry=REGISTRY)
    assert error.value.fields == ["sex"]


def test_update_checks_version_merges_fields_and_audits(db):
    me = first_staff(db)
    row = patient(db, me["staff_id"])
    after = records.update(db, "patient", row["patient_id"], {"caution_note": "合成の注意"},
                           expected_version=1, actor=me["staff_id"], registry=REGISTRY)
    assert after["version"] == 2 and after["phone"] == row["phone"] and after["caution_note"] == "合成の注意"
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        records.update(db, "patient", row["patient_id"], {"caution_note": "古い入力"}, expected_version=1,
                       actor=me["staff_id"], registry=REGISTRY)
    stored = db.execute("SELECT before_json, after_json FROM audit_events WHERE kind='patient.update'").fetchall()
    assert len(stored) == 1 and json.loads(stored[0]["before_json"])["version"] == 1
    assert records.get(db, "patient", row["patient_id"])["caution_note"] == "合成の注意"


def test_a_seen_version_that_is_missing_or_not_an_integer_is_a_conflict():
    row = {"version": 1}
    records.require_same_version(row, 1)
    records.require_same_version(row, None, optional=True)
    for seen in (None, True, 1.0, "1", 2):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            records.require_same_version(row, seen)
    for seen in (True, 1.0, "1", 0):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            records.require_same_version(row, seen, optional=True)
    # The field-checked variant keeps answering with the field.
    with pytest.raises(records.InvalidFields):
        records.require_version(row, "1")
