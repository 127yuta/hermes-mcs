"""extract_bench report --thresholds: regression gate on synthetic reports, no LLM."""
import ast
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import extract_bench
import extract_bench_gate as gate

ROOT = Path(__file__).resolve().parents[3]
SHA = "a" * 64
GOOD = {"meds": {"tp": 9, "fp": 1, "fn": 1}, "symptoms": {"tp": 4, "fp": 0, "fn": 0}}
WORSE = {"meds": {"tp": 6, "fp": 4, "fn": 4}, "symptoms": {"tp": 4, "fp": 0, "fn": 0}}


def _report(tmp_path, tag, counts, sha=SHA, **extra):
    """A synthetic report carrying only what `report` reads."""
    path = tmp_path / f"{tag}.json"
    path.write_text(json.dumps({
        "tag": tag, "corpus_sha256": sha, "errors": [],
        "fields": extract_bench._aggregate([{"fields": counts}]), **extra}))
    return str(path)


def _thresholds(tmp_path, **body):
    path = tmp_path / "thresholds.json"
    path.write_text(json.dumps({"version": 1, "corpus_sha256": SHA, "scored_fields": None,
                                **body}))
    return str(path)


def _gate(files, thresholds):
    return extract_bench.cmd_report(SimpleNamespace(files=files, thresholds=thresholds))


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


def test_min_support_lists_small_drop_checks_instead_of_judging_them(tmp_path, capsys):
    files = [_report(tmp_path, "before", GOOD), _report(tmp_path, "after", WORSE)]
    # meds recall has 10 in its baseline denominator, overall 14: both left out at 15
    assert _gate(files, _thresholds(tmp_path, max_drop={"recall": 0.2}, min_support=15)) == 0
    out = capsys.readouterr().out
    assert "判定対象外: meds recall: 分母 10 < min_support 15" in out
    assert "判定対象外: overall recall: 分母 14 < min_support 15" in out
    # a field named in minimums is judged whatever its support
    assert _gate(files, _thresholds(tmp_path, minimums={"meds": {"recall": 0.8}},
                                    max_drop={"recall": 0.2}, min_support=15)) == 1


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
    counted = {"total": 2, "by_field": {"meds": 2}, "by_detail": {}}
    capped = _thresholds(tmp_path, maximums={"false_assertion": 1})
    assert _gate([_report(tmp_path, "two", GOOD, false_assertion=counted)], capped) == 1
    assert "false_assertion: 2 > 上限 1" in capsys.readouterr().out
    counted["total"] = 1
    assert _gate([_report(tmp_path, "one", GOOD, false_assertion=counted)], capped) == 0
    capsys.readouterr()
    # an older report did not count them: "not counted" is not zero
    assert _gate([_report(tmp_path, "old", GOOD)], capped) == 1
    assert "false_assertion: 未集計（上限 1）" in capsys.readouterr().out


def test_reports_outside_the_thresholds_scope_are_refused(tmp_path, capsys):
    narrow = {"scored_fields": ["patient_context"]}
    run = _report(tmp_path, "run", GOOD)
    scored = _report(tmp_path, "scored", GOOD, **narrow)
    floors = {"minimums": {"meds": {"recall": 0.1}}}
    # a gate set for every field (run) refuses a score report limited to one
    assert _gate([scored], _thresholds(tmp_path, **floors)) == 2
    assert "thresholds_scope_mismatch" in capsys.readouterr().err
    # and a gate set for the limited scope refuses a run report or a mixed pair
    assert _gate([run], _thresholds(tmp_path, **floors, **narrow)) == 2
    assert _gate([run, scored], _thresholds(tmp_path, **floors, **narrow)) == 2
    assert _gate([scored, scored], _thresholds(tmp_path, **floors, **narrow)) == 0


