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


def test_check_cycles_fails_on_any_top_level_cycle(tmp_path, capsys):
    argv = ["--root", str(tmp_path)]
    package = _write(tmp_path, {"core/alpha.py": "import beta\n", "core/beta.py": "def late():\n    import alpha\n"})
    assert graph.main([*argv, "--check-cycles"]) == 0  # a deferred import closes no start-up cycle
    capsys.readouterr()
    (package / "core/beta.py").write_text("import alpha\n")
    assert graph.main([*argv, "--check-cycles"]) == 1
    checked = capsys.readouterr()
    assert checked.err == "top-level import cycle: alpha, beta\n"
    assert graph.main(argv) == 0
    assert capsys.readouterr().out == checked.out
    assert json.loads(checked.out)["top_level_cycles"] == [{"size": 2, "members": ["alpha", "beta"]}]


def test_check_cycles_limits_runtime_component_size_but_not_typing_imports(tmp_path, capsys, monkeypatch):
    package = _write(tmp_path, {
        "core/alpha.py": "import beta\n",
        "core/beta.py": "def load():\n    import alpha, gamma\n",
        "core/gamma.py": "if TYPE_CHECKING:\n    import alpha\n",
    })
    argv = ["--root", str(tmp_path), "--check-cycles"]
    monkeypatch.setattr(graph, "MAX_RUNTIME_COMPONENT", 2)
    assert graph.main(argv) == 0
    assert not capsys.readouterr().err
    (package / "core/gamma.py").write_text("def load():\n    import alpha\n")
    assert graph.main(argv) == 1
    checked = capsys.readouterr()
    assert json.loads(checked.out)["top_level_cycles"] == []
    assert checked.err == "largest import component including deferred imports: 3 exceeds 2\n"
