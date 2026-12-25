"""Synthetic checks for the version-maintenance baseline reporter."""
import importlib.util
import io
import json
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "development" / "maintenance_baseline.py"
_spec = importlib.util.spec_from_file_location("maintenance_baseline", _PATH)
baseline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(baseline)

TESTS = '''
import pytest

def test_one():
    pass

class TestBox:
    def test_two(self):
        pass

    def helper(self):
        pass

@pytest.mark.skipif(True, reason="synthetic")
def test_three():
    pass

@pytest.mark.xfail(strict=True, reason="synthetic")
def test_four():
    pytest.xfail("synthetic")

@pytest.mark.skip(reason="synthetic")
def test_skipped_whole():
    pass

def test_five():
    pytest.skip("synthetic guard")

def not_a_test():
    pass
'''

TESTS_MODULE_SKIPS = '''
import pytest

pytestmark = pytest.mark.skip(reason="synthetic module skip")

pytest.importorskip("no_such_module_synthetic")

def test_one():
    pass
'''


def test_inventory_counts_items_marks_and_runtime_guards(tmp_path):
    target = tmp_path / "test_synthetic.py"
    target.write_text(TESTS, encoding="utf-8")
    found = baseline.test_inventory([target])
    assert found["files"] == 1
    assert found["items"] == 6
    assert found["skip_marks"] == 1
    assert found["skipif_marks"] == 1
    assert found["xfail_marks"] == 1
    assert found["module_marked_files"] == 0
    assert found["importorskip_calls"] == 0
    # decorators with arguments are ast.Call nodes too — they must not leak
    # into the runtime-guard tally (only the in-body guards count)
    assert found["runtime_skip_calls"] == 1
    assert found["runtime_xfail_calls"] == 1


def test_inventory_counts_module_level_skips(tmp_path):
    target = tmp_path / "test_modskip.py"
    target.write_text(TESTS_MODULE_SKIPS, encoding="utf-8")
    found = baseline.test_inventory([target])
    assert found["items"] == 1
    assert found["module_marked_files"] == 1
    assert found["importorskip_calls"] == 1
    # the pytestmark call is a marker declaration, not a runtime guard
    assert found["runtime_skip_calls"] == 0


def test_inventory_counts_only_test_prefixed_files(tmp_path):
    target = tmp_path / "helper.py"
    target.write_text(TESTS, encoding="utf-8")
    found = baseline.test_inventory([target])
    assert found["files"] == 0
    assert found["items"] == 6


def test_durations_reads_the_recorded_artifact(monkeypatch, tmp_path):
    (tmp_path / "ci").mkdir()
    (tmp_path / "ci" / "pytest_durations.linux.json").write_text(
        json.dumps({"files": {"tests/a/test_a.py": 3.5, "tests/b/test_b.py": 10.0}, "split": []}),
        encoding="utf-8")
    monkeypatch.setattr(baseline, "ROOT", tmp_path)
    found = baseline.durations(20)
    assert found["recorded"] and found["files"] == 2
    assert found["total_seconds"] == 13.5
    assert found["top"][0] == {"file": "tests/b/test_b.py", "seconds": 10.0}


def test_durations_reports_a_missing_artifact(monkeypatch, tmp_path):
    monkeypatch.setattr(baseline, "ROOT", tmp_path)
    assert baseline.durations(20) == {"recorded": False}


def test_largest_files_orders_by_lines_and_skips_non_python(monkeypatch, tmp_path):
    (tmp_path / "mcs").mkdir()
    (tmp_path / "mcs" / "big.py").write_text("\n".join(["x"] * 30) + "\n", encoding="utf-8")
    (tmp_path / "mcs" / "small.py").write_text("x\n", encoding="utf-8")
    (tmp_path / "mcs" / "not_python.txt").write_text("x\n" * 100, encoding="utf-8")
    monkeypatch.setattr(baseline, "ROOT", tmp_path)
    found = baseline.largest_files(20, ["mcs/big.py", "mcs/small.py", "mcs/not_python.txt", "mcs/missing.py"])
    assert [entry["file"] for entry in found] == ["mcs/big.py", "mcs/small.py"]
    assert found[0]["lines"] > found[1]["lines"]


