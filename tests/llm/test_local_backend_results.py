"""What a comparison concludes: same conditions, then quality, then the time on the same input (#1328)."""
from dataclasses import replace
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

import extract_bench
import llm_monitor
import llm_runs
import llm_switch as sw
import llm_transition as moves
import local_results_testkit as kit
import local_run_testkit as runs
from fake_launchd import FakeMac, Killed
from local_results_testkit import Model, at, conclude, results

SPEC = importlib.util.spec_from_file_location(
    "compare_publish", Path(__file__).resolve().parents[2] / "scripts/evaluation/compare_local_backends.py")
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)
DAMAGED = ["record_invalid"]
BOTH = runs.small_suite()       # a short and a long case; the engine below replaces the loader


def decision(report, task="extraction"):
    row = report["decisions"][task]
    return row["decision"], row["reason"], row["positions"]


def reasons(report, position=1, task="extraction"):
    row = report["models"][position]["tasks"][task]
    return row["state"], row["reasons"]


# ---- the order of the decision ----

@pytest.mark.parametrize("seconds, expected", [
    ([10, 9.0], ("recommend", "faster_with_quality", [1])),
    ([10, 9.5], ("equal", "within_margin", [1])),           # exactly the margin
    ([10, 10.5], ("equal", "within_margin", [1])),
    ([10, 10.6], ("keep", "current_fastest", [])),
    ([10, 5, 5], ("recommend", "faster_with_quality", [1, 2])),
    ([10, 6, 5], ("recommend", "faster_with_quality", [2])),
    ([10, 20, 9], ("recommend", "faster_with_quality", [2])),
])
def test_eligible_models_are_ranked_by_the_time_for_the_same_input(seconds, expected):
    report = conclude(*(Model(letter, value) for letter, value in zip("abc", seconds, strict=False)))
    assert decision(report) == expected
    ranking = report["decisions"]["extraction"]["ranking"]
    assert [row["seconds"] for row in ranking] == pytest.approx(sorted(60 * value for value in seconds))
    assert report["decisions"]["extraction"]["attempts"] == 60


def test_the_difference_is_the_candidate_minus_the_current_model():
    def slower(case, repetition, record):
        record["measure"]["seconds"]["total"] = 12.0

    report = conclude(Model("a", change=at("lm-dose", kit.undecided)), Model("b"), Model("c", 8.0))
    assert decision(report) == ("review", "baseline_review_pending", [])
    assert all(model["tasks"]["extraction"]["difference"] is None for model in report["models"])
    report = conclude(Model("a"), Model("b", change=slower), Model("c", 8.0, change=at("lm-dose", kit.undecided)))
    before, after = (report["models"][index]["tasks"]["extraction"]["difference"] for index in (1, 2))
    assert before == {"attempts": 60, "seconds": pytest.approx(120), "ratio": pytest.approx(.2), "worse": 0, "better": 0}
    assert (after["seconds"], after["worse"]) == (pytest.approx(-120), 1)


def test_one_critical_mistake_removes_the_fastest_model_from_every_task():
    report = conclude(Model("a"), Model("b", 1.0, change=at("lm-dose", kit.critical, 3)), Model("c", 9.0))
    for task in ("extraction", "summary", "structured_output"):
        assert decision(report, task) == ("recommend", "faster_with_quality", [2])
    # This suite has no request examples, but the same critical error still disqualifies the model.
    assert decision(report, "tasks_deadlines") == ("none", "no_eligible_model", [])
    for task in kit.absolute.TASKS:
        assert reasons(report, 1, task) == ("ineligible", ["critical_mistake"])
    assert report["models"][1]["critical"] >= 1


def test_an_open_review_is_not_a_pass():
    fast = Model("b", 1.0, change=at("lm-dose", kit.undecided))
    report = conclude(Model("a"), fast)
    assert decision(report) == ("review", "candidate_review_pending", [])
    assert reasons(report) == ("review", ["review_pending"])
    assert decision(report, "summary") == ("recommend", "faster_with_quality", [1])     # the other task is settled
    report = conclude(Model("a"), fast, Model("c", 9.0))
    assert decision(report) == ("recommend", "faster_with_quality", [2])
    assert report["decisions"]["extraction"]["pending"] == [1]


def test_a_rate_below_the_criterion_is_not_ranked():
    def extra_key(case, _repetition, record):
        if case in ("lm-dose", "lm-route"):
            call = record["attempt"]["calls"][0]
            call["text"] = json.dumps(dict(json.loads(call["text"]), other=1), ensure_ascii=False)
    report = conclude(Model("a"), Model("b", 1.0, change=extra_key))
    assert reasons(report, 1, "structured_output") == ("ineligible", ["below_threshold"])
    assert decision(report, "structured_output") == ("none", "no_eligible_candidate", [])
    assert decision(report) == ("recommend", "faster_with_quality", [1])
    assert report["models"][1]["json"] == {"calls": 75, "conforming": 69, "rate": 69 / 75}


@pytest.mark.parametrize("status", ["failed", "completed"])
def test_conforming_answers_without_a_final_result_cannot_win_on_format(status):
    missing = at("lm-dose", lambda record: record["attempt"].update(status=status, output=None))
    report = conclude(Model("a"), Model("b", 1.0, change=missing))
    assert report["models"][1]["json"] == {"calls": 75, "conforming": 75, "rate": 1}
    assert reasons(report, 1, "structured_output") == ("ineligible", ["incomplete"])
    assert decision(report, "structured_output") == ("none", "no_eligible_candidate", [])


def test_a_current_model_that_fails_gives_no_difference():
    bad = at("lm-dose", kit.critical)
    report = conclude(Model("a", change=bad), Model("b", 1.0))
    assert decision(report) == ("review", "baseline_not_eligible", [])
    assert report["models"][1]["tasks"]["extraction"]["difference"] is None
    assert report["decisions"]["extraction"]["ranking"] == []
    report = conclude(Model("a", change=bad), Model("b", 1.0, change=bad))
    assert decision(report) == ("none", "no_eligible_model", [])


