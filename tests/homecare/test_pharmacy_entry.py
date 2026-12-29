"""Synthetic prescription entry, forward migration, instructions and refill forecasts."""
from contextlib import closing
from dataclasses import replace
import shutil
import sqlite3

import pytest

import homecare_api
import homecare_modules
import homecare_records
import homecare_store
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_api
import pharmacy_expected as expected
import pharmacy_module
import pharmacy_prescriptions as rx
import pharmacy_sources as sources
from rx_separate_testkit import create_separate
from rx_testkit import line as rx_line


@pytest.fixture
def ledger(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor = first_staff(db)["staff_id"]
        yield db, actor, patient(db, actor)["patient_id"]


def _values(pid, count=1, **fields):
    return {"patient_id": pid, "issued_on": "2026-12-01",
            "lines": [rx_line(f"合成薬{i}", days=7, single="1", per_day=1, drug_code=f"69000{i:04}") for i in range(count)],
            "prep_groups": [], "mixes": [], **fields}


def test_existing_lines_survive_migration_and_edit(tmp_path):
    folder = tmp_path / "pharmacy-0017"
    folder.mkdir()
    for sql in sorted(pharmacy_module.MODULE.migrations.glob("*.sql"))[:17]:
        shutil.copyfile(sql, folder / sql.name)
    old = [homecare_modules.CORE, replace(pharmacy_module.MODULE, migrations=folder)]
    path = tmp_path / "homecare.db"
    with closing(homecare_store.connect(path, old)) as db:
        actor = first_staff(db)["staff_id"]
        pid = patient(db, actor)["patient_id"]
        db.execute("INSERT INTO pharmacy_prescriptions(patient_id, issued_on, institution, created_at, updated_at) "
                   "VALUES(?, '2026-12-01', '合成旧医院', 1, 1)", (pid,))
        db.executemany(
            "INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, dose, usage, days, "
            "code_system, drug_code, started_on, ended_on, line_kind, timings, per_day, daily_quantity, quantity_unit, "
            "interval_days, usage_read) VALUES(1, ?, ?, '1錠', '朝', 7, 'demo', ?, '2026-12-01', '2026-12-07', "
            "'regular', ?, 1, 1.0, '錠', 1, 'manual')",
            [(i, f"合成薬{i}", str(i), '["morning"]') for i in range(1, 31)])
        before = [dict(row) for row in db.execute("SELECT * FROM pharmacy_prescription_lines ORDER BY position")]
    with closing(connect(path)) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert "rx_lines_period" in {row["name"] for row in db.execute("PRAGMA index_list(pharmacy_prescription_lines)")}
        assert sources.institution_names(db, pid) == ["合成旧医院"]
        assert sources.previous_for_patient(db, pid)[0]["prescription_id"] == 1
        record = rx.prescription(db, 1)
        with pytest.raises(homecare_records.InvalidFields):
            rx.update(db, 1, {"note": "合成追記"}, expected_version=1, actor=actor)
        assert rx.prescription(db, 1) == record
        assert record["received_at"] is None and record["entry_method"] == record["prescription_kind"] == ""
        after = [dict(row) for row in db.execute("SELECT * FROM pharmacy_prescription_lines ORDER BY position")]
        # 0019, 0020 and 0027 leave old values intact, without inventing electronic directions.
        added = {"one_pack": None, "mixing": None, "comment": "", "rp_no": None, "times": None, "total_quantity": None,
                 "total_unit": "", "route": "", "administration": "", "mix_no": None, "pack_exclusion": "",
                 "pack_exclusion_note": "", "kind_source": "", "direction": None, "dosage": None}
        assert after == [dict(line, **added) for line in before]
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE pharmacy_prescription_lines SET position=61 WHERE position=1")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE pharmacy_prescription_lines SET drug_code=NULL WHERE position=1")
    with pytest.raises(RuntimeError, match="newer"):
        homecare_store.connect(path, old)


