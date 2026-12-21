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

@pytest.mark.xfail
def test_four():
    pytest.xfail("synthetic")

def test_five():
    pytest.skip("synthetic guard")

def not_a_test():
    pass
'''


def test_inventory_counts_items_marks_and_runtime_guards(tmp_path):
    target = tmp_path / "test_synthetic.py"
    target.write_text(TESTS, encoding="utf-8")
    found = baseline.test_inventory([target])
    assert found["files"] == 1
    assert found["items"] == 5
    assert found["skip_marks"] == 0
    assert found["skipif_marks"] == 1
    assert found["xfail_marks"] == 1
    assert found["runtime_skip_calls"] == 1
    assert found["runtime_xfail_calls"] == 1


def test_inventory_counts_only_test_prefixed_files(tmp_path):
    target = tmp_path / "helper.py"
    target.write_text(TESTS, encoding="utf-8")
    found = baseline.test_inventory([target])
    assert found["files"] == 0
    assert found["items"] == 5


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


def test_largest_files_orders_by_lines_and_skips_non_python(tmp_path):
    (tmp_path / "mcs").mkdir()
    (tmp_path / "mcs" / "big.py").write_text("\n".join(["x"] * 30) + "\n", encoding="utf-8")
    (tmp_path / "mcs" / "small.py").write_text("x\n", encoding="utf-8")
    (tmp_path / "mcs" / "not_python.txt").write_text("x\n" * 100, encoding="utf-8")
    monkeypatch_root = tmp_path
    import unittest.mock as mock
    with mock.patch.object(baseline, "ROOT", monkeypatch_root):
        found = baseline.largest_files(20, ["mcs/big.py", "mcs/small.py", "mcs/not_python.txt", "mcs/missing.py"])
    assert [entry["file"] for entry in found] == ["mcs/big.py", "mcs/small.py"]
    assert found[0]["lines"] > found[1]["lines"]


def test_text_and_json_output_stay_in_sync():
    report = {"unused_candidates": {"total": 3, "unreferenced": 1, "test_only": 2},
              "tests": {"files": 2, "items": 9, "unreadable": 0, "skip_marks": 0, "skipif_marks": 1,
                        "xfail_marks": 0, "runtime_skip_calls": 2, "runtime_xfail_calls": 0},
              "durations": {"recorded": True, "source": "ci/pytest_durations.linux.json", "files": 2,
                            "total_seconds": 5.0, "top": [{"file": "tests/a/test_a.py", "seconds": 5.0}]},
              "largest_files": [{"file": "mcs/big.py", "lines": 100}],
              "checks": {"ruff": {"result": "pass", "detail": ""}}}
    out = io.StringIO()
    import contextlib
    with contextlib.redirect_stdout(out):
        baseline.print_text(report)
    text = out.getvalue()
    assert "total 3" in text and "items 9" in text and "mcs/big.py" in text and "ruff: pass" in text
    json.dumps(report)  # the same shape must stay JSON-serialisable for --json
