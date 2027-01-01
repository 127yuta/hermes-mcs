"""Synthetic checks for the care-board script manifest gate."""
import importlib.util
import json
import re
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "ci" / "local_chat_script_manifest.py"
_spec = importlib.util.spec_from_file_location("local_chat_script_manifest", _PATH)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

KIT = 'const kit = {}, registry = [];\nfunction make(tag) {return document.createElement(tag);}\n'
VIEW = 'registry.push("view");\nfunction showView() {return make("p");}\n'


def _tree(root, scripts, *, server=None, page=None, owners=None):
    views = root / gate.VIEWS
    views.mkdir(parents=True, exist_ok=True)
    (root / "ci").mkdir(exist_ok=True)
    for name, source in scripts.items():
        (views / name).write_text(source, encoding="utf-8")
    assets = root / gate.ASSETS
    assets.parent.mkdir(parents=True, exist_ok=True)
    # the real server module, so its own bundling rule judges the synthetic page
    source, count = re.subn(r"^_SCRIPTS = [^\n]*$", lambda _: f"_SCRIPTS = {tuple(server or scripts)!r}",
                            (gate.ROOT / gate.ASSETS).read_text(encoding="utf-8"), flags=re.M)
    assert count == 1
    source, count = re.subn(r"^PAGE_SCRIPTS = \{.*?^\}", "PAGE_SCRIPTS = {}", source, flags=re.S | re.M)
    assert count == 1
    if owners is not None:
        source, count = re.subn(r"^_SCRIPT_OWNERS = .*$", f"_SCRIPT_OWNERS = {owners!r}", source, flags=re.M)
        assert count == 1
    assets.write_text(source, encoding="utf-8")
    if not (root / gate.MANIFEST).exists():
        (root / gate.MANIFEST).write_text('{"environment": ["document"], "max_mutual_needs": 0, "scripts": []}', encoding="utf-8")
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
    assert manifest == {"environment": ["document"], "max_mutual_needs": 0, "scripts": [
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


def _limit(root, value=None):
    path = root / gate.MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if value is not None:
        manifest["max_mutual_needs"] = value
        path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest["max_mutual_needs"]


def test_a_new_pair_of_scripts_that_need_each_other_fails_even_with_write(tree, capsys):
    _write(tree, "kit.js", KIT + "function home() {return showView();}\n")
    before = (tree / gate.MANIFEST).read_bytes()
    for arguments in ([], ["--write"]):
        assert gate.main(arguments, tree) == 1
        out = capsys.readouterr().out
        assert "1 pairs of scripts need each other, the limit is 0; new: kit.js and view.js" in out
        assert "--write does not raise the limit" in out
    assert (tree / gate.MANIFEST).read_bytes() == before
    # an intended pair is admitted by hand, and only then recorded
    _limit(tree, 1)
    assert gate.main(["--write"], tree) == 0 == gate.main([], tree)
    assert _limit(tree) == 1


def test_write_lowers_the_limit_when_a_pair_disappears(tree):
    _limit(tree, 5)
    assert gate.main([], tree) == 0, "fewer pairs than the limit are not a violation"
    assert gate.main(["--write"], tree) == 0
    assert _limit(tree) == 0


@pytest.mark.parametrize("limit", [None, "83", True, -1])
def test_a_missing_or_invalid_limit_fails(tree, limit):
    path = tree / gate.MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    del manifest["max_mutual_needs"]
    if limit is not None:
        manifest["max_mutual_needs"] = limit
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert gate.main([], tree) == gate.main(["--write"], tree) == 1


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


def test_module_declared_scripts_scan_at_their_anchor_without_loading_on_the_page(tmp_path, capsys):
    extra = 'registry.push("extra");\nfunction extraWork() {return make("p");}\n'
    _tree(tmp_path, {"kit.js": KIT, "view.js": VIEW, "extra.js": extra}, server=["kit.js", "view.js"])
    assets = tmp_path / gate.ASSETS
    assets.write_text(assets.read_text(encoding="utf-8")
                      + '\nMODULE_ASSETS = {"nursing": ModuleAssets(scripts=(AssetGroup(("extra.js",), "view.js"),))}\n',
                      encoding="utf-8")
    assert gate.main(["--write"], tmp_path) == 0
    manifest = json.loads((tmp_path / gate.MANIFEST).read_text(encoding="utf-8"))
    assert [row["name"] for row in manifest["scripts"]] == ["kit.js", "extra.js", "view.js"]
    row = manifest["scripts"][1]
    assert row["needs"] == {"kit.js": ["make", "registry"]}
    assert row["needs_at_load"] == {"kit.js": ["registry"]}
    assert gate.main([], tmp_path) == 0
    # a declared file that disappears is a violation, and a group whose anchor is not on the page is inert
    (tmp_path / gate.VIEWS / "extra.js").unlink()
    assert gate.main([], tmp_path) == 1
    assert "extra.js: in the module asset declarations but the file is gone" in capsys.readouterr().out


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


@pytest.mark.parametrize("arguments", [[], ["--write"]])
def test_missing_manifest_fails(tree, arguments):
    (tree / gate.MANIFEST).unlink()
    assert gate.main(arguments, tree) == 1
    assert not (tree / gate.MANIFEST).exists()


def test_write_never_admits_an_undefined_name_as_a_browser_name(tree, capsys):
    before = (tree / gate.MANIFEST).read_bytes()
    _write(tree, "kit.js", KIT.replace("function make", "function build"))   # view.js still calls make
    assert gate.main(["--write"], tree) == 1
    assert "view.js:2: make is defined by no script" in capsys.readouterr().out
    assert (tree / gate.MANIFEST).read_bytes() == before
    # a browser name is admitted only by editing the allowlist, and --write keeps the edit
    _write(tree, "kit.js", KIT + "function wide() {return innerWidth;}\n")
    assert gate.main(["--write"], tree) == 1
    manifest = json.loads(before)
    manifest["environment"].append("innerWidth")
    (tree / gate.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    assert gate.main(["--write"], tree) == 0
    assert json.loads((tree / gate.MANIFEST).read_text(encoding="utf-8"))["environment"] == ["document", "innerWidth"]
    assert gate.main([], tree) == 0


def test_script_listed_twice_everywhere_fails(tree, capsys):
    _tree(tree, {}, server=["kit.js", "view.js", "view.js"])
    assert gate.main([], tree) == 1
    out = capsys.readouterr().out
    assert "view.js: listed twice in _SCRIPTS" in out
    assert "the server cannot bundle these script tags" in out


@pytest.mark.parametrize("before, after", [
    ("</script>\n  <script", "</script>\n\n  <script"),
    ("</script>\n  <script", "</script>\n  <!-- views -->\n  <script"),
    ("</script>\n  <script", "</script><script"),
    ('"view.js" defer', '"view.js" async'),
])
def test_script_tags_the_server_cannot_bundle_fail(tree, capsys, before, after):
    page = tree / gate.VIEWS / "index.html"
    text = page.read_text(encoding="utf-8")
    assert before in text
    page.write_text(text.replace(before, after), encoding="utf-8")
    assert gate.main([], tree) == 1
    out = capsys.readouterr().out
    assert "the server cannot bundle these script tags" in out
    assert "different scripts or orders" not in out


KIT_TAG = '  <script src="kit.js" defer></script>\n'
VIEW_TAG = '  <script src="view.js" defer></script>\n'


@pytest.mark.parametrize("page, missing", [
    ("  <!-- " + KIT_TAG.strip() + " -->\n" + VIEW_TAG, "1 script(s) of _SCRIPTS: kit.js"),
    ("  <!--\n" + KIT_TAG + "  -->\n" + VIEW_TAG, "1 script(s) of _SCRIPTS: kit.js"),
    (KIT_TAG + "  <!--\n" + VIEW_TAG + "  -->\n", "1 script(s) of _SCRIPTS: view.js"),
    # the lines stay one intact block, so the server's own rule accepts them
    ("  <!--\n" + KIT_TAG + VIEW_TAG + "  -->\n", "2 script(s) of _SCRIPTS: kit.js, view.js"),
])
def test_commented_out_script_tags_are_reported_as_missing(tree, capsys, page, missing):
    (tree / gate.VIEWS / "index.html").write_text(page, encoding="utf-8")
    assert gate.main([], tree) == 1
    assert "index.html does not load " + missing in capsys.readouterr().out


def test_an_old_tag_left_in_a_comment_is_not_a_loaded_script(tree):
    (tree / gate.VIEWS / "index.html").write_text(
        '  <!-- <script src="old.js" defer></script> -->\n' + KIT_TAG + VIEW_TAG, encoding="utf-8")
    assert gate.main([], tree) == 0


@pytest.mark.parametrize("declaration", ["const late = 1;", "let late;", "class late {}", "const {late} = {};"])
def test_load_time_typeof_of_a_later_lexical_global_fails(tmp_path, capsys, declaration):
    _tree(tmp_path, {"first.js": 'if (typeof late !== "undefined") {}\n', "last.js": declaration + "\n"})
    assert gate.main(["--write"], tmp_path) == 1
    assert "first.js:1: typeof late throws while loading: last.js" in capsys.readouterr().out


@pytest.mark.parametrize("first, last", [
    ('if (typeof late === "function") {}', "function late() {}"),       # hoisted in the bundle
    ('if (typeof late !== "undefined") {}', "var late = 1;"),
    ('if (typeof document !== "undefined") {}', "const late = 1;"),     # declared by no script
    ('function f() {return typeof late;}', "const late = 1;"),          # runs after loading
])
def test_safe_typeof_probes_pass(tmp_path, first, last):
    _tree(tmp_path, {"first.js": first + "\n", "last.js": last + "\n"})
    assert gate.main(["--write"], tmp_path) == 0
    assert gate.main([], tmp_path) == 0


def test_typeof_a_property_reads_the_object(tmp_path, capsys):
    _tree(tmp_path, {"first.js": "typeof late.key;\n", "last.js": "var late = {};\n"})
    assert gate.main(["--write"], tmp_path) == 1
    assert "first.js:1: uses late while loading, but last.js loads later" in capsys.readouterr().out


@pytest.mark.parametrize("declaration, exists", [
    ("const shared = 1;", False), ("let shared = 1;", False), ("class shared {}", False),
    ("var shared = 1;", True), ("function shared() {}", True), ("window.shared = 1;", True),
    ("const shared = 1; window.shared = shared;", True),
])
def test_global_object_access_needs_a_real_property(tmp_path, capsys, declaration, exists):
    _tree(tmp_path, {"kit.js": declaration + "\n", "view.js": "function f() {return shared;}\n"})
    (tmp_path / gate.MANIFEST).write_text('{"environment": ["globalThis", "window"], "max_mutual_needs": 0, "scripts": []}', encoding="utf-8")
    assert gate.main(["--write"], tmp_path) == 0                       # the bare name always works
    _write(tmp_path, "view.js", "function f() {return globalThis.shared;}\n")
    assert gate.main([], tmp_path) == (0 if exists else 1)
    assert ("globalThis.shared does not exist" in capsys.readouterr().out) is not exists


def test_a_local_named_self_is_not_the_global_object():
    assert gate.scan("function f() {const self = this; return self.make;}").references == {}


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


def test_a_separate_page_is_checked_against_its_own_scripts_only(tree, capsys):
    assets = tree / gate.ASSETS
    assets.write_text(assets.read_text(encoding="utf-8").replace(
        "PAGE_SCRIPTS = {}", 'PAGE_SCRIPTS = {"own.html": (("own-kit.js", "kit.js"), ("own.js", "own.js"))}'), encoding="utf-8")
    page = tree / gate.VIEWS / "own.html"
    page.write_text('<script src="own-kit.js" defer></script>\n<script src="own.js" defer></script>\n', encoding="utf-8")
    _write(tree, "own.js", 'const draft = make("p");\n')
    assert gate.main([], tree) == 0
    _write(tree, "own.js", "const kit = showView();\n")        # view.js is not loaded there
    capsys.readouterr()
    assert gate.main([], tree) == 1
    out = capsys.readouterr().out
    assert "own.js:1: global kit is already defined by kit.js on own.html" in out
    assert "own.js:1: showView is defined by no script of own.html" in out
    _write(tree, "own.js", 'const draft = make("p");\nfunction once() {}\nfunction once() {}\n')
    assert gate.main([], tree) == 1
    assert "own.js: global once is declared twice" in capsys.readouterr().out
    _write(tree, "own.js", 'const draft = make("p");\n')
    page.write_text('<script src="own.js" defer></script>\n', encoding="utf-8")
    assert gate.main([], tree) == 1
    assert "own.html and PAGE_SCRIPTS" in capsys.readouterr().out


def test_shared_code_cannot_call_a_pharmacy_global_even_when_declared(tmp_path, capsys):
    _tree(tmp_path, {"pharmacy_parts.js": KIT, "view.js": VIEW})
    assert gate.main(["--write"], tmp_path) == 1
    assert "view.js: use module hooks for pharmacy_parts.js: make" in capsys.readouterr().out


def test_module_boundaries_use_declared_static_owners_not_filename_prefixes(tmp_path, capsys):
    root = _tree(tmp_path / "owned", {"nursing_notes.js": KIT, "view.js": VIEW},
                 owners={"nursing_notes.js": "nursing"})
    assert gate.main(["--write"], root) == 1
    assert "view.js: use module hooks for nursing_notes.js: make" in capsys.readouterr().out

    root = _tree(tmp_path / "core-named", {"pharmacy_parts.js": KIT, "view.js": VIEW},
                 owners={"pharmacy_parts.js": "core"})
    assert gate.main(["--write"], root) == 0
    assert "use module hooks" not in capsys.readouterr().out


def test_sync_derives_tags_from_server_and_checks_before_writing(tree, capsys):
    assets = tree / gate.ASSETS
    page = tree / gate.VIEWS / "index.html"
    before = page.read_text(encoding="utf-8")
    assets.write_text(assets.read_text(encoding="utf-8").replace("'view.js'", "'screen.js'"), encoding="utf-8")
    (tree / gate.VIEWS / "view.js").rename(tree / gate.VIEWS / "screen.js")
    _write(tree, "screen.js", VIEW + "missing();")
    assert gate.main(["--write", "--sync-page"], tree) == 1
    assert "missing" in capsys.readouterr().out
    assert page.read_text(encoding="utf-8") == before
    _write(tree, "screen.js", VIEW)
    assert gate.main(["--write", "--sync-page"], tree) == 0
    assert page.read_text(encoding="utf-8") == before.replace("view.js", "screen.js")
    assert gate.main([], tree) == 0


def test_sync_does_not_overwrite_hand_edits(tree, capsys):
    page = tree / gate.VIEWS / "index.html"
    edited = page.read_text(encoding="utf-8").replace("view.js", "extra.js")
    page.write_text(edited, encoding="utf-8")
    assert gate.main(["--write", "--sync-page"], tree) == 1
    assert "modified script block" in capsys.readouterr().out
    assert page.read_text(encoding="utf-8") == edited
