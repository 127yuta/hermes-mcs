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
import re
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
HOTSPOT_DAYS = 30
HOTSPOT_MIN_LINES = 1000
# The Makefile is the single source of the lint lanes and the pinned ruff
# version; both are read from it at runtime so the baseline lints exactly what
# `make lint` lints. A format change makes the parse fail loudly instead of
# drifting silently. uv is probed in offline mode first (a cold cache fails
# the probe fast instead of reaching the network) with a ruff on PATH as the
# fallback, whose version is reported alongside the result.
def _makefile():
    return (ROOT / "Makefile").read_text(encoding="utf-8")


def lint_paths():
    match = re.search(r"^LINT_PATHS\s*=(.+)$", _makefile(), re.MULTILINE)
    if not match:
        raise RuntimeError("the Makefile no longer defines LINT_PATHS on one line")
    return match.group(1).split()


def pinned_ruff():
    match = re.search(r"^RUFF\s*=.*ruff==([0-9.]+)", _makefile(), re.MULTILINE)
    if not match:
        raise RuntimeError("the Makefile no longer pins the ruff version in its RUFF lane")
    return match.group(1)


def unused_candidates(observe=None):
    found = find_unused_code.scan(observe=observe)
    unreferenced = [c for c in found if not c["test_references"]]
    test_only = [c for c in found if c["test_references"]]
    return {"total": len(found), "unreferenced": len(unreferenced), "test_only": len(test_only)}


def _test_files():
    # The index still lists a file deleted in the working tree but not yet staged;
    # the after-cleanup measurement must not crash on it.
    return [p for p in find_unused_code.working_tree_files(*TEST_ROOTS)
            if p.suffix == ".py" and p.is_file()]


def _mark_name(deco):
    node = deco.func if isinstance(deco, ast.Call) else deco
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    parts.reverse()
    return ".".join(parts)


class TestInventory:
    """Static counts of the test suite: items, files and skip/xfail markers.

    Test items are counted by name in the AST (parametrized cases count once);
    the number is a stable baseline for comparisons, not a pytest collection.
    """
    __test__ = False

    def __init__(self):
        self.seen = set()
        self.items = self.unreadable = self.importorskip = self.module_marked = 0
        self.markers = {"skip": 0, "skipif": 0, "xfail": 0}
        self.runtime = {"skip": 0, "xfail": 0}

    def add(self, path, tree):
        self.seen.add(path)
        if tree is None:
            self.unreadable += 1
            return
        markers, runtime = self.markers, self.runtime
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark"
                                                    for t in stmt.targets):
                names = {_mark_name(d) for d in ast.walk(stmt.value)
                         if isinstance(d, (ast.Attribute, ast.Call, ast.Name))}
                if any(name.rsplit(".", 1)[-1] in markers for name in names):
                    self.module_marked += 1
        for node in find_unused_code.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                self.items += 1
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for deco in node.decorator_list:
                    name = _mark_name(deco)
                    leaf = name.rsplit(".", 1)[-1]
                    if leaf in markers and ("pytest" in name or name.startswith("mark")):
                        markers[leaf] += 1
            if isinstance(node, ast.Call):
                func = node.func
                leaf = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                # pytest.mark.skip()/xfail() calls — decorator and pytestmark forms — are
                # marker declarations counted above, not runtime guards; without the chain
                # check, ast.walk would count them in both tallies.
                chain = func
                marked = False
                while isinstance(chain, ast.Attribute):
                    if chain.attr == "mark":
                        marked = True
                        break
                    chain = chain.value
                if leaf in runtime and isinstance(func, ast.Attribute) and not marked:
                    runtime[leaf] += 1
                if leaf == "importorskip" and isinstance(func, ast.Attribute):
                    self.importorskip += 1

    def report(self, files):
        for path in files:
            if path not in self.seen:
                self.add(path, _parse(path))
        return {"files": sum(1 for p in files if p.name.startswith("test_")), "items": self.items,
                "unreadable": self.unreadable,
                # decorator marks declare a permanently or conditionally skipped test — the
                # maintenance procedure's target; pytest.skip()/xfail() calls inside a test
                # body are runtime guards and are reported apart. Module-level skips — a
                # pytestmark assignment mentioning a skip/xfail mark and pytest.importorskip —
                # skip the file as a whole, so they count toward the permanent-skip review.
                "skip_marks": self.markers["skip"], "skipif_marks": self.markers["skipif"], "xfail_marks": self.markers["xfail"],
                "module_marked_files": self.module_marked, "importorskip_calls": self.importorskip,
                "runtime_skip_calls": self.runtime["skip"], "runtime_xfail_calls": self.runtime["xfail"]}