@pytest.mark.parametrize("count", [30, 31, 60])
def test_entry_limit_marks_and_visit_sheet(ledger, count):
    db, actor, pid = ledger
    values = _values(pid, count, received_at="2026-12-01T09:07", prescription_kind="regular")
    values["lines"][-1].update(one_pack=True, mixing=True, comment="仮" * 200)
    record = rx.create(db, values, actor=actor)
    assert len(record["lines"]) == count
    assert record["received_at"] == "2026-12-01T09:07" and record["entry_method"] == "manual"
    assert record["prescription_kind"] == "regular"
    last = pharmacy_api.sheet(db, pid)["prescriptions"][0]["lines"][-1]
    assert last["one_pack"] is True and last["mixing"] is True and last["comment"] == "仮" * 200
    assert set(last) == set(rx.LINE_FIELDS)
    with pytest.raises(homecare_records.InvalidFields) as error:
        rx.update(db, record["prescription_id"], {"lines": _values(pid, 61)["lines"], "prep_groups": [], "mixes": []},
                  expected_version=1, actor=actor)
    assert "lines.61" in error.value.fields
    assert record == rx.prescription(db, record["prescription_id"])
    edited = rx.update(db, record["prescription_id"], {"received_at": "", "prescription_kind": ""},
                       expected_version=1, actor=actor)
    assert edited["received_at"] is None and edited["prescription_kind"] == ""
    assert edited["lines"] == record["lines"] and edited["entry_method"] == "manual"


def test_invalid_entry_is_atomic_and_method_is_server_owned(ledger):
    db, actor, pid = ledger
    for value in ("2026-02-29T10:00", "2026-12-01T24:00", "2026-12-01T10:00Z", 0, False, []):
        with pytest.raises(homecare_records.InvalidFields) as error:
            rx.create(db, _values(pid, received_at=value), actor=actor)
        assert "received_at" in error.value.fields
    for fields in ({"entry_method": "import"}, {"prescription_kind": "prn"}, {"lines": _values(pid, 61)["lines"]}):
        with pytest.raises(homecare_records.InvalidFields):
            rx.create(db, _values(pid, **fields), actor=actor)
    for field, bad in (("one_pack", "false"), ("mixing", 1), ("comment", "仮" * 201)):
        with pytest.raises(homecare_records.InvalidFields) as error:
            rx.create(db, _values(pid, lines=[rx_line("合成", days=7, **{field: bad})]), actor=actor)
        assert error.value.fields == [f"lines.1.{field}"]
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 0
    saved = rx.create(db, _values(pid), actor=actor)
    with pytest.raises(homecare_records.InvalidFields):
        rx.update(db, saved["prescription_id"], {"entry_method": "read"}, actor=actor, expected_version=1)


def test_temporary_issues_do_not_replace_or_shift_the_refill_forecast(ledger):
    db, actor, pid = ledger
    temporary = _values(pid, prescription_kind="temporary", lines=[rx_line("合成臨時", days=30)])
    rx.create(db, temporary, actor=actor)
    assert expected.expected_next(db, pid) is None
    rx.create(db, _values(pid), actor=actor)
    assert expected.expected_next(db, pid) == "2026-12-08"
    for day in ("2026-12-08", "2026-12-15"):
        rx.create(db, _values(pid, issued_on=day, prescription_kind="regular"), actor=actor)
    baseline = expected.expected_with_width(db, pid)
    assert baseline["expected"] == "2026-12-22" and baseline["pairs"] == 2
    for day in ("2026-12-10", "2026-12-15", "2026-12-18"):
        rx.create(db, temporary | {"issued_on": day}, actor=actor)
    assert expected.expected_with_width(db, pid) == baseline
    latest = pharmacy_api.sheet(db, pid)["prescriptions"][0]
    assert latest["prescription_kind"] == "temporary"
    rx.update(db, latest["prescription_id"], {"prescription_kind": "regular"}, actor=actor, expected_version=1)
    assert expected.expected_next(db, pid) == "2027-01-17"