@pytest.mark.parametrize("status, reason", [
    ("failed", "declaration_unmet"), ("stopped", "not_measured"), ("not_started", "not_measured")])
def test_a_model_that_was_not_measured_to_the_end_is_not_ranked(status, reason):
    report = conclude(Model("a"), Model("b", 1.0, status=status))
    assert reasons(report) == ("ineligible", [reason])
    assert decision(report) == ("none", "no_eligible_candidate", [])


def test_an_unknown_verdict_counts_as_open(monkeypatch):
    summarize = kit.absolute.summarize

    def newer(suite, rows):
        report = summarize(suite, rows)
        report["tasks"]["extraction"]["verdict"] = "later_word"
        return report
    monkeypatch.setattr(kit.absolute, "summarize", newer)
    assert reasons(conclude(Model("a"), Model("b"))) == ("review", ["review_pending"])


# ---- the same conditions ----

@pytest.mark.parametrize("name", [*results.CONTROLS, "cache", "input_cut"])
@pytest.mark.parametrize("lacking", [False, True])
def test_another_or_an_unknown_condition_is_not_ranked(name, lacking):
    value = {"missing": "not_reported"} if lacking else True if name == "input_cut" else "other"

    def edit(record):
        if name == "cache":
            record["measure"]["cache"]["condition"] = value
        elif name == "input_cut":
            record["measure"]["truncated"]["input"] = value
        else:
            record["measure"][name] = value
    report = conclude(Model("a"), Model("b", 1.0, change=at("lm-dose", edit)))
    assert reasons(report) == ("unranked", ["condition_missing" if lacking else "condition_differs"])
    assert report["models"][1]["controls"] == [name]
    assert decision(report) == ("review", "candidate_unranked", [])
    assert report["models"][1]["tasks"]["extraction"]["difference"] is None


def test_what_the_comparison_is_about_may_differ():
    def objects(case, repetition, record):
        record["measure"]["format"] = "object"
    other = Model("b", 5.0, change=objects)
    other.listed["quantization"], other.row["engine_build"] = "SQ-4", "e2"
    report = conclude(Model("a"), other)
    assert decision(report) == ("recommend", "faster_with_quality", [1])
    assert report["models"][1]["formats"] == ["object"] and report["models"][1]["quantization"] == "SQ-4"
    unknown = at("lm-dose", lambda record: record["measure"].update(format={"missing": "differs_between_requests"}))
    report = conclude(Model("a"), Model("b", 5.0, change=unknown))
    assert reasons(report) == ("unranked", ["condition_missing"]) and report["models"][1]["controls"] == ["format"]


def test_another_input_is_not_compared():
    report = conclude(Model("a"), Model("b", 1.0, change=at("lm-dose", lambda record: record["attempt"].update(
        input_sha256=kit.sha("9")))))
    assert reasons(report)[0] == "ineligible" and "incomplete" in reasons(report)[1]


def test_missing_repetitions_and_one_sided_attempts_are_not_ranked():
    short = Model("b", 1.0)
    del short.parts["short"]["attempts"][0]
    report = conclude(Model("a"), short)
    assert reasons(report) == ("ineligible", ["incomplete", "attempts_unpaired"])
    assert report["models"][1]["counts"]["not_run"] == 1
    del short.parts["long"]
    assert decision(conclude(Model("a"), short)) == ("none", "no_eligible_candidate", [])


def test_a_repeated_or_damaged_record_is_not_ranked():
    def broken(edit):
        model = Model("b", 1.0)
        edit(model.parts["short"]["attempts"])
        return conclude(Model("a"), model)
    for edit in (lambda rows: rows.append(rows[0]), lambda rows: rows[0].pop("measure"),
                 lambda rows: rows[0]["attempt"].update(repetition=True),
                 lambda rows: rows[0]["attempt"].update(repetition=1.0),
                 lambda rows: rows[0]["measure"].pop("seed"), lambda rows: rows[0]["attempt"].update(case_id="other"),
                 lambda rows: rows[0]["measure"].update(seconds=None), lambda rows: rows.append(None)):
        report = broken(edit)
        assert reasons(report) == ("ineligible", DAMAGED)
        assert decision(report) == ("none", "no_eligible_candidate", [])
        json.dumps(report, allow_nan=False)


def test_a_result_of_another_scoring_or_prompt_is_not_judged():
    for name, value in (("suite", {"rules_version": 0}), ("match", {"prompt_sha256": "q"}), ("match", None)):
        old = Model("b", 1.0)
        for part in old.parts.values():
            part[name] = value
        report = conclude(Model("a"), old)
        assert reasons(report) == ("ineligible", ["scoring_differs"])
        assert report["models"][1]["critical"] == {"missing": "not_judged"}


def test_the_same_contents_twice_are_one_model():
    twin = Model("b", 1.0)
    twin.row["identity"] = kit.sha("a")
    assert reasons(conclude(Model("a"), twin)) == ("unranked", ["identity_duplicated"])
    twin.row["identity"] = ""
    assert reasons(conclude(Model("a"), twin)) == ("ineligible", ["identity_missing"])


@pytest.mark.parametrize("value", [math.nan, math.inf, -1.0, 0, True, "1", {"missing": "no_answer"}])
def test_an_unusable_time_is_a_gap_and_not_a_fast_answer(value):
    gap = at("lm-dose", lambda record: record["measure"]["seconds"].update(total=value))
    report = conclude(Model("a"), Model("b", 1.0, change=gap))
    assert reasons(report) == ("unranked", ["time_missing"])
    assert report["models"][1]["times"]["all"]["unmeasured"] == 1
    assert decision(report, "summary") == ("recommend", "faster_with_quality", [1])
    json.dumps(report, allow_nan=False)
    assert decision(conclude(Model("a", change=gap), Model("b", 1.0))) == ("review", "baseline_time_missing", [])


