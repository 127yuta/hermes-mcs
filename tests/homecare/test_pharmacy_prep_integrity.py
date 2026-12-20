"""合成処方で調剤指示の省略と明示解除を区別する。"""
from contextlib import closing

import pytest

from homecare_records import InvalidFields
from homecare_testkit import connect, first_staff, patient
import pharmacy_prescriptions as rx
from rx_testkit import historical, line


@pytest.fixture
def ledger(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor = first_staff(db)["staff_id"]
        yield db, actor, {"patient_id": patient(db, actor)["patient_id"], "issued_on": "2026-12-01",
                          "institution": "合成医院", "prep_groups": [], "mixes": []}


def test_mix_member_omission_on_update_and_copy(ledger):
    db, actor, values = ledger
    values["lines"] = [line(name, days=7, mix_no=1) for name in "ABC"]
    values["mixes"] = [{"mix_no": 1, "rp_no": 1, "ratio_text": "1:2:3"}]
    saved = rx.create(db, values, actor=actor)
    key = saved["prescription_id"]
    pid = values.pop("patient_id")
    del values["lines"][1]["mix_no"]
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, key, values, actor=actor, expected_version=1)
    with pytest.raises(ValueError, match="stale_client"):
        rx.create(db, dict(values, patient_id=pid, copied_from=key), actor=actor, expected_source_version=1)
    assert rx.prescription(db, key) == saved
    values["lines"][1].update(mix_no=None, mixing=None)
    values["mixes"][0]["ratio_text"] = "1:3"
    updated = rx.update(db, key, values, actor=actor, expected_version=1)
    assert [row["mix_no"] for row in updated["lines"]] == [1, None, 1]


@pytest.mark.parametrize("field,mark,blank", [("comment", "合成指示", ""), ("mixing", True, None), ("one_pack", True, False)])
def test_duplicate_after_move_and_deletion(ledger, field, mark, blank):
    db, actor, values = ledger
    values["lines"] = [line("A", days=7, **{field: mark}), line("B", days=7), line("A", days=7)]
    key = rx.create(db, values, actor=actor)["prescription_id"]
    del values["patient_id"]
    values["lines"] = [line("B", days=7), line("A", days=7), line("A", days=7, **{field: blank})]
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, key, values, actor=actor, expected_version=1)
    del values["lines"][1]
    rx.update(db, key, values, actor=actor, expected_version=1)


def test_transcribing_legacy_mark(ledger):
    db, actor, values = ledger
    saved = historical(db, dict(values, lines=[{"drug_name": "A", "mixing": True}]), actor=actor)
    del values["patient_id"]
    values["lines"] = [line("A", form="3", unit="g")]
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, saved["prescription_id"], values, expected_version=1, actor=actor)


def test_standalone_pack_exclusion(ledger):
    db, actor, values = ledger
    values["lines"] = [line("A", days=7, one_pack=True, pack_exclusion="light")]
    with pytest.raises(InvalidFields) as error:
        rx.create(db, values, actor=actor)
    assert "lines.1.pack_exclusion" in error.value.fields
