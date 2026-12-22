"""A released home-care migration is never edited (#1165).

The ledger records each applied file's digest and refuses to open when the file changed, so an edit that looks
harmless in a fresh database stops every installed one. Add the next release's files to the fixture when it is out.
"""
from __future__ import annotations

import json
from pathlib import Path

import homecare_store
from homecare_testkit import REGISTRY

RELEASED = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "homecare_released_migrations.json")
                      .read_text(encoding="utf-8"))["modules"]


def test_released_migration_files_are_unchanged():
    current = {module.name: {name: digest for _number, name, _sql, digest
                             in homecare_store._compiled_migrations(module.migrations)}
               for module in REGISTRY.modules}
    for module, files in RELEASED.items():
        changed = {name for name, digest in files.items() if current[module].get(name) != digest}
        assert not changed, f"{module}: released migrations changed or removed; add a new migration instead"