def test_source_choices_include_older_pages_and_exclude_voided_and_other_patients(ledger, monkeypatch):
    db, actor, pid = ledger
    old = rx.create(db, _values(pid, institution="合成医院", department="外科"), actor=actor)
    for index in range(21):
        create = create_separate if index else rx.create
        current = create(db, _values(pid, institution="合成医院", department="内科"), actor=actor)
    void = rx.create(db, _values(pid, institution="合成取消"), actor=actor)
    rx.void(db, void["prescription_id"], "duplicate", "", actor=actor, expected_version=1)
    other = patient(db, actor, name="合成 別人")["patient_id"]
    rx.create(db, _values(other, institution="合成別院"), actor=actor)
    page = pharmacy_api.read(db, "prescriptions", {"patient": pid, "previous": "1"})
    assert page["more"] and old not in page["items"]
    assert [row["prescription_id"] for row in page["previous"]] == [current["prescription_id"], old["prescription_id"]]
    assert all("lines" not in row and row["patient_id"] == pid for row in page["previous"])
    monkeypatch.setattr(sources, "candidates", lambda _: pytest.fail("entry must not compare all source pairs"))
    assert pharmacy_api.read(db, "sources", {"patient": pid, "purpose": "entry"})["institutions"] == ["合成医院"]
    sources.merge(db, old["source_id"], current["source_id"], "合成確認", actor=actor, expected_version=1)
    # The selected edition is unchanged. Only the source relationship with the older paper has changed.
    latest, = sources.previous_for_patient(db, pid)
    before = page["previous"][0]
    peers = before["fill_basis"]["same_day"]
    assert peers[0]["prescription_id"] == old["prescription_id"] and not peers[0]["same_source"]
    assert latest["fill_basis"]["revision"] != before["fill_basis"]["revision"]
    assert latest == {**before, "fill_basis": {**before["fill_basis"],
                      "same_day": [{**peers[0], "same_source": True}, *peers[1:]],
                      "revision": latest["fill_basis"]["revision"]}}


def test_first_page_initial_read_matches_the_client_request(ledger):
    """The patient tab's initial bundle must use the exact first-page params, or the client re-reads."""
    db, actor, pid = ledger
    rx.create(db, _values(pid, institution="合成医院"), actor=actor)
    result = homecare_api.read(db, "patient", {"patient": str(pid), "register": "1"}, registry=REGISTRY)
    page = result["register"]["pharmacy/prescriptions"]
    assert page["params"] == {"patient": str(pid), "offset": "0", "previous": "1"}
    assert page["data"]["previous"] == sources.previous_for_patient(db, pid)
    assert page["data"] == homecare_api.read(db, "pharmacy/prescriptions", page["params"], registry=REGISTRY)


def test_one_change_in_thirty_preserves_original_and_checks_version(ledger):
    db, actor, pid = ledger
    original = _values(pid, 30, received_at="2026-12-01T10:00")
    for line in original["lines"]:
        line.update(started_on="2026-12-01", ended_on="2026-12-07", one_pack=True)
    saved = rx.create(db, original, actor=actor)
    source_id = saved["prescription_id"]
    confirmed = rx.confirm_periods(db, source_id, actor=actor, registry=REGISTRY, expected_version=1)
    draft = _values(pid, issued_on="2026-12-08", copied_from=source_id,
                    lines=[dict(line, started_on=None, ended_on=None) for line in confirmed["lines"]])
    changed = draft["lines"][13]
    changed["dosage"] = {**changed["dosage"], "amount": "2", "single": "2"}
    changed.pop("dose")
    changed.pop("daily_quantity")
    with pytest.raises(homecare_store.Conflict):
        rx.create(db, draft, actor=actor, expected_source_version=1)
    other = patient(db, actor, name="合成 別人")["patient_id"]
    with pytest.raises(ValueError, match="copy_not_allowed"):
        rx.create(db, draft | {"patient_id": other}, actor=actor, expected_source_version=2)
    copy = rx.create(db, draft, actor=actor, expected_source_version=2)
    assert copy["entry_method"] == "copy" and copy["received_at"] is None
    assert copy["period_confirmed_by"] is copy["period_confirmed_at"] is None
    assert all(line["ended_on"] is None and line["one_pack"] for line in copy["lines"])
    assert sum(a["dose"] != b["dose"] for a, b in zip(confirmed["lines"], copy["lines"])) == 1
    assert rx.prescription(db, source_id) == confirmed
