"""機能別の経路モジュールの合流（#1198）: 移した経路の宣言、二重登録の拒否、符号の合流 — 完全合成。"""
import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import homecare_api
import homecare_registry
import homecare_routes_extensions as extensions
import homecare_transcript_routes as transcript_routes

VISIT_REFS = (("id", "visits", "visit_id", False),)
CORE: dict[str, Any] = {
    "READS": {"core-read": homecare_registry.read(lambda *_: None, subject="office")},
    "WRITES": {"core.write": homecare_registry.write(lambda *_: None, level="nonclinical_write", row_refs=VISIT_REFS),
               "core.direct": homecare_registry.write(lambda *_: None, level="nonclinical_write")},
    "ROW_REFS": {"core.write": VISIT_REFS},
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
    read = {"actor": "none", "transactional": False, "idempotent": True, "kind": "read", "subject": "patient",
            "level": "read_only", "effect": None, "scope": homecare_registry.Scope()}
    assert {name: homecare_api.READS[name] for name in ("transcript", "transcript-segments", "audio-clip")} == {
        "transcript": {"handler": transcript_routes.read_transcript, **read},
        "transcript-segments": {"handler": transcript_routes.read_segments, **read},
        "audio-clip": {"handler": transcript_routes.serve_clip, **read}}
    target_refs = (("visit", "visits", "visit_id", False), ("meeting", "patient_meetings", "meeting_id", False))
    assert homecare_api.WRITES["audio.transcribe"] == {
        "handler": transcript_routes.write_transcribe, "actor": "required", "transactional": True,
        "idempotent": False, "kind": "write", "level": "nonclinical_write",
        "dated_request_key": False, "effect": None, "scope": homecare_registry.Scope(target_refs)}
    assert homecare_api._WRITE_ROW_REFS["audio.transcribe"] == target_refs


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


@pytest.mark.parametrize("extension", [False, True])
@pytest.mark.parametrize("table,entry", [
    ("READS", homecare_registry.read(print, subject="patient", row_refs=VISIT_REFS)),
    ("WRITES", homecare_registry.write(print, level="nonclinical_write", alternate=("visit", VISIT_REFS))),
    ("WRITES", homecare_registry.write(print, level="nonclinical_write", office_wide=True)),
    ("WRITES", homecare_registry.write(print, level="read_only", transactional=False, snapshot=True)),
    ("WRITES", homecare_registry.write(print, level="nonclinical_write", row_refs=VISIT_REFS)),
])
def test_core_rejects_a_scope_the_dispatcher_cannot_apply(monkeypatch, extension, table, entry):
    # The last case declares a row reference but omits it from the write index.
    route = {"unsupported": entry}
    with pytest.raises(RuntimeError, match="unsupported core .*: unsupported$"):
        if extension:
            _merge(monkeypatch, _module(**{table: route}))
        else:
            monkeypatch.setattr(extensions, "MODULES", ())
            extensions.merged(route if table == "READS" else {}, route if table == "WRITES" else {},
                              {}, frozenset(), frozenset())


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


def test_adding_a_route_module_does_not_request_the_road_map_checks():
    repo = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "careboard_ci_selection", repo / "scripts/development/careboard_demo/ci_selection.py")
    assert spec and spec.loader
    selection = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(selection)
    changed = f"mcs/homecare/core/{extensions.__name__}.py"
    assert selection.select_with_reason([changed])[0] == "smoke"
