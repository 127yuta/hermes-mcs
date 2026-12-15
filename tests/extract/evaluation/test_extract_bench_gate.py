"""extract_bench report --thresholds: regression gate on synthetic reports, no LLM."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import extract_bench
import extract_bench_gate as gate
import extract_llm

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "evaluation" / "extract_cases_safety_history.json"
BASELINE = ROOT / "evaluation" / "extract_baseline_gen11_safety_history.json"
THRESHOLDS = ROOT / "evaluation" / "extract_thresholds_gen11_safety_history.json"
SHA = "a" * 64


def _report(tmp_path, tag, counts, sha=SHA):
    """A synthetic report carrying only what `report` reads."""
    path = tmp_path / f"{tag}.json"
    path.write_text(json.dumps({
        "tag": tag, "corpus_sha256": sha, "errors": [],
        "fields": extract_bench._aggregate([{"fields": counts}])}))
    return str(path)


def _thresholds(tmp_path, **body):
    path = tmp_path / "thresholds.json"
    path.write_text(json.dumps({"version": 1, "corpus_sha256": SHA, **body}))
    return str(path)


def _gate(files, thresholds):
    return extract_bench.cmd_report(SimpleNamespace(files=files, thresholds=thresholds))


GOOD = {"meds": {"tp": 9, "fp": 1, "fn": 1}, "symptoms": {"tp": 4, "fp": 0, "fn": 0}}
WORSE = {"meds": {"tp": 6, "fp": 4, "fn": 4}, "symptoms": {"tp": 4, "fp": 0, "fn": 0}}


def test_checked_in_thresholds_gate_the_recorded_baseline(tmp_path, monkeypatch, capsys):
    # The CI part: the stored gen-11 outputs are scored offline and gated by the
    # checked-in thresholds file, so a scorer change that lowers them fails here.
    monkeypatch.setattr(extract_llm, "llm_extract",
                        lambda *args, **kwargs: pytest.fail("score must not call a model"))
    thresholds = gate.load(str(THRESHOLDS))
    assert thresholds["corpus"] == CORPUS.name
    report = tmp_path / "baseline.json"
    assert extract_bench.cmd_score(SimpleNamespace(
        cases=str(CORPUS), outputs=str(BASELINE), tag="gen11-rule", out=str(report))) == 0
    capsys.readouterr()
    assert _gate([str(report)], str(THRESHOLDS)) == 0
    assert "閾値を満たした" in capsys.readouterr().out
    # every floor names a field the baseline actually measures
    fields = json.loads(report.read_text())["fields"]
    assert set(thresholds["minimums"]) - {gate.OVERALL} <= set(fields)


def test_a_floor_missed_lists_each_metric_and_exits_nonzero(tmp_path, capsys):
    files = [_report(tmp_path, "before", GOOD), _report(tmp_path, "after", WORSE)]
    floors = _thresholds(tmp_path, minimums={
        "overall": {"precision": 0.9}, "meds": {"precision": 0.8, "recall": 0.8},
        "symptoms": {"recall": 1.0}})
    assert _gate(files, floors) == 1
    out = capsys.readouterr().out
    assert "3 件が閾値を下回った" in out
    assert "meds precision: 0.600 < 下限 0.800" in out
    assert "meds recall: 0.600 < 下限 0.800" in out
    assert "overall precision: 0.714 < 下限 0.900" in out
    assert "symptoms" not in out.split("閾値を下回った")[1]
    # the floors apply to the last report only: the baseline alone passes
    assert _gate(files[:1], floors) == 0


def test_without_thresholds_report_output_and_exit_are_unchanged(tmp_path, capsys):
    files = [_report(tmp_path, "before", GOOD), _report(tmp_path, "after", WORSE)]
    assert extract_bench.cmd_report(SimpleNamespace(files=files)) == 0
    plain = capsys.readouterr().out
    assert _gate(files, None) == 0
    assert capsys.readouterr().out == plain
    assert "gate" not in plain


def test_allowed_drop_compares_the_last_report_with_the_first(tmp_path, capsys):
    files = [_report(tmp_path, "before", GOOD), _report(tmp_path, "after", WORSE)]
    assert _gate(files, _thresholds(tmp_path, max_drop={"recall": 0.5})) == 0
    capsys.readouterr()
    assert _gate(files, _thresholds(tmp_path, max_drop={"recall": 0.2})) == 1
    out = capsys.readouterr().out
    assert "meds recall: 0.900 -> 0.600（低下 0.300 > 許容 0.200）" in out
    assert "overall recall" in out and "symptoms" not in out.split("閾値を下回った")[1]
    # a drop needs a baseline: one report is refused, not passed
    assert _gate(files[:1], _thresholds(tmp_path, max_drop={"recall": 0.2})) == 2


def test_an_unmeasured_metric_fails_instead_of_passing(tmp_path, capsys):
    empty = {"meds": {"tp": 0, "fp": 0, "fn": 3}}
    files = [_report(tmp_path, "before", GOOD), _report(tmp_path, "after", empty)]
    floors = _thresholds(tmp_path, minimums={"meds": {"precision": 0.1}, "labs": {"recall": 0.1}},
                         max_drop={"precision": 0.5})
    assert _gate(files, floors) == 1
    out = capsys.readouterr().out
    assert "meds precision: 未測定（下限 0.100）" in out
    assert "labs recall: 未測定（下限 0.100）" in out
    assert "symptoms precision: 未測定（基準 1.000）" in out


def test_false_assertions_are_capped_and_an_uncounted_report_fails(tmp_path, capsys):
    path = Path(_report(tmp_path, "after", GOOD))
    report = json.loads(path.read_text())
    report["false_assertion"] = {"total": 2, "by_field": {"meds": 2}, "by_detail": {}}
    path.write_text(json.dumps(report))
    capped = _thresholds(tmp_path, maximums={"false_assertion": 1})
    assert _gate([str(path)], capped) == 1
    assert "false_assertion: 2 > 上限 1" in capsys.readouterr().out
    report["false_assertion"]["total"] = 1
    path.write_text(json.dumps(report))
    assert _gate([str(path)], capped) == 0
    # an older report did not count them: "not counted" is not zero
    report.pop("false_assertion")
    path.write_text(json.dumps(report))
    capsys.readouterr()
    assert _gate([str(path)], capped) == 1
    assert "false_assertion: 未集計（上限 1）" in capsys.readouterr().out


def test_an_empty_thresholds_path_is_refused_not_ungated(tmp_path):
    files = [_report(tmp_path, "before", GOOD)]
    assert _gate(files, "") == 2


def test_overall_counts_item_fields_once():
    fields = {"meds": {"tp": 2, "fp": 1, "fn": 0}, "med_dose": {"tp": 0, "fp": 0, "fn": 5},
              "patient_context": {"tp": 3, "fp": 0, "fn": 1},
              "patient_context.allergies": {"tp": 3, "fp": 0, "fn": 1}}
    assert gate.overall(fields) == {"tp": 5, "fp": 1, "fn": 1}


@pytest.mark.parametrize("body", [
    {"minimums": {"meds": {"recall": 1.5}}},
    {"minimums": {"meds": {"recall": True}}},
    {"minimums": {"meds": {"f1": 0.5}}},
    {"minimums": {"meds": {}}},
    {"minimums": {}},
    {"max_drop": {"recall": -0.1}},
    {"minimums": {"meds": {"recall": 0.5}}, "maximum": {}},
    {"maximums": {"false_assertion": -1}},
    {"maximums": {"false_assertion": 0.5}},
    {"maximums": {"errors": 0}},
])
def test_a_malformed_thresholds_file_is_refused(tmp_path, body, capsys):
    files = [_report(tmp_path, "before", GOOD)]
    assert _gate(files, _thresholds(tmp_path, **body)) == 2
    assert capsys.readouterr().err.strip().startswith("thresholds_")


def test_thresholds_bind_to_the_corpus_they_were_set_for(tmp_path, capsys):
    files = [_report(tmp_path, "before", GOOD, sha="b" * 64)]
    assert _gate(files, _thresholds(tmp_path, minimums={"meds": {"recall": 0.1}})) == 2
    assert "thresholds_corpus_mismatch" in capsys.readouterr().err
    bad_sha = tmp_path / "bad.json"
    bad_sha.write_text(json.dumps({"version": 1, "corpus_sha256": "short",
                                   "minimums": {"meds": {"recall": 0.1}}}))
    assert _gate(files, str(bad_sha)) == 2
    assert _gate(files, str(tmp_path / "missing.json")) == 2


def test_the_gate_imports_no_model_or_connection_code():
    import ast
    tree = ast.parse(Path(gate.__file__).read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names} | {node.module for node in ast.walk(tree)
                                            if isinstance(node, ast.ImportFrom)}
    assert imported <= {"__future__", "json", "math", "re", "pathlib"}