# ---- the numbers ----

def test_a_known_series_has_the_nearest_rank_and_its_denominators():
    def timed(case, repetition, record):
        record["measure"]["seconds"]["total"] = float(record["measure"]["order"] + 1)
        if record["measure"]["order"] >= 70:
            record["attempt"].update(status="failed", status_reason="no_result", output=None)
    report = conclude(Model("a", change=timed), Model("b"))
    row = report["models"][0]
    assert row["times"]["all"] == {"n": 70, "unmeasured": 0, "median": 35, "p95": 67}
    assert row["counts"] == {"planned": 75, "attempted": 75, "lost": 0, "completed": 70, "failed": 5, "truncated": 0,
                             "unsupported": 0, "not_run": 0, "failure_rate": 5 / 75}
    values = [float(number) for number in range(1, 71)]
    assert extract_bench._duration_percentiles(values) == {"p50_s": 35, "p95_s": 67}


@pytest.mark.parametrize("count, median, p95", [(2, False, False), (3, True, False), (19, True, False), (20, True, True)])
def test_few_samples_show_no_median_or_p95(count, median, p95):
    row = results._spread([1.0] * count)
    few = {"missing": "few_samples"}
    assert (row["median"], row["p95"]) == (1.0 if median else few, 1.0 if p95 else few)


def test_a_model_that_answered_nothing_has_reasons_instead_of_numbers():
    def failed(case, repetition, record):
        record["attempt"].update(status="failed", status_reason="no_result", output=None, calls=[])
    report = conclude(Model("a"), Model("b", 1.0, change=failed))
    row = report["models"][1]
    assert row["counts"]["failure_rate"] == 1 and row["times"]["all"]["median"] == {"missing": "few_samples"}
    assert row["json"] == {"calls": 0, "conforming": 0, "rate": {"missing": "no_cases"}}
    assert decision(report) == ("none", "no_eligible_candidate", [])
    assert "prompt" in row["speed"] and row["speed"]["prompt"] == {"missing": "no_answer"}


def test_fields_of_the_older_corpora_are_counted_by_the_existing_bench():
    suite = kit.absolute.load_suite()
    corpus = "extract_cases.json"
    case = next(case for (name, _), case in suite.cases.items() if name == corpus and case["expect"].get("meds"))
    count = len(case["expect"]["meds"])
    fields = results._fields([results._field_counts(case, {"status": "failed", "output": None})])
    assert fields["meds"] == {"tp": 0, "fp": 0, "fn": count, "precision": {"missing": "no_cases"}, "recall": 0}
    assert set(conclude(Model("a"), Model("b"))["models"][0]["corpora"]) == {kit.SUITE.new_corpus}


def test_the_same_record_gives_the_same_result():
    models = [Model("a"), Model("b", 9.0), Model("c", 1.0, change=at("lm-dose", kit.critical))]
    assert conclude(*models) == conclude(*models)


# ---- what leaves the folder ----

def test_a_diagnosis_compares_nothing():
    stopped = dict(kit.STATE, outcome="stopped", code="llm_run_cancelled")
    late = Model("b")
    late.row, late.parts = None, {"short": None, "long": None}
    report = conclude(Model("a"), late, kind="diagnosis", state=stopped)
    assert (report["kind"], report["code"], report["decisions"]) == ("diagnosis", "llm_run_cancelled", None)
    assert report["models"][1]["name"] == "架空 b" and report["models"][1]["counts"]["not_run"] == kit.ATTEMPTS
    assert all(task["difference"] is None for task in report["models"][1]["tasks"].values())


def test_no_answer_case_or_path_is_in_the_report_or_the_history():
    secret = "/Users/private/key-SECRET"

    def leak(case, repetition, record):
        record["attempt"]["output"]["summary"] = record["attempt"]["output"].get("summary") or secret
        record["measure"]["note"] = secret
        record["measure"]["format"] = secret
        record["measure"]["tokens_per_second"] = {"prompt": {"missing": secret}, "generation": secret}
    model = Model("b", change=leak, name=secret + "/架空 b")
    model.row.update(reasons=[secret], engine_build=secret, note=secret, notes=[secret])
    model.row["metrics"]["missing"] = [secret]
    model.row["resources"]["series"] = [secret]
    model.row["seconds"]["start_to_ready"] = {"missing": secret}
    report = conclude(Model("a"), model, state=dict(kit.STATE, code=secret))
    text = json.dumps([report, results.history(report)], ensure_ascii=False)
    assert "SECRET" not in text and "/Users" not in text
    assert not [case for _, case in kit.SUITE.cases if case in text]
    assert report["models"][1]["name"] == "架空 b"


def test_history_rejects_a_recommendation_that_contradicts_the_recorded_quality():
    entry = results.history(conclude(Model("a"), Model("b", 1.0)))
    assert llm_runs.valid_history(entry)
    model = entry["models"][1]
    model["critical"] = 1
    assert not llm_runs.valid_history(entry)
    model["critical"] = 0
    model["tasks"]["extraction"] = "ineligible"
    assert not llm_runs.valid_history(entry)


def test_every_code_has_a_text():
    base = {"decision", "reason"}
    found = {row[key] for models in (
        [Model("a"), Model("b", 1.0)], [Model("a"), Model("b", 99.0)], [Model("a"), Model("b")],
        [Model("a"), Model("b", status="failed")]) for row in conclude(*models)["decisions"].values() for key in base}
    assert found <= set(llm_runs.DECISIONS) | set(llm_runs.DECISION_REASONS)
    assert set(results._VERDICTS.values()) | {"review_pending"} <= set(llm_runs.MODEL_REASONS)


# ---- whether a result still counts ----

def registered(letter, key, **values):
    return SimpleNamespace(**{"identity": kit.sha(letter) if letter else "", "key": key, "context": 16384,
                              "structured_output": "native"} | values)


