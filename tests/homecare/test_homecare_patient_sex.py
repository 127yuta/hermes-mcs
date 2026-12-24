"""患者の性別の入力: 消すのは空文字と None だけで、ほかの値は断る — 完全合成。"""
import pytest

import homecare_records as records
from homecare_testkit import REGISTRY, connect, first_staff, patient


@pytest.fixture
def db(tmp_path):
    connection = connect(tmp_path / "sex.db")
    yield connection
    connection.close()


@pytest.mark.parametrize("cleared", ["", None])
def test_an_empty_string_or_none_clears_the_sex(db, cleared):
    me = first_staff(db)
    row = patient(db, me["staff_id"], sex="male")
    after = records.update(db, "patient", row["patient_id"], {"sex": cleared}, expected_version=row["version"],
                           actor=me["staff_id"], registry=REGISTRY)
    assert after["sex"] is None


@pytest.mark.parametrize("wrong", [False, 0, [], {}, "other", True])
def test_any_other_value_is_refused_and_keeps_the_stored_sex(db, wrong):
    me = first_staff(db)
    row = patient(db, me["staff_id"], sex="female")
    with pytest.raises(records.InvalidFields) as error:
        records.update(db, "patient", row["patient_id"], {"sex": wrong}, expected_version=row["version"],
                       actor=me["staff_id"], registry=REGISTRY)
    assert error.value.fields == ["sex"]
    assert records.get(db, "patient", row["patient_id"])["sex"] == "female"
