"""Synthetic checks for the CI runner-time report; nothing here asks GitHub."""
import importlib.util
import json
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "development" / "ci_usage.py"
_spec = importlib.util.spec_from_file_location("ci_usage", _PATH)
ci_usage = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_usage)


def job(name, start, end, runner="synthetic-runner"):
    return {"name": name, "conclusion": "success", "started": f"2026-01-01T{start}:00Z",
            "completed": f"2026-01-01T{end}:00Z", "runner": runner}


def run(number, created, conclusion, jobs, branch="synthetic/a", event="pull_request"):
    return {"id": number, "event": event, "conclusion": conclusion, "branch": branch,
            "created": f"2026-01-01T{created}:00Z", "jobs": jobs}


# newest first, the order GitHub returns
RUNS = [
    run(3, "02:00", "success", [job("lint", "02:00", "02:30"), job("pytest-linux (1)", "02:00", "04:00")]),
    run(2, "01:00", "cancelled", [job("pytest-linux (1)", "01:00", "01:30"), job("pytest-linux (2)", "01:00", "01:30"),
                                  job("pytest-macos (1)", "01:00", "01:30", runner="")]),
    run(4, "00:59", "failure", [job("lint", "00:59", "01:29")], branch="synthetic/b"),
    run(1, "00:57", "cancelled", [job("pytest-macos (1)", "00:57", "01:12")]),
]


def test_hours_are_split_by_conclusion_lane_and_branch():
    report = ci_usage.summarize(RUNS)
    assert report["runs"] == 4 and report["runner_hours"] == 4.2
    assert report["from"] == "2026-01-01T00:57:00Z" and report["to"] == "2026-01-01T02:00:00Z"
    assert report["conclusions"]["cancelled"] == {"runs": 2, "hours": 1.2, "hours_share": 0.294}
    assert report["conclusions"]["success"]["hours"] == 2.5
    # shards add up under their lane, and a job that never got a runner used nothing
    assert report["cancelled_by_lane"] == [{"name": "pytest-linux", "hours": 1.0}, {"name": "pytest-macos", "hours": 0.2}]
    assert report["cancelled_by_branch"] == [{"name": "synthetic/a", "hours": 1.2}]


def test_replacement_looks_at_the_next_run_of_the_same_branch():
    replaced = ci_usage.summarize(RUNS)["cancelled_replaced_within_minutes"]
    # run 4 started two minutes after run 1 but on another branch
    assert replaced["2"] == {"runs": 0, "hours": 0.0}
    assert replaced["5"]["runs"] == 1
    assert replaced["60"]["runs"] == 1   # exactly 60 minutes is not within 60


def test_a_branch_run_does_not_replace_a_pull_request_run():
    # full-ci dispatches on the branch ref, which is another concurrency group
    runs = [run(1, "12:00", "cancelled", [job("lint", "12:00", "12:04")]),
            run(2, "12:01", "cancelled", [job("lint", "12:01", "12:09")], event="workflow_dispatch"),
            run(3, "12:04", "success", []),
            run(4, "12:09", "success", [], event="workflow_dispatch")]
    report = ci_usage.summarize(runs)
    replaced = report["cancelled_replaced_within_minutes"]
    assert [replaced[limit]["runs"] for limit in ("2", "5", "10")] == [0, 1, 2]
    # the hours of a branch still cover both kinds of run
    assert report["cancelled_by_branch"] == [{"name": "synthetic/a", "hours": 0.2}]


def test_the_order_of_the_input_does_not_change_the_report():
    assert ci_usage.summarize(RUNS) == ci_usage.summarize(RUNS[::-1])


def test_no_runs_is_an_empty_report():
    report = ci_usage.summarize([])
    assert report["runs"] == 0 and report["runner_hours"] == 0 and report["from"] is None
    ci_usage.print_text(report)


def test_a_saved_file_is_reported_without_asking_github(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ci_usage, "_gh", lambda *_: pytest.fail("the report asked GitHub"))
    saved = tmp_path / "runs.json"
    saved.write_text(json.dumps(RUNS), encoding="utf-8")
    assert ci_usage.main(["--load", str(saved), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(json.dumps(ci_usage.summarize(RUNS)))
    assert ci_usage.main(["--load", str(saved)]) == 0
    assert "29% of the hours" in capsys.readouterr().out


@pytest.mark.parametrize("limit", ["0", "1001"])
def test_a_limit_github_cannot_answer_is_refused(monkeypatch, limit):
    monkeypatch.setattr(ci_usage, "_gh", lambda *_: pytest.fail("the report asked GitHub"))
    with pytest.raises(SystemExit):
        ci_usage.main(["--limit", limit])


def test_fetch_reads_pages_once_and_keeps_each_run_with_its_jobs(monkeypatch):
    first = [{"id": n, "event": "pull_request", "conclusion": "success", "branch": "synthetic/a",
              "created": "2026-01-01T00:00:00Z"} for n in range(100)]
    asked = []

    def answer(path, _query):
        asked.append(path)
        if "/jobs" in path:
            return [job(path.split("/runs/")[1].split("/")[0], "00:00", "00:01")]
        return [dict(item) for item in first] if path.endswith("page=1") else [dict(first[-1]), {**first[0], "id": 100}]

    monkeypatch.setattr(ci_usage, "_gh", answer)
    runs = ci_usage.fetch("synthetic/repository", 150)
    assert [item["id"] for item in runs] == list(range(101))
    assert all(item["jobs"][0]["name"] == str(item["id"]) for item in runs)
    assert sum("/jobs" not in path for path in asked) == 2


def test_a_run_repeated_between_pages_does_not_shorten_the_result(monkeypatch):
    pages = {1: range(100), 2: range(99, 199), 3: range(199, 250)}

    def answer(path, _query):
        if "/jobs" in path:
            return []
        return [{"id": n, "event": "pull_request", "conclusion": "success", "branch": "synthetic/a",
                 "created": "2026-01-01T00:00:00Z"} for n in pages[int(path.rsplit("=", 1)[1])]]

    monkeypatch.setattr(ci_usage, "_gh", answer)
    assert [item["id"] for item in ci_usage.fetch("synthetic/repository", 200)] == list(range(200))