def test_a_result_follows_the_contents_and_not_the_registered_id():
    report = dict(conclude(Model("a", key="qwen"), Model("b", key="x")), run="run-1")
    scoring = report["scoring"]["key"]

    def state(item, key=scoring):
        return llm_runs.standing(item, [report], key, kit.HERE)["state"]
    assert state(registered("b", "x", name="新しい表示名")) == "measured"
    assert state(registered("b", "registered-again")) == "measured"
    assert state(registered("c", "x")) == "changed"                 # other weights under the same id
    assert state(registered("b", "x"), "another scoring") == "changed"
    assert state(registered("c", "y", name="架空 b")) == "unmeasured"     # the same name, another quantization
    assert state(registered("", "x")) == "unverified"
    assert llm_runs.standing(registered("b", "x"), [dict(report, kind="diagnosis")], scoring, kit.HERE)["state"] == "unmeasured"


@pytest.mark.parametrize("damage", [lambda part: part["attempts"].append(None), lambda part: part.update(match=None)])
def test_a_model_that_could_not_be_judged_is_not_measured(damage):
    unread = Model("b", key="x")
    damage(unread.parts["short"])
    report = conclude(Model("a", key="qwen"), unread)
    states = [llm_runs.standing(registered(letter, key), [report], report["scoring"]["key"], kit.HERE)["state"]
              for letter, key in (("a", "qwen"), ("b", "x"))]
    assert states == ["measured", "changed"]
    earlier = dict(conclude(Model("a", key="qwen"), Model("b", key="x")), run="earlier")
    assert llm_runs.standing(registered("b", "x"), [report, earlier], report["scoring"]["key"], kit.HERE)["run"] == "earlier"


def test_a_recommendation_ends_with_the_models_it_was_about():
    report = conclude(Model("a", key="qwen"), Model("b", key="x"))
    scoring = report["scoring"]["key"]

    def now(*items, baseline="a"):
        found = [registered(letter, key) for letter, key in items]
        first = next((item for item in found if item.identity == kit.sha(baseline)), None)
        return llm_runs.outdated(report, SimpleNamespace(candidates=found, baseline=first), scoring, kit.HERE)
    assert now(("a", "qwen"), ("b", "x")) == [] == now(("a", "qwen"), ("b", "renamed"), ("c", "new"))
    assert now(("a", "qwen")) == ["model_changed"] == now(("a", "qwen"), ("c", "x"))
    assert now(("c", "qwen"), ("b", "x")) == ["baseline_changed"]
    assert llm_runs.outdated(report, SimpleNamespace(candidates=[], baseline=None), "other", None) == list(
        ("machine_changed", "scoring_changed", "baseline_changed", "model_changed"))
    assert llm_runs.outdated(report, SimpleNamespace(candidates=[], baseline=None), None, kit.HERE) == [
        "scoring_changed", "baseline_changed", "model_changed"]


@pytest.mark.parametrize("declared", [
    {"context": 262144}, {"context": None}, {"structured_output": "post_validated"}, {"structured_output": None}])
def test_a_result_ends_with_the_declarations_it_was_judged_by(declared):
    report = conclude(Model("a", key="qwen"), Model("b", 1.0, key="x"))
    scoring, first, other = report["scoring"]["key"], registered("a", "qwen"), registered("b", "x")

    def now(baseline, candidate):
        found = SimpleNamespace(candidates=[baseline, candidate], baseline=baseline)
        return (llm_runs.outdated(report, found, scoring, kit.HERE),
                [llm_runs.standing(item, [report], scoring, kit.HERE)["state"] for item in (baseline, candidate)])
    assert now(first, other) == ([], ["measured", "measured"])
    assert now(first, registered("b", "x", **declared)) == (["model_changed"], ["measured", "changed"])
    assert now(registered("a", "qwen", **declared), other) == (["baseline_changed"], ["changed", "measured"])


def test_a_model_that_declares_nothing_keeps_its_result():
    plain = Model("b", key="x")
    for name in ("context", "structured_output"):
        plain.row[name]["declared"] = {"missing": "not_declared"}
    report = conclude(Model("a", key="qwen"), plain)
    scoring, first = report["scoring"]["key"], registered("a", "qwen")
    same = registered("b", "renamed", name="新しい表示名", context=None, structured_output=None)
    assert llm_runs.standing(same, [report], scoring, kit.HERE)["state"] == "measured"
    assert llm_runs.outdated(report, SimpleNamespace(candidates=[first, same], baseline=first), scoring, kit.HERE) == []


def test_a_corrected_declaration_asks_for_a_new_measurement():
    short = Model("b", key="x", status="failed")
    short.row.update(reasons=["context_below_declared"], context={"declared": 262144, "observed": 16384})
    for part in short.parts.values():
        part["attempts"] = []
    report = conclude(Model("a", key="qwen"), short)
    assert report["models"][1]["critical"] == 0
    states = [llm_runs.standing(registered("b", "x", context=context), [report], report["scoring"]["key"],
                                kit.HERE)["state"] for context in (262144, 16384)]
    assert states == ["measured", "changed"]


@pytest.mark.parametrize("changed", [{"model": "Mac99,2"}, {"chip": "Imaginary M8"}, {"cores": 8}, {"memory_bytes": 1}])
def test_times_of_another_mac_are_not_taken_as_current(changed):
    report = conclude(Model("a", key="qwen"), Model("b", key="x"))
    found, scoring = [registered("a", "qwen"), registered("b", "x")], report["scoring"]["key"]
    inventory = SimpleNamespace(candidates=found, baseline=found[0])
    unrecorded = {name: value for name, value in report.items() if name != "machine"}
    for known, here in ((report, dict(kit.HERE, **changed)), (report, None), (unrecorded, kit.HERE), (unrecorded, None)):
        assert llm_runs.outdated(known, inventory, scoring, here) == ["machine_changed"]
        assert llm_runs.standing(found[1], [known], scoring, here)["state"] == "changed"
    assert llm_runs.outdated(report, inventory, scoring, dict(kit.HERE)) == []