def test_overall_counts_item_fields_once():
    fields = {"meds": {"tp": 2, "fp": 1, "fn": 0}, "med_dose": {"tp": 0, "fp": 0, "fn": 5},
              "patient_context": {"tp": 3, "fp": 0, "fn": 1},
              "patient_context.allergies": {"tp": 3, "fp": 0, "fn": 1},
              "allergies": {"tp": 1, "fp": 1, "fn": 1},
              "urgency": {"tp": 0, "fp": 1, "fn": 1}, "reply": {"tp": 0, "fp": 1, "fn": 1}}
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
    {"minimums": {"meds": {"recall": 0.5}}, "version": 2},
    {"minimums": {"meds": {"recall": 0.5}}, "scored_fields": []},
    {"minimums": {"meds": {"recall": 0.5}}, "scored_fields": ["patient_context.allergies"]},
    {"max_drop": {"recall": 0.1}, "min_support": 0},
    {"minimums": {"meds": {"recall": 0.5}}, "min_support": 3},
])
def test_a_malformed_thresholds_file_is_refused(tmp_path, body, capsys):
    files = [_report(tmp_path, "before", GOOD), _report(tmp_path, "after", GOOD)]
    assert _gate(files, _thresholds(tmp_path, **body)) == 2
    assert capsys.readouterr().err.strip().startswith("thresholds_")


def test_the_scope_key_is_required(tmp_path):
    path = tmp_path / "noscope.json"
    path.write_text(json.dumps({"version": 1, "corpus_sha256": SHA,
                                "minimums": {"meds": {"recall": 0.1}}}))
    assert _gate([_report(tmp_path, "before", GOOD)], str(path)) == 2


def test_thresholds_bind_to_the_corpus_they_were_set_for(tmp_path, capsys):
    files = [_report(tmp_path, "before", GOOD, sha="b" * 64)]
    assert _gate(files, _thresholds(tmp_path, minimums={"meds": {"recall": 0.1}})) == 2
    assert "thresholds_corpus_mismatch" in capsys.readouterr().err
    bad_sha = tmp_path / "bad.json"
    bad_sha.write_text(json.dumps({"version": 1, "corpus_sha256": "short", "scored_fields": None,
                                   "minimums": {"meds": {"recall": 0.1}}}))
    assert _gate(files, str(bad_sha)) == 2
    assert _gate(files, str(tmp_path / "missing.json")) == 2
    assert _gate(files, "") == 2


@pytest.mark.parametrize("mutate", [
    lambda r: r.pop("fields"),
    lambda r: r["fields"]["meds"].pop("tp"),
    lambda r: r["fields"]["meds"].update(fp="1"),
    lambda r: r["fields"].update(meds=[1, 0, 0]),
    lambda r: r.pop("tag"),
    lambda r: r.update(false_assertion={"total": "1"}),
    lambda r: r.update(false_assertion={"total": -1, "by_field": {}, "by_detail": {}}),
    lambda r: r.update(false_assertion=None),
])
def test_a_broken_report_exits_2_with_or_without_thresholds(tmp_path, mutate, capsys):
    path = Path(_report(tmp_path, "broken", GOOD))
    report = json.loads(path.read_text())
    mutate(report)
    path.write_text(json.dumps(report))
    floors = _thresholds(tmp_path, minimums={"meds": {"recall": 0.1}})
    for thresholds in (None, floors):
        assert _gate([str(path)], thresholds) == 2
        assert capsys.readouterr().err.strip() == "report_shape_invalid"


def test_an_unreadable_report_exits_2_without_echoing_it(tmp_path, capsys):
    broken = tmp_path / "broken.json"
    broken.write_text("{合成の壊れた報告")
    assert _gate([str(broken)], None) == 2
    assert capsys.readouterr().err.strip() == "report_unreadable"
    assert _gate([str(tmp_path / "missing.json")], None) == 2


def test_checked_in_thresholds_file_is_well_formed_for_its_corpus():
    # format only: the baseline's exact counts are pinned by test_safety_history_evaluation
    path = ROOT / "evaluation" / "extract_thresholds_gen11_safety_history.json"
    thresholds = gate.load(str(path))
    corpus = ROOT / "evaluation" / thresholds["corpus"]
    assert thresholds["corpus_sha256"] == hashlib.sha256(corpus.read_bytes()).hexdigest()
    baseline = json.loads((ROOT / "evaluation" / "extract_baseline_gen11_safety_history.json")
                          .read_text())
    assert thresholds["scored_fields"] == baseline["scored_fields"]


def test_the_gate_imports_no_model_or_connection_code():
    tree = ast.parse(Path(gate.__file__).read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names} | {node.module for node in ast.walk(tree)
                                            if isinstance(node, ast.ImportFrom)}
    assert imported <= {"__future__", "json", "math", "re", "pathlib"}
