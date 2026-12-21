#!/usr/bin/env python3
"""Print the baseline numbers of the version-start maintenance, for before/after comparison.

One command prints every number the maintenance procedure compares before and
after the cleanup: removal candidates, test inventory, largest files and the
lint/gate results. Everything is derived from the working tree and recorded
artifacts only — the command never touches the network, a live database or
real data, and never runs pytest (test counts are static AST counts and the
durations come from the recorded ci/pytest_durations.linux.json).
"""
from __future__ import annotations

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import find_unused_code  # noqa: E402

PRODUCTION = find_unused_code.PRODUCTION
TEST_ROOTS = ("tests", "integration")
DURATIONS_FILE = Path("ci/pytest_durations.linux.json")
# Mirror the Makefile lint lanes without fetching anything: prefer a ruff
# already on PATH, then uv in offline mode (a cold cache reports not-run
# instead of reaching the network).
LINT_PATHS = ["mcs/", "tests/", "hermes_plugin/", "adapters/", "lineworks_adapter/",
              "mcs_standalone/", "integration/", "ci/", "scripts/", "deployment/", "conftest.py"]


def unused_candidates():
    found = find_unused_code.scan()
    unreferenced = [c for c in found if not c["test_references"]]
    test_only = [c for c in found if c["test_references"]]
    return {"total": len(found), "unreferenced": len(unreferenced), "test_only": len(test_only)}


def _test_files():
    out = subprocess.run(["git", "ls-files", "-z", *TEST_ROOTS], cwd=ROOT, check=True,
                         capture_output=True).stdout
    return [ROOT / p for p in out.decode().split("\0") if p.endswith(".py")]


def test_inventory(files=None):
    """Static counts of the test suite: items, files and skip/xfail markers.

    Test items are counted by name in the AST (parametrized cases count once);
    the number is a stable baseline for comparisons, not a pytest collection.
    """
    if files is None:
        files = _test_files()
    items = 0
    unreadable = 0
    markers = {"skip": 0, "skipif": 0, "xfail": 0}

    def mark_name(deco):
        node = deco.func if isinstance(deco, ast.Call) else deco
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
        parts.reverse()
        return ".".join(parts)

    runtime = {"skip": 0, "xfail": 0}
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            unreadable += 1
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                items += 1
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for deco in node.decorator_list:
                    name = mark_name(deco)
                    leaf = name.rsplit(".", 1)[-1]
                    if leaf in markers and ("pytest" in name or name.startswith("mark")):
                        markers[leaf] += 1
            if isinstance(node, ast.Call):
                func = node.func
                leaf = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if leaf in runtime and isinstance(func, ast.Attribute):
                    runtime[leaf] += 1
    return {"files": sum(1 for p in files if p.name.startswith("test_")), "items": items,
            "unreadable": unreadable,
            # decorator marks declare a permanently or conditionally skipped test — the
            # maintenance procedure's target; pytest.skip()/xfail() calls inside a test
            # body are runtime guards and are reported apart.
            "skip_marks": markers["skip"], "skipif_marks": markers["skipif"], "xfail_marks": markers["xfail"],
            "runtime_skip_calls": runtime["skip"], "runtime_xfail_calls": runtime["xfail"]}


def durations(top):
    path = ROOT / DURATIONS_FILE
    if not path.is_file():
        return {"recorded": False}
    data = json.loads(path.read_text(encoding="utf-8"))
    files = data.get("files", {})
    ranking = sorted(files.items(), key=lambda kv: kv[1], reverse=True)
    return {"recorded": True,
            "source": str(DURATIONS_FILE),
            "files": len(files),
            "total_seconds": round(sum(files.values()), 1),
            "top": [{"file": name, "seconds": secs} for name, secs in ranking[:top]]}


def largest_files(top, rel_paths=None):
    if rel_paths is None:
        out = subprocess.run(["git", "ls-files", "-z", *PRODUCTION], cwd=ROOT, check=True,
                             capture_output=True).stdout
        rel_paths = out.decode().split("\0")
    sizes = []
    for rel in rel_paths:
        if not rel.endswith(".py"):
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        try:
            sizes.append((rel, path.read_text(encoding="utf-8").count("\n") + 1))
        except UnicodeDecodeError:
            continue
    sizes.sort(key=lambda kv: kv[1], reverse=True)
    return [{"file": rel, "lines": lines} for rel, lines in sizes[:top]]


def _run(cmd, timeout):
    try:
        run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        tail = (run.stdout + run.stderr).strip().splitlines()
        return {"result": "pass" if run.returncode == 0 else "fail",
                "detail": tail[-1][:300] if tail else ""}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"result": "not-run", "detail": str(exc)[:200]}


def checks():
    def ruff():
        exe = shutil.which("ruff")
        cmd = [exe, "check", *LINT_PATHS] if exe else None
        if cmd is None and shutil.which("uv"):
            cmd = ["uv", "run", "--no-project", "--offline", "--with", "ruff==0.17.6",
                   "ruff", "check", *LINT_PATHS]
        if cmd is None:
            return {"result": "not-run", "detail": "ruff is neither on PATH nor available through uv"}
        return _run(cmd, 300)

    def gates():
        return _run([sys.executable, "ci/gates.py"], 600)

    def mine_gates():
        return _run([sys.executable, "ci/mine_gates.py", "--check"], 300)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda fn: fn(), (ruff, gates, mine_gates)))
    return {"ruff": results[0], "gates": results[1], "mine_gates": results[2]}


def collect(top, with_checks):
    report = {"unused_candidates": unused_candidates(),
              "tests": test_inventory(),
              "durations": durations(top),
              "largest_files": largest_files(top)}
    if with_checks:
        report["checks"] = checks()
    return report


def print_text(report):
    unused = report["unused_candidates"]
    print("unused candidates (find_unused_code.py):")
    print(f"  total {unused['total']}  (unreferenced {unused['unreferenced']}, test-only {unused['test_only']})")
    print("  note: candidates can include dynamically-reached names; confirm each removal by eye")
    tests = report["tests"]
    print("tests (static AST count; parametrized cases count once):")
    print(f"  files {tests['files']}, items {tests['items']}"
          + (f", unreadable {tests['unreadable']}" if tests["unreadable"] else ""))
    print(f"  decorator marks: skip {tests['skip_marks']}, skipif {tests['skipif_marks']}, xfail {tests['xfail_marks']}")
    print(f"  runtime guards: pytest.skip {tests['runtime_skip_calls']}, pytest.xfail {tests['runtime_xfail_calls']}")
    dur = report["durations"]
    if dur["recorded"]:
        print(f"recorded durations ({dur['source']}): files {dur['files']}, total {dur['total_seconds']}s")
        for entry in dur["top"]:
            print(f"  {entry['seconds']:>8.1f}s  {entry['file']}")
    else:
        print(f"recorded durations: {DURATIONS_FILE} missing")
    print("largest production files:")
    for entry in report["largest_files"]:
        print(f"  {entry['lines']:>7}  {entry['file']}")
    for name, lane in report.get("checks", {}).items():
        print(f"{name}: {lane['result']}" + (f"  ({lane['detail']})" if lane["detail"] and lane["result"] != "pass" else ""))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--top", type=int, default=20, help="entries in the duration/file rankings (default 20)")
    parser.add_argument("--without-checks", action="store_true",
                        help="skip the ruff/gates/mine_gates lanes (they take about a minute)")
    args = parser.parse_args(argv)
    report = collect(args.top, not args.without_checks)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_text(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