def test_the_key_changes_with_the_rules_the_scorer_and_the_prompt(monkeypatch):
    prints = kit.SUITE.fingerprint
    key = results.key_of(prints, kit.MATCH)
    assert key != results.key_of(dict(prints, scorer_sha256="x"), kit.MATCH)
    assert key != results.key_of(prints, dict(kit.MATCH, prompt_sha256="x"))
    monkeypatch.setitem(results.RULES, "equal_margin", .1)
    assert key != results.key_of(prints, kit.MATCH)


def test_the_terminal_names_the_candidates_that_wait_for_a_person(capsys):
    report = conclude(Model("a"), Model("b", 1.0, change=at("lm-dose", kit.undecided)), Model("c", 20.0))
    assert decision(report) == ("keep", "current_fastest", []) and report["decisions"]["extraction"]["pending"] == [1]
    bench.told(dict(report, history="off"))
    lines = dict(line.split(": ", 1) for line in capsys.readouterr().out.splitlines() if ": " in line)
    waiting = f"人の確認が残る候補: 架空 b（{'b' * 12}）"
    assert lines["情報抽出"].startswith("現行維持 - ") and lines["情報抽出"].endswith(waiting)
    assert "人の確認" not in lines["要約"]


# ---- a run from the command to its report ----

@pytest.fixture
def mac(tmp_path, monkeypatch):
    mac = FakeMac(tmp_path / "mac", monkeypatch)
    monkeypatch.setenv("MCS_ROOT", str(mac.data.parent))
    return mac


@pytest.fixture
def engine(mac, monkeypatch):
    suite = runs.small_suite(runs.SHORT)
    monkeypatch.setattr(kit.absolute, "load_suite", lambda: suite)
    return runs.Engine(mac, monkeypatch)


@pytest.fixture
def command(engine, monkeypatch, capsys):
    def call(*arguments):
        monkeypatch.setattr(sys, "argv", ["compare_local_backends.py", "series", *arguments])
        code = 0
        try:
            bench.main()
        except SystemExit as stop:
            code = stop.code
        shown = capsys.readouterr()
        return code, shown.out + shown.err
    return call


def again(mac):
    """Another comparison from the same Mac, whose original model is running."""
    mac.job, mac.groups = None, {}
    return runs.planned(mac, "Q", "a")


def history(mac):
    path = mac.data / "llm-monitor/comparisons.json"
    return json.loads(path.read_text()) if path.exists() else None


def monitored(mac, **changes):
    mac.profile.update(monitor=True, **changes)
    mac.save()


def test_a_finished_run_leaves_a_result_and_no_answers(mac, command):
    run = runs.planned(mac, "Q", "a")
    code, shown = command(run)
    folder = mac.root / "runs" / run
    assert code == 0 and "情報抽出: 推薦なし" in shown and str(mac.home) not in shown
    assert {path.name for path in folder.iterdir()} == {"plan.json", "state.json", "lock", "result.json"}
    assert (folder / "result.json").stat().st_mode & 0o777 == 0o600
    state = llm_runs.status(run)
    assert (state["outcome"], state["published"], state["history"], state["publish_code"]) == ("completed", "result", "off", None)
    report = llm_runs.read_report(run)
    assert [model["key"] for model in report["models"]] == ["qwen", "a"] and report["restored"]
    assert str(mac.home) not in (folder / "result.json").read_text() and runs.SHORT not in (folder / "result.json").read_text()
    kept = (folder / "result.json").read_bytes()
    assert command("--publish", run)[0] == 0 and (folder / "result.json").read_bytes() == kept
    assert not (mac.data / "llm-monitor").exists()
    assert command("--scoring") == (0, report["scoring"]["key"] + "\n")


def test_the_history_has_a_run_once_and_the_older_files_stay_as_they_are(mac, command):
    monitored(mac)
    (mac.data / "llm-monitor").mkdir(mode=0o700)
    older = [mac.root / "comparison.json", mac.data / "llm-monitor/quality.json"]
    for path in older:
        path.write_text("[]")
    run = runs.planned(mac, "Q", "a")
    assert command(run)[0] == command("--publish", run)[0] == 0
    (kept,) = history(mac)
    assert kept[1] == run and [model["key"] for model in kept[2]["models"]] == ["qwen", "a"]
    assert [path.read_text() for path in older] == ["[]", "[]"]
    assert llm_monitor.snapshot("qwen")["scores"] == [] and llm_runs.status(run)["history"] == "saved"
    assert str(mac.home) not in json.dumps(kept)
    assert llm_monitor.comparisons()[0]["run"] == run


def replaced(mac):
    """Other weights under the same id, registered with their new contents."""
    (mac.models / "a.strata").write_text("other weights")
    runs.lc.fingerprint()


@pytest.mark.parametrize("change, reason", [
    (lambda mac, patch: None, None),
    (lambda mac, patch: setattr(mac, "hardware", ["Mac99,2", "Imaginary M8", "8", "1024"]), llm_runs.OUTDATED["machine_changed"]),
    (lambda mac, patch: replaced(mac), llm_runs.OUTDATED["model_changed"]),
    (lambda mac, patch: patch.setitem(results.RULES, "equal_margin", .1), llm_runs.OUTDATED["scoring_changed"]),
    (lambda mac, patch: mac.crash(), "現行のモデルを確認できません"),
    (lambda mac, patch: (mac.root / "profile.json").write_text("{broken"), "いまのモデルの構成を確認できません")])
