"""Exercise a single immutable application revision in isolation and keep only bounded CI metrics."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import perf_counter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
try:
    from scripts.development.careboard_demo import build
finally:
    sys.path.pop(0)


def validate(tag, level):
    if tag == "HEAD" and level in ("smoke", "map", "generator"):
        return "head"
    if level in ("generator", "pages") and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        return "stable"
    raise ValueError("unexpected application revision for this check")


def _call(*args):
    # Only the tag resolver and diff planner need the workflow's read-only API credentials.
    started = perf_counter()
    code = subprocess.run(args, check=False).returncode
    return code, round(perf_counter() - started, 3)


def _write(path, data):
    with path.open("x", encoding="utf-8") as output:
        print(json.dumps(data, allow_nan=False, sort_keys=True), file=output)


def run(tag, level, temp, *, candidate, command=_call):
    variant = validate(tag, level)
    if not re.fullmatch("[a-f0-9]{40}", candidate):
        raise ValueError("invalid generator commit")
    small = level == "smoke"
    reports = temp / "careboard-reports"
    reports.mkdir(exist_ok=True)
    site = temp / f"site-{variant}"
    timing = reports / f"{variant}-build.json"
    started = perf_counter()
    python = (sys.executable, "-IB")
    roads = ("--smoke-map",) if small else ("--map-cache", temp / "careboard-maps")
    code, _ = command(*python, HERE / "build.py", "--tag", tag, "--output", site, "--timings", timing,
                      "--cache", temp / "careboard-inputs", *roads)
    record = json.loads(timing.read_bytes()) if timing.is_file() else {}
    problem = None
    if code or record.get("status") != "success":
        problem = record.get("map_error") or record.get("failed_phase") or "build"
    else:
        version = json.loads((site / "version.json").read_bytes())
        marker = "synthetic_roads" if small else None
        if (version.get("tag") != tag or record["tag"] != tag or version.get("commit") != record["commit"]
                or record["generator_commit"] != candidate or (tag == "HEAD" and record["commit"] != candidate)
                or version.get("ci_only") != marker):
            problem = "wrong_revision"
        else:
            code, _ = command(*python, HERE / "inspect_artifact.py", site, "--output", reports / f"{variant}-artifact.json")
            if code:
                problem = "inventory"
    if not problem:
        # The intercepted smoke is never a transfer measurement. Use fresh HTTP sessions separately.
        smoke = ("node", HERE / "smoke.mjs", site)
        code, elapsed = command(*smoke)
        chrome = {"schema": 1, "smoke_seconds": elapsed, "smoke_exit": code}
        if level == "generator":
            http = reports / f"{variant}-browser.json"
            chrome["http_exit"], chrome["http_seconds"] = command(*smoke, "--measure", http, "--trials", "1")
        if code or chrome.get("http_exit"):
            problem = "smoke" if code else "http"
        _write(reports / f"{variant}-chrome.json", chrome)
    result = {"schema": 1, "variant": variant, "level": level, "tag": tag, "failure": problem,
              "seconds": round(perf_counter() - started, 3)}
    for key in ("commit", "generator_commit", "map_cache", "map_input", "pbf_bytes"):
        result[key] = record.get(key)
    result["download_seconds"] = (record.get("seconds", {}).get("source_download")
                                  if result["map_input"] == "download" else None)
    _write(reports / f"{variant}-run.json", result)
    return result


def transfer(result):
    if result["map_input"] in ("unused", "hit"):
        return "no download"
    if result["pbf_bytes"] is None or result["download_seconds"] is None:
        return "download size unknown"
    return f"download {result['pbf_bytes']} bytes in {result['download_seconds']:.2f} s"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--level", choices=("smoke", "map", "generator", "pages"), required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--candidate")
    parser.add_argument("--map-key", action="store_true")
    args = parser.parse_args()
    validate(args.tag, args.level)
    if args.map_key:
        if args.level == "smoke":
            parser.error("synthetic roads are never cached")
        print("identity=" + build.map_key(args.tag))
        return 0
    if not args.candidate:
        parser.error("expected the planned generator commit")
    result = run(args.tag, args.level, Path(os.environ["RUNNER_TEMP"]), candidate=args.candidate)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(f"### {result['variant']} · {args.tag} · {result['failure'] or 'passed'}\n", file=summary)
        print(f"Application `{result['commit']}` · generator `{result['generator_commit']}`  ", file=summary)
        print(f"Job `{os.environ['GITHUB_JOB']}` · {result['seconds']} s · "
              f"reruns {int(os.environ['GITHUB_RUN_ATTEMPT']) - 1}  ", file=summary)
        print(f"Road cache `{result['map_cache']}` · input `{result['map_input']}` · "
              f"{transfer(result)}", file=summary)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"cache={result['map_cache']}", file=output)
    return int(bool(result["failure"]))


if __name__ == "__main__":
    raise SystemExit(main())
