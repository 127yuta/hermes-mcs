"""Synthetic checks for the care-board script manifest gate."""
import importlib.util
import json
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "ci" / "local_chat_script_manifest.py"
_spec = importlib.util.spec_from_file_location("local_chat_script_manifest", _PATH)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

KIT = 'const kit = {}, registry = [];\nfunction make(tag) {return document.createElement(tag);}\n'
VIEW = 'registry.push("view");\nfunction showView() {return make("p");}\n'


def _tree(root, scripts, *, server=None, page=None):
    views = root / gate.VIEWS
    views.mkdir(parents=True, exist_ok=True)
    (root / "ci").mkdir(exist_ok=True)
    for name, source in scripts.items():
        (views / name).write_text(source, encoding="utf-8")
    assets = root / gate.ASSETS
    assets.parent.mkdir(parents=True, exist_ok=True)
    assets.write_text(f"_SCRIPTS = {tuple(server or scripts)!r}\n", encoding="utf-8")
    (views / "index.html").write_text("".join(
        f'  <script src="{name}" defer></script>\n' for name in page or server or scripts), encoding="utf-8")
    return root


@pytest.fixture
def tree(tmp_path):
    root = _tree(tmp_path, {"kit.js": KIT, "view.js": VIEW})
    assert gate.main(["--write"], root) == 0
    return root


def _write(root, name, source):
    (root / gate.VIEWS / name).write_text(source, encoding="utf-8")


def _names(source):
    return {name for name, _ in gate.scan(source).references}


def test_manifest_records_provides_needs_and_load_time_use(tree, capsys):
    manifest = json.loads((tree / gate.MANIFEST).read_text(encoding="utf-8"))
    assert manifest == {"environment": ["document"], "scripts": [
        {"name": "kit.js", "provides": ["kit", "make", "registry"], "needs": {}, "needs_at_load": {}},
        {"name": "view.js", "provides": ["showView"], "needs": {"kit.js": ["make", "registry"]},
         "needs_at_load": {"kit.js": ["registry"]}}]}
    capsys.readouterr()
    assert gate.main([], tree) == 0
    assert "2 scripts, 4 globals, 2 cross-file needs" in capsys.readouterr().out


@pytest.mark.parametrize("source, message", [
    (VIEW + "function more() {return kit;}\n", "view.js:3: undeclared reference to kit (kit.js)"),
    (VIEW + "make('p');\n", "view.js:3: undeclared load-time use of make (kit.js)"),
    (VIEW + "function more() {return mkae();}\n", "view.js:3: mkae is defined by no script"),
    (VIEW + "function make() {}\n", "view.js:3: global make is already defined by kit.js"),
    (VIEW + "const text = 'open\n", "view.js: cannot analyze: line 3: unterminated string"),
])
def test_new_implicit_dependency_fails(tree, capsys, source, message):
    _write(tree, "view.js", source)
    assert gate.main([], tree) == 1
    assert message in capsys.readouterr().out


def test_removed_provider_symbol_fails_in_its_consumer(tree, capsys):
    _write(tree, "kit.js", KIT.replace("function make", "function build"))
    assert gate.main([], tree) == 1
    assert "view.js:2: make is defined by no script" in capsys.readouterr().out


def test_private_global_and_dropped_need_are_only_notices(tree, capsys):
    _write(tree, "view.js", 'registry.push("view");\nfunction showView() {return helper();}\nfunction helper() {}\n')
    assert gate.main([], tree) == 0
    out = capsys.readouterr().out
    assert "notice: view.js: needs make (kit.js) is no longer used" in out
    assert "notice: view.js: new global helper is not recorded" in out


@pytest.mark.parametrize("change, message", [
    (lambda root: _write(root, "extra.js", ""), "extra.js: not in _SCRIPTS"),
    (lambda root: (root / gate.VIEWS / "view.js").unlink(), "view.js: in _SCRIPTS but the file is gone"),
    (lambda root: _tree(root, {"kit.js": KIT, "view.js": VIEW, "extra.js": ""}), "extra.js: not in the manifest"),
    (lambda root: _tree(root, {}, server=["kit.js", "view.js"], page=["view.js", "kit.js"]),
     "index.html and _SCRIPTS"),
    (lambda root: _tree(root, {}, server=["view.js", "kit.js"]),
     "view.js:1: uses registry while loading, but kit.js loads later"),
])
def test_file_and_order_drift_fails(tree, capsys, change, message):
    change(tree)
    assert gate.main([], tree) == 1
    assert message in capsys.readouterr().out


def test_manifest_order_must_match_even_without_load_time_use(tmp_path, capsys):
    scripts = {"a.js": "function a() {}\n", "b.js": "function b() {}\n"}
    _tree(tmp_path, scripts)
    assert gate.main(["--write"], tmp_path) == 0
    _tree(tmp_path, {}, server=["b.js", "a.js"])
    assert gate.main([], tmp_path) == 1
    assert "the manifest order differs from the load order" in capsys.readouterr().out


def test_write_refuses_what_a_manifest_cannot_declare_away(tree):
    before = (tree / gate.MANIFEST).read_bytes()
    _write(tree, "view.js", VIEW + "function make() {}\n")
    assert gate.main(["--write"], tree) == 1
    assert (tree / gate.MANIFEST).read_bytes() == before


def test_missing_manifest_fails(tmp_path):
    assert gate.main([], _tree(tmp_path, {"kit.js": KIT})) == 1


@pytest.mark.parametrize("source", [
    "// make\n/* make */\n",
    "const a = 'make', b = \"make\", c = `make ${1} make`;",
    r"const a = /make[/]\/make/g, b = 'x'.replace(/make/, '');",
    "if (1) /make/.test('x');",
    "const a = {make: 1, b: 2}; a.make; a?.make;",
    "const a = {make() {return 1;}, get make2() {return 2;}};",
    "function f(make) {return make;}",
    "function f({x: make, y: [other = 1]}, ...rest) {return [make, other, rest];}",
    "const f = make => make + 1, g = (make = 1) => make;",
    "function f() {const {make} = {}; return make;}",
    "function f() {if (1) {var make = 1;} return make;}",
    "for (const make of []) make.x();",
    "try {} catch (make) {make.x();}",
    "(function make() {make();})();",
    "class Local {make() {}}",
])
def test_text_properties_and_local_names_are_not_references(source):
    assert "make" not in _names(source)


@pytest.mark.parametrize("source", [
    "const a = `x ${`y ${make()}`} z`;",
    "const a = {make};",
    "const a = {key: make, ...make};",
    "const a = 1 ? make : 2;",
    "const a = 4 / make / 2;",
    "function f(x = make) {return x;}",
    "function f() {const {x = make} = {}; return x;}",
    "function f() {{const make = 1;} return make;}",
    "const f = make => make; make();",
    "const f = [x => x ? 1 : 2, make];",
    "switch (1) {case make: break;}",
    "globalThis.make?.();",
    "if (typeof make === 'function') make();",
])
def test_real_references_are_found(source):
    assert "make" in _names(source)


def test_only_code_outside_functions_counts_as_load_time_use():
    script = gate.scan("typeof guarded; now(); const f = () => later(); function g() {later2();}")
    assert set(script.load_references) == {"now"}
    assert _names("now(); const f = () => later();") == {"now", "later"}


def test_top_level_declarations_are_globals():
    script = gate.scan("let a = 1, {b, c: [d]} = {};\nasync function e() {}\nclass F {}\nwindow.g = 1;\n"
                       "for (const h of []) {}\n{const i = 1;}\n")
    assert set(script.provides) == {"a", "b", "d", "e", "F", "g"}
