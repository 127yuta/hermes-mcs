"""Publication uses measured identities, with synthetic reports only."""
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import Mock, patch

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/evaluation/compare_local_backends.py"
spec = importlib.util.spec_from_file_location("compare_identity", SCRIPT)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def report(model):
    return dict(dict.fromkeys(bench.MATCH, 1), actual_model=model, preset="a", errors=[],
                e2e_success_rate=1, elapsed_s=1, performance={}, false_assertion={"total": 0},
                fields={}, cases=[{"id": "synthetic"}])


def results():
    return {name: bench.compare(report("Q"), report("A")) for name in bench.CORPORA}


def test_reselected_or_reregistered_target_preserves_previous_summary(tmp_path):
    pairs = results()
    summary = bench.publish_summary(pairs, tmp_path, dict(qwen="Q", inkling="A", preset="a"))
    assert summary["preset"] == "a"
    for preset, model in (("b", "B"), ("b", "A"), ("a", "B")):
        with pytest.raises(ValueError):
            bench.publish_summary(pairs, tmp_path, dict(qwen="Q", inkling=model, preset=preset))
    assert json.loads((tmp_path / "comparison.json").read_text()) == summary


@pytest.mark.parametrize("name", bench.CORPORA)
@pytest.mark.parametrize("backend", ["qwen", "inkling"])
@pytest.mark.parametrize("field", ["model", "preset"])
def test_each_measurement_must_match(tmp_path, name, backend, field):
    pairs = results()
    pairs[name][backend][field] = "other"
    with pytest.raises(ValueError):
        bench.publish_summary(pairs, tmp_path, dict(qwen="Q", inkling="A", preset="a"))
    assert not (tmp_path / "comparison.json").exists()


def test_legacy_reports_can_only_be_compared(tmp_path):
    left, right = report("Q"), report("A")
    del left["preset"], right["preset"]
    pairs = {name: bench.compare(left, right) for name in bench.CORPORA}
    with pytest.raises(ValueError):
        bench.publish_summary(pairs, tmp_path, dict(qwen="Q", inkling="A"))


def test_history_failure_is_separate(capsys):
    monitor = Mock()
    monitor.quality.side_effect = OSError("private")
    with patch.dict(sys.modules, llm_monitor=monitor):
        bench.record_quality({}, {})
    warning = capsys.readouterr().err
    assert "品質履歴" in warning and "private" not in warning
