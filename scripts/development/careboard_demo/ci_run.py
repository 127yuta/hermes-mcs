"""Exercise a single immutable application revision in isolation and keep only bounded CI metrics."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby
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
    from scripts.development.careboard_demo import build, site_layout
finally:
    sys.path.pop(0)


CHANGES = ("ui", "python", "seed", "map", "runtime", "tag")


def validate(tag, level):
    if tag == "HEAD" and level in ("smoke", "map", "generator"):
        return "head"
    if tag == "HEAD" and level == "update":
        return "update"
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


def _same_files(first, second):
    trees = [{path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}
             for root in (first, second)]
    return trees[0] == trees[1]


def _checks(level, site, reports, variant):
    """Name every command that must pass on a complete site. Served from memory unless a server is named."""
    python, node = (sys.executable, "-IB"), ("node",)
    smoke, http = (*node, HERE / "smoke.mjs", site), (*node, HERE / "http_check.mjs", "--site", site)
    if level == "update":
        variants = site.with_name("variants")
        update = (*node, HERE / "update_check.mjs", site, variants)
        return [*((f"variant_{change}", (*python, HERE / "site_variant.py", site, variants / change, "--change", change))
                  for change in CHANGES),
                ("update", (*update, "--output", reports / "update-browser.json")),
                ("update_webkit", (*update, "--browser", "webkit", "--output", reports / "update-webkit-browser.json"))]
    checks = [("acceptance", (*python, HERE / "acceptance.py", site, "--output", reports / f"{variant}-acceptance.json")),
              ("smoke", smoke)]
    if level in ("generator", "pages"):
        checks.append(("http_cf", (*http, "--server", "cf")))
    if level == "generator":
        prefix = ("--server", "node", "--base-path", "/hermes-mcs/")
        checks += [("smoke_cf", (*smoke, "--server", "cf")),
                   ("http_node", (*http, *prefix)), ("smoke_node", (*smoke, *prefix)),
                   ("smoke_webkit", (*smoke, "--browser", "webkit")),
                   # The intercepted smoke is never a transfer measurement. Use fresh HTTP sessions separately.
                   ("measure", (*smoke, "--measure", reports / f"{variant}-browser.json", "--trials", "1"))]
    return checks


def _check_results(level, checks, command):
    """Overlap read-only probes of one build, keeping acceptance and transfer measurements isolated."""
    def independent(item):
        return level == "generator" and item[0] in {
            "smoke", "http_cf", "smoke_cf", "http_node", "smoke_node", "smoke_webkit",
        }

    def execute(item):
        name, args = item
        return name, command(*args)

    for parallel, batch in groupby(checks, independent):
        if parallel:
            # Each command owns its temporary profile and ephemeral port. Report failures in plan order.
            with ThreadPoolExecutor(max_workers=2) as pool:
                yield from pool.map(execute, batch)
        else:
            yield from map(execute, batch)


def run(tag, level, temp, *, candidate, command=_call):
    variant = validate(tag, level)
    if not re.fullmatch("[a-f0-9]{40}", candidate):
        raise ValueError("invalid generator commit")
    small = level in ("smoke", "update")
    reports = temp / "careboard-reports"
    reports.mkdir(exist_ok=True)
    site = temp / f"site-{variant}"
    timing = reports / f"{variant}-build.json"
    started = perf_counter()
    python = (sys.executable, "-IB")
    roads = ("--smoke-map",) if small else ("--map-cache", temp / "careboard-maps")
    building = (*python, HERE / "build.py", "--tag", tag, "--cache", temp / "careboard-inputs", *roads)
    code, _ = command(*building, "--output", site, "--timings", timing)
    record = json.loads(timing.read_bytes()) if timing.is_file() else {}
    unclassified = (record.get("operations") or {}).get("unclassified", [])
    problem = digest = None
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
            digest = site_layout.site_digest(version)
            code, _ = command(*python, HERE / "inspect_artifact.py", site, "--output", reports / f"{variant}-artifact.json",
                              *(("--publishable",) if level == "pages" else ()))
            if code:
                problem = "inventory"
            elif unclassified and tag == "HEAD":
                # A released application keeps working: the demo refuses the operations it does not know.
                problem = "unclassified_operations"
    if not problem:
        results = {}
        checks = _checks(level, site, reports, variant)
        for name, (code, elapsed) in _check_results(level, checks, command):
            results[name] = {"exit": code, "seconds": elapsed}
            if code:
                problem = problem or name
        if level == "generator":
            again = temp / f"site-{variant}-again"
            code, elapsed = command(*building, "--output", again)
            same = not code and _same_files(site, again)
            results["rebuild"] = {"exit": code, "seconds": elapsed, "identical": same}
            problem = problem or (None if same else "rebuild")
        _write(reports / f"{variant}-checks.json", {"schema": 1, "checks": results})
    result = {"schema": 1, "variant": variant, "level": level, "tag": tag, "failure": problem, "digest": digest,
              "unclassified": unclassified, "seconds": round(perf_counter() - started, 3)}
    for key in ("commit", "generator_commit", "failed_phase", "map_error", "map_cache", "map_input", "pbf_bytes",
                "map_input_definition", "map_cache_key", "map_workspace", "map_input_cache", "map_network"):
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
    parser.add_argument("--level", choices=("smoke", "map", "generator", "update", "pages"), required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--candidate")
    parser.add_argument("--map-key", action="store_true")
    args = parser.parse_args()
    validate(args.tag, args.level)
    if args.map_key:
        if args.level in ("smoke", "update"):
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
        pin = result["map_input_definition"] or {}
        print(f"Road input `{pin.get('region') or 'unknown'}` `{pin.get('edition') or 'unknown'}` "
              f"sha256 `{(pin.get('sha256') or 'unknown')[:16]}` · cache key `{(result['map_cache_key'] or 'none')[:16]}` · "
              f"network `{result['map_network']}`  ", file=summary)
        print(f"Road workspace `{result['map_workspace'] or 'none'}` · input cache `{result['map_input_cache'] or 'none'}`",
              file=summary)
        if result["unclassified"]:
            print("\nOperations missing from operations.json, refused by the demo: "
                  + ", ".join(f"`{name}`" for name in result["unclassified"]), file=summary)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"cache={result['map_cache']}", file=output)
        print(f"digest={result['digest'] or ''}", file=output)
    return int(bool(result["failure"]))


if __name__ == "__main__":
    raise SystemExit(main())
