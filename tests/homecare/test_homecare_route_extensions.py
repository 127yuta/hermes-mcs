"""機能別の経路モジュールの合流（#1198）: 移した経路の宣言、二重登録の拒否、符号の合流 — 完全合成。"""
import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import homecare_api
import homecare_registry
import homecare_route_extensions as extensions
import homecare_transcript_routes as transcript_routes

CORE: dict[str, Any] = {
    "READS": {"core-read": homecare_registry.read(lambda *_: None, subject="office")},
    "WRITES": {"core.write": homecare_registry.write(lambda *_: None, level="nonclinical_write"),
               "core.direct": homecare_registry.write(lambda *_: None, level="nonclinical_write")},
    "ROW_REFS": {"core.write": (("id", "visits", "visit_id", False),)},
    "DIRECT": frozenset({"core.direct"}),
    "ERRORS": frozenset({"core_code"}),
}


def _module(**tables):
    return SimpleNamespace(**{"READS": {}, "WRITES": {}, "ROW_REFS": {}, "DIRECT": frozenset(),
                              "ERRORS": frozenset(), **tables})


def _part(table, name):
    """One registration of ``name`` in ``table``, in that table's own shape."""
    return frozenset({name}) if table in ("DIRECT", "ERRORS") else {name: next(iter(CORE[table].values()))}


def _merge(monkeypatch, *modules):
    monkeypatch.setattr(extensions, "MODULES", modules)
    return dict(zip(CORE, extensions.merged(*CORE.values()), strict=True))


def test_the_transcript_routes_keep_their_declarations_in_the_core_tables():
    read = {"actor": "none", "transactional": False, "idempotent": True, "kind": "read", "subject": "patient"}
    assert {name: homecare_api.READS[name] for name in ("transcript", "transcript-segments", "audio-clip")} == {
        "transcript": {"handler": transcript_routes.read_transcript, **read},
        "transcript-segments": {"handler": transcript_routes.read_segments, **read},
        "audio-clip": {"handler": transcript_routes.serve_clip, **read}}
    assert homecare_api.WRITES["audio.transcribe"] == {
        "handler": transcript_routes.write_transcribe, "actor": "required", "transactional": True,
        "idempotent": False, "kind": "write", "level": "nonclinical_write"}
    assert homecare_api._WRITE_ROW_REFS["audio.transcribe"] == (("visit", "visits", "visit_id", False),)


def test_every_table_of_a_module_is_added_and_the_core_tables_stay_as_they_were(monkeypatch):
    before = {table: set(names) for table, names in CORE.items()}
    merged = _merge(monkeypatch, _module(**{table: _part(table, "first") for table in CORE}),
                    _module(**{table: _part(table, "second") for table in CORE}))
    for table, names in merged.items():
        assert set(names) == before[table] | {"first", "second"}, table
        assert set(CORE[table]) == before[table], table


@pytest.mark.parametrize("table", sorted(CORE))
def test_a_name_registered_twice_is_refused_in_every_table(monkeypatch, table):
    taken = next(iter(CORE[table]))
    with pytest.raises(RuntimeError, match=taken):
        _merge(monkeypatch, _module(**{table: _part(table, taken)}))
    with pytest.raises(RuntimeError, match="twice"):
        _merge(monkeypatch, *[_module(**{table: _part(table, "twice")})] * 2)


def test_a_module_that_leaves_out_a_table_is_refused(monkeypatch):
    module = _module()
    del module.DIRECT
    with pytest.raises(AttributeError, match="DIRECT"):
        _merge(monkeypatch, module)


def test_no_route_module_imports_the_core_api():
    for module in extensions.MODULES:
        imported = set()
        for node in ast.walk(ast.parse(Path(module.__file__).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
        assert "homecare_api" not in imported, module.__name__
