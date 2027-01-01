"""The core/occupation boundary scan reads occupation names from the tree, so a renamed or
synthetic occupation is scanned exactly like a registered one (#1201)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ci.gates import _homecare_neutral_js_scan, _homecare_neutral_python_scan  # noqa: E402

MOCK = "zzmock"


def make_tree(tmp_path, *, core_literals=(), cross_import=False, core_imports_occupation=False):
    homecare = tmp_path / "homecare"
    core = homecare / "core"
    occ = homecare / MOCK
    other = homecare / "otherocc"
    for directory in (core, occ, other):
        directory.mkdir(parents=True)
    lines = ['"""core module."""']
    for literal in core_literals:
        lines.append(f"VALUE = {literal!r}")
    if core_imports_occupation:
        lines.append(f"import {MOCK}_thing")
    (core / "homecare_example.py").write_text("\n".join(lines) + "\n")
    occ_init = "import otherocc_thing\n" if cross_import else ""
    (occ / f"{MOCK}_thing.py").write_text(occ_init)
    (other / "otherocc_thing.py").write_text("")
    return homecare


def test_clean_synthetic_tree_passes(tmp_path):
    homecare = make_tree(tmp_path)
    assert _homecare_neutral_python_scan(homecare) == []


def test_occupation_literal_in_core_is_detected_under_any_name(tmp_path):
    homecare = make_tree(tmp_path, core_literals=(f"{MOCK}.patient_coverages", f"{MOCK}_table", MOCK))
    bad = _homecare_neutral_python_scan(homecare)
    assert len(bad) == 3
    assert all("references occupation literal" in error for error in bad)


def test_similar_words_are_not_literals(tmp_path):
    homecare = make_tree(tmp_path, core_literals=(f"{MOCK}craft", f"pre{MOCK}", f"{MOCK}lytic"))
    assert _homecare_neutral_python_scan(homecare) == []


def test_core_importing_an_occupation_module_is_detected(tmp_path):
    homecare = make_tree(tmp_path, core_imports_occupation=True)
    bad = _homecare_neutral_python_scan(homecare)
    assert any("imports occupation module" in error for error in bad)


def test_occupation_importing_another_occupation_is_detected(tmp_path):
    homecare = make_tree(tmp_path, cross_import=True)
    bad = _homecare_neutral_python_scan(homecare)
    assert any("imports occupation module" in error for error in bad)


def test_docstring_mentions_are_allowed(tmp_path):
    homecare = tmp_path / "homecare"
    core = homecare / "core"
    occ = homecare / MOCK
    core.mkdir(parents=True)
    occ.mkdir(parents=True)
    (occ / f"{MOCK}_thing.py").write_text("")
    (core / "homecare_example.py").write_text(
        f'"""This core module coordinates. The word {MOCK} in prose is fine."""\nVALUE = 1\n')
    assert _homecare_neutral_python_scan(homecare) == []


def test_common_js_referencing_an_occupation_is_detected(tmp_path):
    views = tmp_path / "local_chat"
    views.mkdir()
    (views / "common.js").write_text(
        f'const tone = "{MOCK}";\n// a comment mentioning {MOCK} is fine\n')
    (views / f"{MOCK}_panel.js").write_text(f'const own = "{MOCK}";\n')
    bad = _homecare_neutral_js_scan(views, {MOCK})
    assert len(bad) == 1
    assert bad[0].startswith("common.js:1")


def test_occupation_own_js_is_not_scanned_and_comments_are_stripped(tmp_path):
    views = tmp_path / "local_chat"
    views.mkdir()
    (views / f"{MOCK}.js").write_text(f'const own = "{MOCK}";\n')
    (views / "common.js").write_text(f"// {MOCK} is only mentioned in this comment\nconst x = 1;\n")
    assert _homecare_neutral_js_scan(views, {MOCK}) == []


def test_allowlisted_compat_entries_pass(tmp_path):
    views = tmp_path / "local_chat"
    views.mkdir()
    (views / "summary.js").write_text('const TONES = {pharmacy: "info"};\n')
    assert _homecare_neutral_js_scan(views, {"pharmacy"}) == []


def test_allowlist_does_not_cover_other_occupations_or_files(tmp_path):
    views = tmp_path / "local_chat"
    views.mkdir()
    (views / "summary.js").write_text('const TONES = {clinic: "info"};\n')
    (views / "other.js").write_text('const TONES = {pharmacy: "info"};\n')
    bad = _homecare_neutral_js_scan(views, {"pharmacy", "clinic"})
    assert len(bad) == 2


def test_the_real_tree_has_no_violations():
    root = Path(__file__).resolve().parents[2] / "mcs"
    homecare = root / "homecare"
    occupations = {entry.name for entry in homecare.iterdir()
                   if entry.is_dir() and entry.name not in {"core", "eval", "__pycache__"}}
    assert occupations, "the real tree is expected to ship at least one occupation"
    assert _homecare_neutral_python_scan(homecare) == []
    assert _homecare_neutral_js_scan(root / "views" / "local_chat", occupations) == []
