"""Import measurement over a synthetic mcs/ tree: kinds, resolution, cycles and the exit code."""
import importlib.util
import json
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "ci" / "import_graph.py"
_spec = importlib.util.spec_from_file_location("import_graph_under_test", _PATH)
graph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(graph)

TREE = {
    "_mcs_path.py": "",
    "core/base.py": "import os\nimport _mcs_path\n\ndef late():\n    import reader\n",
    "core/reader.py": (
        "from typing import TYPE_CHECKING\n"
        "try:\n    import base\nexcept ImportError:\n    base = None\n"
        "if TYPE_CHECKING:\n    import card\nelse:\n    import view\n"),
    "views/view.py": "class View:\n    import base\n",
    # adapters.views.card is another package's module, not views/card.py.
    "views/card.py": "import mcs.core.base\nfrom mcs.core import reader\nfrom adapters.views.card import x\n",
    "extract/v2/base.py": "import card\n",
}


def _write(root, files):
    for name, text in files.items():
        path = root / "mcs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root / "mcs"


def test_imports_are_split_by_when_they_run(tmp_path):
    package = _write(tmp_path, TREE)
    edges = graph.build_edges(package, graph.find_modules(package))
    assert edges == {
        "top_level": {("base", "_mcs_path"), ("reader", "base"), ("reader", "view"), ("view", "base"),
                      ("card", "base"), ("card", "reader")},
        "deferred": {("base", "reader")},
        "type_checking": {("reader", "card")},
    }


def test_report_separates_deferred_coupling_from_top_level_cycles(tmp_path):
    report = graph.measure(_write(tmp_path, TREE), top=1)
    assert report["module_count"] == 5
    assert report["edge_counts"] == {
        "top_level": 6, "deferred": 1, "type_checking": 1, "top_level_or_deferred": 7, "all": 8}
    assert report["top_level_cycles"] == []
    assert report["scc_sizes_with_deferred"] == [{"size": 3, "count": 1}, {"size": 1, "count": 2}]
    assert report["mutual_imports"] == [
        {"modules": ["base", "reader"], "forward": ["deferred"], "backward": ["top_level"]}]
    assert report["core_outbound_edges"] == [
        {"from": "reader", "to": "view", "region": "views", "kinds": ["top_level"]}]
    assert report["fan_in"] == [{"module": "base", "count": 3}]
    assert report["fan_out"] == [{"module": "base", "count": 2}]
    assert report["region_edges"] == [
        {"from": "core", "to": "(root)", "top_level": 1, "deferred": 0, "type_checking": 0},
        {"from": "core", "to": "views", "top_level": 1, "deferred": 0, "type_checking": 1},
        {"from": "views", "to": "core", "top_level": 3, "deferred": 0, "type_checking": 0}]


def test_a_dotted_from_import_names_the_package_member_not_a_same_named_module(tmp_path):
    # extract.py the flat module shares its name with the extract/ package directory:
    # "from mcs.extract import attachment_ocr" depends on attachment_ocr, not on extract.
    package = _write(tmp_path, {
        "rules/extract.py": "",
        "extract/attachment_ocr.py": "",
        "core/user.py": "from mcs.extract import attachment_ocr\n",
    })
    edges = graph.build_edges(package, graph.find_modules(package))
    assert ("user", "attachment_ocr") in edges["top_level"]
    assert ("user", "extract") not in edges["top_level"]


def test_cycles_are_separate_components_largest_first():
    edges = {("a", "b"), ("b", "a"), ("b", "c"), ("c", "d"), ("d", "e"), ("e", "c"), ("e", "f")}
    assert graph.find_cycles(edges) == [["c", "d", "e"], ["a", "b"]]


def test_duplicate_module_names_are_an_error(tmp_path):
    with pytest.raises(ValueError, match="duplicate module name base"):
        graph.find_modules(_write(tmp_path, {"core/base.py": "", "views/base.py": ""}))


@pytest.mark.parametrize("cycle,code", [
    (("alpha", "beta"), 1),
    (("cloud_policy", "cloud_profile_contract"), 0),
    (("homecare_absences", "homecare_visits"), 0),            # a known cycle that shrank
    (("cloud_policy", "cloud_profile_contract", "beta"), 1),  # a known cycle that grew
])
def test_check_cycles_fails_only_outside_the_known_cycles(tmp_path, capsys, cycle, code):
    _write(tmp_path, {f"core/{name}.py": f"import {target}\n"
                      for name, target in zip(cycle, cycle[1:] + cycle[:1])})
    argv = ["--root", str(tmp_path)]
    assert graph.main([*argv, "--check-cycles"]) == code
    checked = capsys.readouterr()
    assert ("unexpected top-level import cycle" in checked.err) == bool(code)
    assert graph.main(argv) == 0
    assert capsys.readouterr().out == checked.out
    assert json.loads(checked.out)["top_level_cycles"] == [{"size": len(cycle), "members": sorted(cycle)}]
