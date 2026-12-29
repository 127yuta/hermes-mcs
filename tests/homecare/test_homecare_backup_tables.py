"""The backup inventory's table list is declared by each module and composed without changing the saved format."""
from __future__ import annotations

import contextlib
import re

import pytest

import backup_evidence
import homecare_backup_tables
import homecare_catalog
import homecare_store
import homecare_tables
import pharmacy_tables
from homecare_modules import CORE
from homecare_schema_contract import META_TABLES

MODULES = {module.name: module for module in (CORE, *homecare_catalog.AVAILABLE.values())}


def test_every_shipped_module_takes_part():
    assert list(homecare_backup_tables.DECLARED) == list(MODULES)
    assert backup_evidence.HOMECARE_COUNT_TABLES == tuple(homecare_backup_tables.TABLES)


@pytest.mark.parametrize("table", homecare_backup_tables.TABLES)
def test_a_listed_table_belongs_to_its_module_and_names_the_migration_that_creates_it(table):
    owner, introduced = homecare_backup_tables.TABLES[table]
    if table in META_TABLES:
        assert (owner, introduced) == ("core", 1)
        return
    assert table in MODULES[owner].tables
    creates = re.compile(rf"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{table}\b", re.IGNORECASE)
    created = [number for number, _name, sql in homecare_store.migrations(MODULES[owner].migrations)
               if creates.search(sql)]
    assert created and created[0] == introduced


@pytest.mark.parametrize("owner", [homecare_tables, pharmacy_tables])
def test_every_table_is_either_counted_or_named_as_uncounted(owner):
    counted = set(owner.BACKUP_TABLES) - META_TABLES
    assert not counted & owner.BACKUP_UNCOUNTED
    assert counted | owner.BACKUP_UNCOUNTED == set(owner.TABLES)


@pytest.mark.parametrize("table", ["patient_absences", "pharmacy_usage_presets", "document_versions",
                                   "document_provisions", "pharmacy_checklist_decisions",
                                   "pharmacy_read_sources", "pharmacy_read_prescriptions",
                                   "pharmacy_dispensing_sources", "pharmacy_dispensing_source_lines",
                                   "pharmacy_dispensing_source_versions", "pharmacy_dispensing_source_pairs",
                                   "pharmacy_instruction_versions",
                                   "pharmacy_instructions",
                                   "pharmacy_instruction_targets"])
def test_a_backup_without_a_table_its_migrations_created_is_refused(tmp_path, table):
    with contextlib.closing(homecare_store.connect(tmp_path / "homecare.db", tuple(MODULES.values()))) as db:
        assert set(homecare_store.verified_backup_versions(db)) == set(MODULES)
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute(f"DROP TABLE {table}")
        assert homecare_store.verified_backup_versions(db) is None


def test_a_table_declared_twice_is_refused():
    with pytest.raises(ValueError, match="staff is declared by both core and nursing"):
        homecare_backup_tables.compose({"core": {"staff": 1}, "nursing": {"staff": 1}})


def test_the_saved_format_keeps_its_first_tables_required():
    required = set(backup_evidence.HOMECARE_COUNT_TABLES) - backup_evidence.HOMECARE_COUNT_TABLES_ADDED
    assert required == backup_evidence._HOMECARE_FIRST_TABLES
