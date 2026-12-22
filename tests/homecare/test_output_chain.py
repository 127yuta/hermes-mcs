"""Synthetic-only tamper checks for the output-record hash chain."""
import pytest

import homecare_catalog
import homecare_output_chain as chain
import homecare_outputs as outputs
import homecare_records as records
import homecare_store
import mcs_compliance

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(homecare_store.default_path(tmp_path), REGISTRY.modules)
    yield connection
    connection.close()


def _actor(db):
    row = db.execute("SELECT staff_id FROM staff").fetchone()
    return row[0] if row else records.create(
        db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY)["staff_id"]


def _record(db, count=1):
    actor = _actor(db)
    for number in range(count):
        with homecare_store.transaction(db):
            outputs.record_output(db, actor, "report", {"n": number}, "csv", "basic", number)


def _edit(db, table, statement):
    """What someone with the file can do: drop the append-only trigger, then change the row."""
    for event in ("update", "delete"):
        db.execute(f"DROP TRIGGER IF EXISTS {table}_append_only_{event}")
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute(statement)


def test_chained_records_verify_and_the_checkpoint_holds_as_records_are_added(db):
    _record(db, 2)
    first = chain.verify(db)
    assert first["ok"] and first["records"] == 2 and first["unchained"] == 0
    _record(db)
    assert chain.verify(db, checkpoint=(2, first["head"]))["ok"]


@pytest.mark.parametrize("table,statement,problem", [
    ("output_events", "UPDATE output_events SET row_count=99 WHERE output_id=2", "record_changed"),
    ("output_events", "DELETE FROM output_events WHERE output_id=2", "record_changed"),
    ("output_events", "DELETE FROM output_events WHERE output_id=3", "record_missing"),
    ("output_event_chain", "DELETE FROM output_event_chain WHERE output_id=2", "record_not_chained"),
])
def test_an_edit_or_removal_inside_the_chain_is_reported(db, table, statement, problem):
    _record(db, 3)
    _edit(db, table, statement)
    result = chain.verify(db)
    assert not result["ok"] and result["problem"] == problem


@pytest.mark.parametrize("keep", [2, 0])
def test_removing_the_newest_records_shows_only_against_a_checkpoint(db, keep):
    _record(db, 3)
    head = chain.verify(db)["head"]
    _edit(db, "output_event_chain", f"DELETE FROM output_event_chain WHERE output_id>{keep}")
    _edit(db, "output_events", f"DELETE FROM output_events WHERE output_id>{keep}")
    assert chain.verify(db)["ok"]
    assert chain.verify(db, checkpoint=(3, head))["problem"] == "records_missing"


def test_records_from_before_the_chain_are_counted_not_judged(db):
    db.execute("INSERT INTO output_events(at,actor_staff_id,report,scope_json,format,fieldset,row_count) "
               "VALUES(1.0,?,'report','{}','csv','basic',1)", (_actor(db),))
    _record(db, 2)
    result = chain.verify(db)
    assert result["ok"] and result["records"] == 2 and result["unchained"] == 1


def test_command_reads_the_ledger_under_the_root(db, tmp_path, monkeypatch, capsys):
    _record(db)
    monkeypatch.setattr(mcs_compliance.mcs_util, "HOME", str(tmp_path))
    assert mcs_compliance.main(["output-log", "verify"]) == 0
    assert '"records": 1' in capsys.readouterr().out
    _edit(db, "output_events", "UPDATE output_events SET row_count=99")
    assert mcs_compliance.main(["output-log", "verify"]) == 1


def test_command_checks_the_ledger_named_on_the_command_line(db, tmp_path, monkeypatch, capsys):
    _record(db)
    monkeypatch.setattr(mcs_compliance.mcs_util, "HOME", str(tmp_path / "elsewhere"))
    named = str(homecare_store.default_path(tmp_path))
    assert mcs_compliance.main(["output-log", "verify", "--homecare-db", named]) == 0
    assert '"records": 1' in capsys.readouterr().out
    assert mcs_compliance.main(["output-log", "verify", "--homecare-db", str(tmp_path / "missing.db")]) == 1
    assert "ledger_not_found" in capsys.readouterr().out


def test_a_site_without_the_ledger_has_nothing_to_check(tmp_path):
    assert mcs_compliance.verify_outputs(tmp_path) == {"ok": True, "records": 0, "state": "no_homecare_ledger"}
    assert not mcs_compliance.verify_outputs(tmp_path, checkpoint=(1, "a" * 64))["ok"]


def test_command_reports_a_removed_chain_and_a_binary_value_and_rejects_a_bad_checkpoint(db, tmp_path, monkeypatch, capsys):
    _record(db)
    monkeypatch.setattr(mcs_compliance.mcs_util, "HOME", str(tmp_path))
    assert mcs_compliance.main(["output-log", "verify", "--checkpoint", "1:" + "z" * 64]) != 0
    assert "checkpoint_invalid" in capsys.readouterr().out
    _edit(db, "output_events", "UPDATE output_events SET scope_json=x'00ff'")
    assert chain.verify(db)["problem"] == "record_changed"
    db.execute("DROP TABLE output_event_chain")
    assert mcs_compliance.verify_outputs(tmp_path)["problem"] == "chain_table_missing"
