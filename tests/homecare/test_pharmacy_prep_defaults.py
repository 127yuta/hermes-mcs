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


def test_preparation_history_compares_only_the_same_regular_source(ledger):
    db, actor, pid = ledger
    save(ledger)
    save(ledger, 1, effective_on="2020-01-04", reason="合成の理由", values={"holder": "BOX"})

    def course(day, group=False, kind="regular", source="合成甲", reason=""):
        values = {"patient_id": pid, "issued_on": f"2020-01-{day:02}", "institution": source,
                  "lines": [line(days=7, per_day=1, timings=["morning"])], "prescription_kind": kind,
                  "prep_groups": [{"group_no": 1, "kind": "crush", "positions": [1]}] if group else [], "mixes": []}
        return pharmacy_api.write(db, "prescription.create", {"values": values, "prep_reason": reason}, actor=actor)["record"]

    course(1)
    course(2, True, "temporary")
    course(2, True, source="合成乙")
    course(3, True, reason="合成変更")
    cancelled = course(4)
    rx.void(db, cancelled["prescription_id"], "entry_error", "合成", expected_version=cancelled["version"], actor=actor)
    course(5, True)
    course(6)
    statements = []
    db.set_trace_callback(statements.append)
    items = pharmacy_api.read(db, "prep-changes", {"patient_id": pid})["items"]
    db.set_trace_callback(None)
    assert [item["date"] for item in items] == ["2020-01-06", "2020-01-04", "2020-01-03", "2020-01-02"]
    assert [item["reason"] for item in items] == ["理由の記録なし", "合成の理由", "合成変更", "理由の記録なし"]
    assert "粉砕" in items[2]["text"] and "BOX" in items[1]["text"]
    assert prep.changes(db, pid, 1) == {"items": items[:1], "unreadable": 0, "more": True}
    assert prep.changes(db, pid, 2, start="2020-01-03", end="2020-01-04") == {
        "items": items[1:3], "unreadable": 0, "more": False}
    assert sum("FROM pharmacy_prescription_lines " in sql for sql in statements) == 1
    for limit in (True, 0, 101):
        with pytest.raises(ValueError):
            prep.changes(db, pid, limit)


@pytest.mark.parametrize("column,broken", [
    ("direction", '{"form":"1","form_name":"","supplements":null}'),
    ("dosage", '{"amount":"1"}'),
    ("dosage", '{"amount":"1","unit":"錠","single":"","portions":1,"potency":"1","conversion":"","standard_unit":""}'),
])
def test_only_pairs_touching_an_unreadable_prescription_are_skipped(ledger, column, broken):
    db, actor, pid = ledger
    keys = []
    for day in range(1, 6):
        groups = [{"group_no": 1, "kind": "crush", "positions": [1]}] if day % 2 == 0 else []
        saved = rx.create(db, {"patient_id": pid, "issued_on": f"2020-01-0{day}", "institution": "合成甲",
                               "lines": [line(days=7)], "prep_groups": groups, "mixes": []}, actor=actor)
        keys.append(saved["prescription_id"])
    db.execute(f"UPDATE pharmacy_prescription_lines SET {column}=? WHERE prescription_id=?", (broken, keys[2]))
    result = pharmacy_api.read(db, "prep-changes", {"patient_id": pid})
    assert result["unreadable"] == 1 and not result["more"]
    assert [entry["prescription_id"] for entry in result["items"]] == [keys[4], keys[1]]
    # The unreadable predecessor is just outside this window. Never compare against the one before it.
    assert prep.changes(db, pid, start="2020-01-04", end="2020-01-04") == {
        "items": [], "more": False, "unreadable": 1}
    assert prep.changes(db, pid, start="2020-01-05")["unreadable"] == 0


def test_preparation_history_skips_pairs_without_prep_and_resolves_generics_once(ledger, monkeypatch):
    db, actor, pid = ledger
    for day, groups, exclusion in (
        (1, [], ""), (2, [], ""), (3, [], ""),
        (4, [{"group_no": 1, "kind": "crush", "positions": [1]}], ""),
        (5, [{"group_no": 1, "kind": "crush", "positions": [1]}], ""),
        (6, [], ""), (7, [], "moisture"),
    ):
        row = line(days=7, pack_exclusion=exclusion) if exclusion else line(days=7)
        rx.create(db, {"patient_id": pid, "issued_on": f"2020-01-0{day}", "institution": "合成甲",
                       "lines": [row], "prep_groups": groups, "mixes": []}, actor=actor)
    resolved, compared = [], []
    real_details = pharmacy_api.copying.course_details
    monkeypatch.setattr(pharmacy_api.copying, "generic_resolver", lambda: resolved.append(1) or None)
    monkeypatch.setattr(pharmacy_api.copying, "course_details",
                        lambda *args, **kwargs: compared.append(1) or real_details(*args, **kwargs))
    result = prep.changes(db, pid)
    assert [item["date"] for item in result["items"]] == ["2020-01-07", "2020-01-06", "2020-01-04"]
    assert len(resolved) == 1 and len(compared) == 4
    resolved.clear()
    compared.clear()
    assert prep.changes(db, pid, start="2020-01-01", end="2020-01-03") == {
        "items": [], "unreadable": 0, "more": False}
    assert resolved == [] and compared == []