def test_an_earlier_recommendation_is_not_shown_for_another_configuration(mac, command, monkeypatch, change, reason):
    run = runs.planned(mac, "Q", "a")
    assert command(run)[0] == 0
    path = mac.root / "runs" / run / "result.json"
    kept = path.read_bytes()
    change(mac, monkeypatch)
    code, shown = command("--publish", run)
    assert code == 0 and path.read_bytes() == kept
    assert ("情報抽出: " in shown, "要再評価: " in shown) == (reason is None, reason is not None)
    assert reason is None or f"- {reason}\n" in shown


CHANGED, UNCLEAR = llm_runs.OUTDATED["model_changed"], bench.UNCLEAR


@pytest.mark.parametrize("change, reasons", [
    (lambda mac: (mac.root / runs.lc.DEFINITIONS).write_text("{broken"), [UNCLEAR]),
    (lambda mac: (mac.root / runs.lc.DEFINITIONS).chmod(0o666), [UNCLEAR]),
    (lambda mac: (mac.models / "b.strata").unlink(), [UNCLEAR]),
    (lambda mac: os.utime(mac.models / "b.strata", (1, 1)), [UNCLEAR]),
    (lambda mac: (mac.rows.clear(), mac.save()), [CHANGED]),
    (lambda mac: (replaced(mac), os.utime(mac.models / "b.strata", (1, 1))), [CHANGED, UNCLEAR])],
    ids=["unreadable", "permission", "disk_removed", "touched", "unregistered", "one_of_each"])
def test_a_candidate_that_cannot_be_read_now_is_not_told_as_changed(mac, command, change, reasons):
    """``a`` is registered in profile.json, ``b`` in candidates.json."""
    run = runs.planned(mac, "Q", "a", "b")
    assert command(run)[0] == 0
    change(mac)
    code, shown = command("--publish", run)
    assert code == 0 and "情報抽出: " not in shown
    assert [line[2:] for line in shown.splitlines() if line.startswith("- ")] == reasons


def test_the_history_of_another_tenant_is_not_written(mac, command):
    monitored(mac, tenant_home=str(mac.home / "other"))
    run = runs.planned(mac, "Q", "a")
    assert command(run)[0] == 0 and history(mac) is None
    assert llm_runs.status(run)["history"] == "off"


def test_the_first_display_also_checks_for_changes_during_a_run(mac, command, monkeypatch):
    run = runs.planned(mac, "Q", "a")
    publish = bench.publish_run

    def changed(name):
        kept = publish(name)
        replaced(mac)
        return kept

    monkeypatch.setattr(bench, "publish_run", changed)
    code, shown = command(run)
    assert code == 0 and CHANGED in shown and "情報抽出: " not in shown
    assert llm_runs.read_report(run)["kind"] == "result"


def test_the_mac_is_the_one_that_measured_and_not_the_one_that_publishes(mac, engine, command):
    monitored(mac)
    run = runs.planned(mac, "Q", "a")
    runs.runner.run(run, suite=kit.absolute.load_suite())
    measured, mac.hardware = llm_runs.machine(), ["Mac99,2", "Imaginary M8", "8", "1024"]
    assert command("--publish", run)[0] == 0
    report = llm_runs.read_report(run)
    assert measured == kit.HERE == report["machine"] == history(mac)[0][2]["machine"]
    assert "machine_changed" in llm_runs.outdated(
        report, SimpleNamespace(candidates=[], baseline=None), report["scoring"]["key"], llm_runs.machine())


def test_a_failed_history_is_not_a_failed_run(mac, command):
    monitored(mac)
    folder = mac.data / "llm-monitor"
    folder.mkdir(mode=0o700)
    (folder / "comparisons.json").write_text("{broken")
    run = runs.planned(mac, "Q", "a")
    code, shown = command(run)
    state = llm_runs.status(run)
    assert code == 0 and llm_runs.MESSAGES["llm_run_history_failed"] in shown
    assert (state["published"], state["history"], state["restored"], state["code"]) == ("result", "failed", True, None)
    (folder / "comparisons.json").unlink()
    assert command("--publish", run)[0] == 0
    assert len(history(mac)) == 1 and llm_runs.status(run)["history"] == "saved"


def test_a_full_disk_keeps_the_answers_for_another_try_and_the_last_result(mac, engine, command):
    first = runs.planned(mac, "Q", "a")
    assert command(first)[0] == 0
    second = again(mac)
    runs.runner.run(second, suite=kit.absolute.load_suite())
    mac.full = True
    code, shown = command("--publish", second)
    assert str(code).startswith("llm_run_publish_failed: ") and str(mac.home) not in str(code) + shown
    assert llm_runs.status(second)["published"] is None and llm_runs.read_result(second, 1, "short")
    assert [report["run"] for report in llm_runs.reports()] == [first]
    mac.full = False
    (mac.root / "runs" / second / ".atomic.cut.tmp").write_text("half")     # what a process killed while writing leaves
    assert command("--publish", second)[0] == 0
    assert {report["run"] for report in llm_runs.reports()} == {first, second}
    assert not (mac.root / "runs" / second / ".atomic.cut.tmp").exists()


def test_a_declared_capability_failure_is_still_accounted_for(mac, engine, command):
    mac.rows[0].update(context=32768)
    mac.save()
    engine.contexts["Imaginary-B"] = 20000
    run = runs.planned(mac, "Q", "b")
    assert command(run)[0] == 0
    report = llm_runs.read_report(run)
    assert report["kind"] == "result" and report["models"][1]["status"] == "failed"
    assert report["models"][1]["counts"]["not_run"] == 3