def test_durations_counts_test_files_missing_from_the_record(monkeypatch, tmp_path):
    (tmp_path / "ci").mkdir()
    (tmp_path / "ci" / "pytest_durations.linux.json").write_text(
        json.dumps({"files": {"tests/test_a.py": 3.5}}), encoding="utf-8")
    monkeypatch.setattr(baseline, "ROOT", tmp_path)
    files = [tmp_path / "tests" / "test_a.py", tmp_path / "tests" / "test_new.py",
             tmp_path / "tests" / "helper.py"]
    found = baseline.durations(20, files)
    assert found["unrecorded_files"] == 1


def test_collect_shape_flows_through_text_and_json(monkeypatch):
    """The assembled collect() report must survive both renderers."""
    import contextlib
    monkeypatch.setattr(baseline, "_test_files", lambda: [])
    monkeypatch.setattr(baseline, "unused_candidates", lambda observe=None: {
        "total": 3, "unreferenced": 1, "test_only": 2})
    monkeypatch.setattr(baseline, "test_inventory", lambda files=None, inventory=None: {
        "files": 2, "items": 9, "unreadable": 0, "skip_marks": 0, "skipif_marks": 1, "xfail_marks": 0,
        "module_marked_files": 1, "importorskip_calls": 2, "runtime_skip_calls": 2, "runtime_xfail_calls": 0})
    monkeypatch.setattr(baseline, "durations", lambda top, test_files=None: {
        "recorded": True, "source": "ci/pytest_durations.linux.json", "files": 2, "total_seconds": 5.0,
        "unrecorded_files": 1, "top": [{"file": "tests/a/test_a.py", "seconds": 5.0}]})
    monkeypatch.setattr(baseline, "largest_files", lambda top, rel_paths=None: [{"file": "mcs/big.py", "lines": 100}])
    monkeypatch.setattr(baseline, "test_hotspots", lambda top, files=None: {
        "recorded": True, "days": 30, "min_lines": 1000, "large_files": 1,
        "top": [{"file": "tests/a/test_hot.py", "lines": 1200, "authors": 3, "commits": 4, "score": 14400}]})
    monkeypatch.setattr(baseline, "checks", lambda: {"ruff": {"result": "pass", "detail": "", "version": "ruff 0.17.6 (uv offline)"}})
    report = baseline.collect(20, True)
    assert report["tests"]["module_marked_files"] == 1
    assert report["durations"]["unrecorded_files"] == 1
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        baseline.print_text(report)
    text = out.getvalue()
    assert "total 3" in text and "items 9" in text and "mcs/big.py" in text
    assert "pytestmark files 1" in text and "unrecorded test files 1" in text
    assert "14400  1200 x 3 x 4  tests/a/test_hot.py" in text
    assert "ruff: pass [ruff 0.17.6 (uv offline)]" in text
    json.dumps(report)  # the same shape must stay JSON-serialisable for --json


def test_hotspots_rank_large_test_files_by_lines_authors_and_commits(monkeypatch, tmp_path):
    monkeypatch.setattr(baseline, "ROOT", tmp_path)
    files = []
    for name, lines in (("test_quiet.py", 3000), ("test_busy.py", 1000), ("test_small.py", 999),
                        ("synthetic_generator.py", 5000)):
        path = tmp_path / "tests" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("x\n" * lines, encoding="utf-8")
        files.append(path)
    log = ("\0one\n\ntests/test_busy.py\ntests/test_small.py\n"
           "\0two\n\ntests/test_busy.py\ntests/test_gone.py\n\0one\n\ntests/test_quiet.py\n")
    found = baseline.test_hotspots(20, files, log)
    assert found["large_files"] == 2
    assert [(row["file"], row["score"]) for row in found["top"]] == [
        ("tests/test_busy.py", 1000 * 2 * 2), ("tests/test_quiet.py", 3000)]
    assert baseline.test_hotspots(1, files, log)["top"] == found["top"][:1]
    # a tree without history still lists its large files
    assert [row["score"] for row in baseline.test_hotspots(20, files, "")["top"]] == [0, 0]


def test_lint_config_is_parsed_from_the_makefile():
    # The Makefile is the single source: if its format drifts the parse raises
    # loudly, which is what keeps the baseline aligned with `make lint`.
    paths = baseline.lint_paths()
    assert paths and all(paths), "every lane is a non-empty path"
    assert "mcs/" in paths and "tests/" in paths and "conftest.py" in paths
    import re
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", baseline.pinned_ruff())
