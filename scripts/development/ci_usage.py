#!/usr/bin/env python3
"""Report how much runner time ci.yml used, and how much of it went to cancelled runs.

Reads the workflow's completed runs and their jobs through the GitHub CLI
(`gh api`, GET only) and prints runner hours by conclusion, lane and branch,
plus how soon a newer run of the same concurrency group followed each cancelled
one. GitHub does not say why a run was cancelled, so that part is an estimate.
It changes nothing on GitHub. `--save` keeps the fetched data and `--load` reports it again without
the network, so two people can compare the same numbers.

The jobs endpoint returns a run's latest attempt only: time spent on earlier
attempts of a re-run is not included.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys

RUN_FIELDS = "{id, event, conclusion, branch: .head_branch, created: .created_at}"
JOB_FIELDS = "{name, conclusion, started: .started_at, completed: .completed_at, runner: .runner_name}"
REPLACED_WITHIN = (2, 5, 10, 20, 60)
WORKERS = 12
MAX_RUNS = 1000   # GitHub lists no more than this for a filtered query


def _gh(path, query):
    result = subprocess.run(["gh", "api", path, "-q", query], capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise SystemExit(f"gh api {path} failed: {result.stderr.strip()[:300]}")
    return json.loads(result.stdout or "[]")


def fetch(repository, limit):
    """The newest ``limit`` completed runs of ci.yml, each with its jobs."""
    found_runs = {}   # by id: a run finishing between two pages shifts them, which repeats a run
    page = 1
    while len(found_runs) < limit:
        found = _gh(f"repos/{repository}/actions/workflows/ci.yml/runs?status=completed&per_page=100&page={page}",
                    f"[.workflow_runs[] | {RUN_FIELDS}]")
        found_runs.update((run["id"], run) for run in found)
        if len(found) < 100:
            break
        page += 1
    runs = list(found_runs.values())[:limit]

    def jobs(run):
        return _gh(f"repos/{repository}/actions/runs/{run['id']}/jobs?per_page=100", f"[.jobs[] | {JOB_FIELDS}]")

    with ThreadPoolExecutor(WORKERS) as pool:
        for run, found in zip(runs, pool.map(jobs, runs)):
            run["jobs"] = found
    return runs


def _seconds(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def job_hours(job):
    """Runner hours of one job; a job that never got a runner used none."""
    if not (job["runner"] and job["started"] and job["completed"]):
        return 0.0
    return max(0.0, _seconds(job["completed"]) - _seconds(job["started"])) / 3600


def _group(run):
    """What stands for the run's `ci-${{ github.ref }}` group in ci.yml.

    A pull request runs on refs/pull/N/merge and every other event on the branch
    itself, so both show the same head branch without ever cancelling each other. Two
    pull requests opened from one branch count as one group: the runs API leaves the
    pull request number out once the pull request is closed."""
    return run["branch"], run["event"] == "pull_request"


def summarize(runs, top=10):
    """Aggregate fetched runs; the same input always gives the same report."""
    hours, counts = Counter(), Counter()
    lanes, branches = Counter(), Counter()
    groups = {}
    for run in runs:
        used = sum(map(job_hours, run["jobs"]))
        conclusion = run["conclusion"] or "unknown"
        hours[conclusion] += used
        counts[conclusion] += 1
        groups.setdefault(_group(run), []).append((_seconds(run["created"]), run["id"], conclusion, used))
        if conclusion == "cancelled":
            branches[run["branch"]] += used
            for job in run["jobs"]:
                lanes[job["name"].split(" (")[0]] += job_hours(job)
    replaced = {limit: {"runs": 0, "hours": 0.0} for limit in REPLACED_WITHIN}
    for entries in groups.values():
        entries.sort()
        for (started, _id, conclusion, used), following in zip(entries, entries[1:]):
            if conclusion != "cancelled":
                continue
            for limit, bucket in replaced.items():
                if following[0] - started < limit * 60:
                    bucket["runs"] += 1
                    bucket["hours"] += used
    total = sum(hours.values())

    def ranked(counter):
        return [{"name": name, "hours": round(value, 1)}
                for name, value in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))[:top] if value]

    return {
        "runs": len(runs),
        "from": min((run["created"] for run in runs), default=None),
        "to": max((run["created"] for run in runs), default=None),
        "runner_hours": round(total, 1),
        "conclusions": {name: {"runs": counts[name], "hours": round(hours[name], 1),
                               "hours_share": round(hours[name] / total, 3) if total else 0.0}
                        for name in sorted(counts)},
        "cancelled_by_lane": ranked(lanes),
        "cancelled_by_branch": ranked(branches),
        "cancelled_replaced_within_minutes": {
            str(limit): {"runs": bucket["runs"], "hours": round(bucket["hours"], 1)}
            for limit, bucket in replaced.items()},
    }


def print_text(report):
    print(f"ci.yml: {report['runs']} completed runs, {report['from']} .. {report['to']}, "
          f"{report['runner_hours']} runner hours (latest attempts)")
    for name, entry in report["conclusions"].items():
        print(f"  {name:<10} {entry['runs']:>5} runs {entry['hours']:>8} h  {entry['hours_share']:.0%} of the hours")
    for title, key in (("lane", "cancelled_by_lane"), ("branch", "cancelled_by_branch")):
        print(f"cancelled runner hours by {title}:")
        for entry in report[key]:
            print(f"  {entry['hours']:>8} h  {entry['name']}")
    print("cancelled runs followed by a newer run of the same concurrency group (estimate, cumulative):")
    for limit, entry in report["cancelled_replaced_within_minutes"].items():
        print(f"  within {limit:>2} min  {entry['runs']:>5} runs {entry['hours']:>8} h")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repository", default="yusuketakuma/hermes-mcs")
    parser.add_argument("--limit", type=int, default=300, help="newest completed runs to read (default 300; one request each)")
    parser.add_argument("--save", type=Path, help="write the fetched runs to this JSON file")
    parser.add_argument("--load", type=Path, help="report a saved JSON file instead of asking GitHub")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= MAX_RUNS:
        parser.error(f"--limit must be between 1 and {MAX_RUNS}")
    if args.load:
        runs = json.loads(args.load.read_text(encoding="utf-8"))
    else:
        runs = fetch(args.repository, args.limit)
    if args.save:
        args.save.write_text(json.dumps(runs), encoding="utf-8")
    report = summarize(runs)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_text(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