def _parse(path):
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        return None


def test_inventory(files=None, inventory=None):
    """Counts for ``files``; an ``inventory`` already filled by the unused-code scan is not parsed again."""
    if files is None:
        files = _test_files()
    with find_unused_code.gc_paused():
        return (inventory or TestInventory()).report(files)


def durations(top, test_files=None):
    path = ROOT / DURATIONS_FILE
    if not path.is_file():
        return {"recorded": False}
    data = json.loads(path.read_text(encoding="utf-8"))
    files = data.get("files", {})
    ranking = sorted(files.items(), key=lambda kv: kv[1], reverse=True)
    report = {"recorded": True,
              "source": str(DURATIONS_FILE),
              "files": len(files),
              "total_seconds": round(sum(files.values()), 1),
              "top": [{"file": name, "seconds": secs} for name, secs in ranking[:top]]}
    # Files absent from the record carry no measured time, so the total runs low;
    # the count tells how much of the suite the total actually covers.
    if test_files is not None:
        try:
            rel = [p.relative_to(ROOT).as_posix() for p in test_files if p.name.startswith("test_")]
            report["unrecorded_files"] = sum(1 for name in rel if name not in files)
        except ValueError:
            pass
    return report


def largest_files(top, rel_paths=None):
    if rel_paths is None:
        rel_paths = [p.relative_to(ROOT).as_posix()
                     for p in find_unused_code.working_tree_files(*PRODUCTION)]
    sizes = []
    for rel in rel_paths:
        if not rel.endswith(".py"):
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        try:
            # splitlines counts the way wc -l does for newline-terminated files —
            # count("\n")+1 would report one phantom line on every one of them
            sizes.append((rel, len(path.read_text(encoding="utf-8").splitlines())))
        except UnicodeDecodeError:
            continue
    sizes.sort(key=lambda kv: kv[1], reverse=True)
    return [{"file": rel, "lines": lines} for rel, lines in sizes[:top]]


def test_hotspots(top, files=None, log=None):
    """Large test files many hands edit: lines x authors x commits of the last 30 days.

    The order in which splitting a file pays off, for files of HOTSPOT_MIN_LINES or more.
    Authors are git author names, so one agent may appear under several names. A shallow
    or missing history gives fewer commits, never an error."""
    if files is None:
        files = _test_files()
    if log is None:
        try:
            run = subprocess.run(["git", "log", f"--since={HOTSPOT_DAYS} days ago", "--no-merges", "--no-renames",
                                  "--format=%x00%an", "--name-only", "--", *TEST_ROOTS],
                                 cwd=ROOT, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            return {"recorded": False}
        if run.returncode:
            return {"recorded": False}
        log = run.stdout
    commits, authors, author = {}, {}, None
    for line in log.splitlines():
        if line.startswith("\0"):
            author = line[1:]
        elif line:
            commits[line] = commits.get(line, 0) + 1
            authors.setdefault(line, set()).add(author)
    rows = []
    for path in files:
        if not path.name.startswith("test_"):
            continue   # fixtures and helpers hold no tests to split
        rel = path.relative_to(ROOT).as_posix()
        try:
            lines = len(path.read_text(encoding="utf-8").splitlines())
        except UnicodeDecodeError:
            continue
        if lines >= HOTSPOT_MIN_LINES:
            hands, count = len(authors.get(rel, ())), commits.get(rel, 0)
            rows.append({"file": rel, "lines": lines, "authors": hands, "commits": count,
                         "score": lines * hands * count})
    rows.sort(key=lambda row: (-row["score"], -row["lines"], row["file"]))
    return {"recorded": True, "days": HOTSPOT_DAYS, "min_lines": HOTSPOT_MIN_LINES,
            "large_files": len(rows), "top": rows[:top]}


def _run(cmd, timeout):
    try:
        run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        tail = (run.stdout + run.stderr).strip().splitlines()
        return {"result": "pass" if run.returncode == 0 else "fail",
                "detail": tail[-1][:300] if tail else ""}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"result": "not-run", "detail": str(exc)[:200]}