@pytest.mark.parametrize("damage", [
    "answers_gone", "summary_gone", "incomplete", "other_model", "unexpected_identity",
    "reordered", "condition", "phase", "order", "repeat", "planned", "attempted", "not_run",
])
def test_a_damaged_measurement_keeps_the_previous_result_and_the_remaining_answers(mac, engine, command, damage):
    first = runs.planned(mac, "Q", "a")
    assert command(first)[0] == 0
    run = again(mac)
    runs.runner.run(run, suite=kit.absolute.load_suite())
    folder = llm_runs.folder(run) / "results/1"
    in_part = damage in ("answers_gone", "incomplete", "reordered", "condition", "phase", "order", "repeat", "planned")
    path = folder / ("short.json" if in_part else "candidate.json")
    kept = path.read_bytes()
    if damage.endswith("_gone"):
        path.unlink()
    else:
        data = json.loads(kept)
        if damage == "incomplete":
            data["attempts"].pop()
        elif damage == "reordered":
            data["attempts"].reverse()
        elif damage in ("condition", "phase", "order", "repeat"):
            data["attempts"][0]["measure"][damage] = {
                "condition": "long", "phase": "repeat", "order": False, "repeat": True}[damage]
        elif damage == "planned":
            data["planned"] += 1
        elif damage == "attempted":
            data["conditions"]["long"]["attempted"] = False
        elif damage == "not_run":
            data["counts"]["not_run"] = False
        elif damage == "unexpected_identity":
            data["identity"] = "a" * 64
        else:
            data["candidate"] = llm_runs.read_result(run, 0, "candidate")["candidate"]
        path.write_text(json.dumps(data))
    code, _shown = command("--publish", run)
    assert code == str(llm_runs.RunRefused("llm_run_publish_failed"))
    assert "空き容量" in code and "測定記録" in code and "計画" in code and "測り直してください" in code
    assert [report["run"] for report in llm_runs.reports()] == [first]
    assert llm_runs.read_result(run, 0, "short") and llm_runs.status(run)["published"] is None
    path.write_bytes(kept)
    assert command("--publish", run)[0] == 0 and llm_runs.read_report(run)["kind"] == "result"


@pytest.mark.parametrize("changed", ["prompt", "max_tokens", "scorer"])
def test_answers_of_an_earlier_scoring_are_kept_and_not_published(mac, engine, command, monkeypatch, changed):
    monitored(mac)
    first = runs.planned(mac, "Q", "a")
    assert command(first)[0] == 0
    second = again(mac)
    suite, match = kit.absolute.load_suite(), runs.runner.match()
    runs.runner.run(second, suite=suite)
    with monkeypatch.context() as updated:
        if changed == "prompt":
            updated.setattr(runs.runner, "match", lambda: dict(match, prompt_sha256="another"))
        elif changed == "max_tokens":
            updated.setattr(runs.runner.extract_llm, "MAX_TOKENS", runs.runner.extract_llm.MAX_TOKENS + 1)
        else:
            other = replace(suite, fingerprint=dict(suite.fingerprint, scorer_sha256="another"))
            updated.setattr(kit.absolute, "load_suite", lambda: other)
        code, _shown = command("--publish", second)
        assert code == str(llm_runs.RunRefused("llm_run_scoring_changed"))
        state = llm_runs.status(second)
        assert (state["published"], state["publish_code"], state["restored"]) == (None, "llm_run_scoring_changed", True)
        assert llm_runs.read_result(second, 1, "short")
        known = llm_runs.reports()
        assert [report["run"] for report in known] == [first] == [row[1] for row in history(mac)]
        scoring = command("--scoring")[1].strip()
        model = known[0]["models"][1]
        item = SimpleNamespace(identity=model["identity"], key=model["key"], **{
            name: model[name]["declared"] for name in ("context", "structured_output")})
        assert llm_runs.standing(item, known, known[0]["scoring"]["key"], llm_runs.machine())["state"] == "measured"
        assert llm_runs.standing(item, known, scoring, llm_runs.machine())["state"] == "changed"
    assert command("--publish", second)[0] == 0         # with the version that measured it
    assert llm_runs.read_report(second)["kind"] == "result" and llm_runs.status(second)["publish_code"] is None


def test_a_real_measurement_meets_the_conditions_and_is_ranked(mac, engine, command, monkeypatch):
    suite = runs.judgeable(kit.absolute.load_suite())
    monkeypatch.setattr(kit.absolute, "load_suite", lambda: suite)
    (case,) = suite.cases.values()
    engine.answer = json.dumps(kit.answer(case), ensure_ascii=False)
    engine.before = lambda count: setattr(engine, "seconds", 1 if engine.model == "Model-A" else 2)
    run = runs.planned(mac, "Q", "a")
    code, shown = command(run)
    report = llm_runs.read_report(run)
    assert code == 0 and "情報抽出: 推薦 " in shown
    assert [(model["controls"], model["reasons"]) for model in report["models"]] == [([], []), ([], [])]
    for task in ("extraction", "structured_output"):
        assert [model["tasks"][task]["state"] for model in report["models"]] == ["eligible", "eligible"]
        assert decision(report, task) == ("recommend", "faster_with_quality", [1])
        assert report["models"][1]["tasks"][task]["difference"] == {
            "attempts": 3, "seconds": pytest.approx(-3), "ratio": pytest.approx(-.5), "worse": 0, "better": 0}


def test_a_stopped_run_leaves_a_diagnosis_beside_the_last_result(mac, engine, command):
    monitored(mac)
    first = runs.planned(mac, "Q", "a")
    assert command(first)[0] == 0
    second = again(mac)
    engine.silent.add("Model-A")
    code, _shown = command(second)
    assert code == str(llm_runs.RunRefused("llm_run_no_response"))
    report = llm_runs.read_report(second)
    assert (report["kind"], report["code"], report["decisions"]) == ("diagnosis", "llm_run_no_response", None)
    assert report["models"][0]["counts"]["completed"] == 3 and report["models"][1]["counts"]["not_run"] == 3
    assert not (mac.root / "runs" / second / "results").exists()
    assert [row[1] for row in history(mac)] == [first]
    assert [report["kind"] for report in llm_runs.reports()] == ["diagnosis", "result"]


