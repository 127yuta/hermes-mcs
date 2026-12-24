"""患者別の調剤方法を合成台帳だけで検査する。"""
from contextlib import closing
from dataclasses import replace
import sqlite3

import pytest

import homecare_modules
from homecare_records import InvalidFields
import homecare_store as store
from homecare_testkit import connect, first_staff, patient
import pharmacy_api
import pharmacy_module
import pharmacy_prep as prep
import pharmacy_prescriptions as rx
from rx_testkit import line


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    import drug_catalog
    import pharmacy_drug_search
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {})
    monkeypatch.setattr(pharmacy_api.copying, "generic_resolver", lambda: None)
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor = first_staff(db)["staff_id"]
        yield db, actor, patient(db, actor)["patient_id"]


def save(ledger, revision=0, **fields):
    db, actor, pid = ledger
    body = {"patient": pid, "expected_revision": revision, "effective_on": "2020-01-02",
            "values": {"packs": [{"timings": ["morning"]}]}, **fields}
    return pharmacy_api.write(db, "prep-default.save", body, actor=actor)["record"]


def test_versions_do_not_modify_the_prescription(ledger):
    db, actor, pid = ledger
    original = rx.create(db, {"patient_id": pid, "issued_on": "2020-01-01", "institution": "合成",
                              "lines": [line(days=7, single="1", per_day=1, timings=["morning"])],
                              "prep_groups": [{"group_no": 1, "kind": "crush", "positions": [1]}],
                              "mixes": []}, actor=actor)
    save(ledger)
    with pytest.raises(store.Conflict):
        save(ledger)
    for patch in ({}, {"effective_on": "2020-01-01", "reason": "合成"}, {"effective_on": "9999-01-01", "reason": "合成"},
                  {"reason": "合成", "values": {"dosage": "1"}}, {"reason": "合成", "values": {"packs": [{"dose": 1}]}}):
        with pytest.raises(InvalidFields):
            save(ledger, 1, **patch)
    save(ledger, 1, reason="合成", values={"crush_all": True})
    rows = pharmacy_api.read(db, "prep-defaults", {"patient_id": pid})["items"]
    assert [item["revision"] for item in rows] == [2, 1]
    assert rows[0]["values"]["crush_all"] and not rows[1]["values"]["crush_all"]
    assert rx.prescription(db, original["prescription_id"]) == original
    for sql in ("UPDATE pharmacy_patient_prep_defaults SET reason='合成'", "DELETE FROM pharmacy_patient_prep_defaults"):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(sql)


def test_upgrade_keeps_existing_patient(tmp_path):
    folder = tmp_path / "previous"
    folder.mkdir()
    module = pharmacy_module.MODULE
    for number, name, sql in store.migrations(module.migrations):
        if number <= 30:
            (folder / name).write_text(sql, encoding="utf-8")
    path = tmp_path / "old.db"
    with closing(store.connect(path, [homecare_modules.CORE, replace(module, migrations=folder)])) as db:
        actor = first_staff(db)["staff_id"]
        pid = patient(db, actor)["patient_id"]
    with closing(connect(path)) as db:
        assert prep.defaults(db, pid) == []
        assert save((db, actor, pid))["revision"] == 1