def checks():
    def probe(cmd):
        try:
            run = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
            return run.returncode == 0, (run.stdout or run.stderr).strip().splitlines()[0][:100]
        except (OSError, subprocess.TimeoutExpired, IndexError):
            return False, ""

    def ruff():
        try:
            paths, pin = lint_paths(), pinned_ruff()
        except RuntimeError as error:
            return {"result": "not-run", "detail": str(error)}
        candidates = []
        if shutil.which("uv"):
            prefix = ["uv", "run", "--no-project", "--offline", "--with", f"ruff=={pin}", "ruff"]
            candidates.append((prefix, "uv offline"))
        exe = shutil.which("ruff")
        if exe:
            candidates.append(([exe], "PATH"))
        for prefix, source in candidates:
            ok, version = probe([*prefix, "--version"])
            if not ok:
                continue
            result = _run([*prefix, "check", *paths], 300)
            result["version"] = f"{version} ({source})"
            return result
        return {"result": "not-run", "detail": "ruff is neither on PATH nor available through uv offline"}

    def gates():
        return _run([sys.executable, "ci/gates.py"], 600)

    def mine_gates():
        return _run([sys.executable, "ci/mine_gates.py", "--check"], 300)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda fn: fn(), (ruff, gates, mine_gates)))
    return {"ruff": results[0], "gates": results[1], "mine_gates": results[2]}


def collect(top, with_checks):
    with ThreadPoolExecutor(max_workers=1) as pool:
        # The lanes are separate processes; start them first so the scan runs while they do.
        lanes = pool.submit(checks) if with_checks else None
        report = _static_report(top)
        if lanes:
            report["checks"] = lanes.result()
    return report


def _static_report(top):
    files = _test_files()
    wanted, inventory = set(files), TestInventory()

    def observe(path, tree):
        if path in wanted:
            inventory.add(path, tree)

    report = {"unused_candidates": unused_candidates(observe),
              "tests": test_inventory(files, inventory),
              "durations": durations(top, files),
              "largest_files": largest_files(top),
              "test_hotspots": test_hotspots(top, files)}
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
    print(f"  module-level: pytestmark files {tests['module_marked_files']}, importorskip {tests['importorskip_calls']}")
    print(f"  runtime guards: pytest.skip {tests['runtime_skip_calls']}, pytest.xfail {tests['runtime_xfail_calls']}")
    dur = report["durations"]
    if dur["recorded"]:
        unrecorded = f", unrecorded test files {dur['unrecorded_files']}" if "unrecorded_files" in dur else ""
        print(f"recorded durations ({dur['source']}, per-file): files {dur['files']}, "
              f"total {dur['total_seconds']}s{unrecorded}")
        for entry in dur["top"]:
            print(f"  {entry['seconds']:>8.1f}s  {entry['file']}")
    else:
        print(f"recorded durations: {DURATIONS_FILE} missing")
    print("largest production files:")
    for entry in report["largest_files"]:
        print(f"  {entry['lines']:>7}  {entry['file']}")
    hot = report["test_hotspots"]
    if hot["recorded"]:
        print(f"test files of {hot['min_lines']}+ lines: {hot['large_files']}, by lines x authors x commits "
              f"over {hot['days']} days:")
        for entry in hot["top"]:
            print(f"  {entry['score']:>9}  {entry['lines']} x {entry['authors']} x {entry['commits']}  {entry['file']}")
    else:
        print("test file hotspots: no git history")
    for name, lane in report.get("checks", {}).items():
        version = f" [{lane['version']}]" if lane.get("version") else ""
        print(f"{name}: {lane['result']}{version}"
              + (f"  ({lane['detail']})" if lane["detail"] and lane["result"] != "pass" else ""))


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