@pytest.mark.parametrize("damaged", [False, True])
def test_attempts_whose_answers_were_lost_are_not_told_as_not_run(mac, engine, command, damaged):
    """Killed during the second case of the candidate, before its answers were stored."""
    run = runs.planned(mac, "Q", "a")

    def kill(*_args):
        raise Killed

    with pytest.MonkeyPatch.context() as dead:
        def before(_count):
            state = llm_runs.read_state(run)
            if state["position"] == 1 and state["condition_done"] == 1:
                dead.setattr(llm_runs, "_write", kill)          # nothing after this reaches the disk
                kill()
        engine.before = before
        with pytest.raises(Killed):
            runs.runner.run(run, suite=kit.absolute.load_suite())
    assert llm_runs.status(run)["interrupted"] and llm_runs.read_result(run, 1, "short") is None
    engine.before = lambda count: None
    moves.recover()
    if damaged:
        state = llm_runs.read_state(run)
        state["counts"]["completed"] = "4"
        llm_runs.write_state(run, state)
    assert command("--publish", run)[0] == 0
    report = llm_runs.read_report(run)
    first, second = report["models"]
    assert (report["kind"], first["counts"]["completed"], first["counts"]["lost"]) == ("diagnosis", 3, 0)
    for counts in (second["counts"], *second["corpora"].values()):
        assert [counts[name] for name in ("planned", "attempted", "lost", "not_run")] == [3, 1, 1, 2]
        assert counts["completed"] == (0 if damaged else 1)
        assert counts["failure_rate"] == ({"missing": "no_answer"} if damaged else 0)
    assert "not_run" not in second["codes"]


def test_lost_attempts_that_failed_are_in_the_failure_rate(mac, engine, command, monkeypatch):
    """The short condition of the candidate is stored; two long cases fail and the third is cut off by a kill."""
    monkeypatch.setattr(kit.absolute, "load_suite", lambda: BOTH)
    run, answered = runs.planned(mac, "Q", "a"), extract_bench.run_case

    def failing(*args, **values):
        output, meta, seconds = answered(*args, **values)
        state = llm_runs.read_state(run)
        failed = (state["position"], state["condition"]) == (1, "long")
        return (None, dict(meta, failure_reason="validation"), seconds) if failed else (output, meta, seconds)
    monkeypatch.setattr(extract_bench, "run_case", failing)

    def kill(*_args):
        raise Killed

    with pytest.MonkeyPatch.context() as dead:
        def before(_count):
            state = llm_runs.read_state(run)
            if (state["position"], state["condition"], state["condition_done"]) == (1, "long", 2):
                dead.setattr(llm_runs, "_write", kill)
                kill()
        engine.before = before
        with pytest.raises(Killed):
            runs.runner.run(run, suite=BOTH)
    engine.before = lambda count: None
    moves.recover()
    assert command("--publish", run)[0] == 0
    counts = llm_runs.read_report(run)["models"][1]["counts"]
    assert counts == {"planned": 6, "attempted": 5, "lost": 2, "completed": 3, "failed": 2, "truncated": 0,
                      "unsupported": 0, "not_run": 1, "failure_rate": 2 / 5}
    assert llm_runs.read_state(run)["counts"]["failed"] == counts["failed"]


@pytest.mark.parametrize("ended", [
    None, {}, {"completed": 40, "failed": 0, "truncated": 0, "unsupported": 0},
    {"completed": kit.ATTEMPTS - 1, "failed": True, "truncated": 0, "unsupported": 0},
])
def test_lost_attempts_of_unknown_outcome_leave_no_failure_rate(ended):
    """Without the progress, or with one that does not add up, the stored attempts alone give no rate."""
    model = Model("b")
    lost = [(row["attempt"]["corpus"], row["attempt"]["case_id"], row["attempt"]["repetition"])
            for row in model.parts["short"]["attempts"][-2:]]
    model.parts["short"]["attempts"] = model.parts["short"]["attempts"][:-2]
    judged = results.judge(kit.SUITE, kit.MATCH, 1, model.listed, model.row, model.parts, lost, ended)
    counts = judged["public"]["counts"]
    assert (counts["lost"], counts["completed"], counts["not_run"]) == (2, kit.ATTEMPTS - 2, 0)
    assert counts["failure_rate"] == {"missing": "no_answer"}


def test_lost_attempts_of_two_corpora_are_not_shared_out_by_guess():
    suite, model, first = kit.absolute.load_suite(), Model("b"), {}
    for item in kit.absolute.plan(suite):
        first.setdefault(item["corpus"], (item["corpus"], item["case_id"], item["repetition"]))
    lost = list(first.values())[:2]
    ended = {"completed": 1, "failed": 1, "truncated": 0, "unsupported": 0}
    public = results.judge(suite, kit.MATCH, 1, model.listed, model.row, {}, lost, ended)["public"]
    assert (public["counts"]["lost"], public["counts"]["failed"], public["counts"]["failure_rate"]) == (2, 1, 1 / 2)
    for corpus, _case, _repetition in lost:
        assert public["corpora"][corpus]["failure_rate"] == {"missing": "no_answer"}


def test_nothing_is_published_before_the_original_model_is_back(mac, engine, command):
    run = runs.planned(mac, "Q", "a")
    engine.before = lambda count: mac.never_ready.add("Q") if count == 7 else None
    code, _shown = command(run)
    assert "llm_start_failed" in str(code) and llm_runs.status(run)["recovery_required"]
    assert command("--publish", run)[0] == bench.REFUSED and llm_runs.read_report(run) is None
    assert llm_runs.read_result(run, 0, "short")
    mac.never_ready.clear()
    moves.recover()
    assert command("--publish", run)[0] == 0
    assert llm_runs.read_report(run)["kind"] == "diagnosis" and not os.path.lexists(sw.ROOT / "restore.json")


def test_a_plan_that_was_not_carried_out_has_nothing_to_publish(mac, command):
    run = runs.planned(mac, "Q", "a")
    code, shown = command("--publish", run)
    assert code == bench.REFUSED and "llm_run_not_started" in shown and llm_runs.status(run)["phase"] == "planned"
