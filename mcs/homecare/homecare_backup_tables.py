"""The home-care tables a backup inventory counts, composed from what the core and each shipped module declare.

A backup bundle saves one count per listed table, so the list is part of the saved format: it is a chosen
subset of the tables, not all of them. Each owner declares its own in ``BACKUP_TABLES`` (table -> the
migration of that owner that introduced it); a new occupation module only adds its line to ``homecare_shipped.SHIPPED``.

Every shipped module counts, enabled or not, because a backup may hold a module that is switched off now.
The list comes from the shipped code only, never from the file under inspection. This reads the table
declarations directly instead of ``homecare_catalog``, whose modules bring in every screen and API: the
updater and the health check load this through ``backup_evidence``.
"""
from __future__ import annotations

import importlib

import homecare_shipped
import homecare_tables

DECLARED = {"core": homecare_tables.BACKUP_TABLES,
            **{name: importlib.import_module(f"{name}_tables").BACKUP_TABLES for name in homecare_shipped.SHIPPED}}


def compose(declared):
    """``{table: (module, introducing migration)}`` in declaration order; a table has exactly one owner."""
    composed = {}
    for module, tables in declared.items():
        for table, introduced in tables.items():
            if table in composed:
                raise ValueError(f"{table} is declared by both {composed[table][0]} and {module}")
            composed[table] = (module, introduced)
    return composed


TABLES = compose(DECLARED)
