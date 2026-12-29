"""CI shards select every test once, complete failures, and own their children."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "ci/run_pytest_groups.py"
# A pytest-linux CI job sets these for the suite itself; the nested runners
# below must start from the local defaults.
ENV = {key: value for key, value in os.environ.items()
       if key not in ("MCS_CI_SKIP_PERF", "MCS_CI_TEST_SCOPE", "MCS_TEST_SHARDS")}


@pytest.fixture(autouse=True)
def _isolate_docs_scope(monkeypatch):
    monkeypatch.delenv("MCS_CI_TEST_SCOPE", raising=False)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


groups = _load("ci_pytest_groups", SOURCE)
shards = _load("ci_pytest_shards", ROOT / "ci/pytest_shards.py")
durations_tool = _load("ci_update_pytest_durations", ROOT / "ci/update_pytest_durations.py")


# Closed set of tests/ops files admitted to LINUX_ONLY_ON_PR. Each one was
# audited to be a portable duplicate of Linux coverage: no launchd/service,
# shell dialect, real macOS binary, flock or process-group assertion.
OPS_LINUX_ONLY_ON_PR = frozenset({
    "tests/ops/test_c1_cli.py",
    "tests/ops/test_cloud_cli.py",
    "tests/ops/test_cloud_cli_local_rebuild_budget.py",
    "tests/ops/test_cloud_doctor.py",
    "tests/ops/test_cloud_observation.py",
    "tests/ops/test_extraction_audit_refstats.py",
    "tests/ops/test_job_diagnostics.py",
    "tests/ops/test_job_retry_cli.py",
    "tests/ops/test_mcs_compliance.py",
    "tests/ops/test_mcs_features.py",
    "tests/ops/test_mcs_operations.py",
    "tests/ops/test_notification_retire.py",
    "tests/ops/test_ocr_failure_ack.py",
    "tests/ops/test_operational_progress.py",
    "tests/ops/test_ops_packet5_regressions.py",
    "tests/ops/test_patient_context_observation.py",
    "tests/ops/test_pipeline_doctor.py",
    "tests/ops/test_release_auto_wiring.py",
    "tests/ops/test_release_origin_tick.py",
    "tests/ops/test_signal_pharmacist_inquiry.py",
})
# The conservative detector below cannot tell why a hard-coded executable or
# process primitive appears. Admit only these audited uses, with the reason.
PORTABLE_OS_ASSUMPTIONS = {
    "tests/meta/test_release_publish.py": "uses /usr/bin/git as a portable VCS binary; no assertion depends on the OS",
    "tests/ops/test_mcs_operations.py": "writes an empty shell file as a presence marker but never executes it",
}
PORTABLE_INFRASTRUCTURE_ASSUMPTIONS = {
    "tests/conftest.py": "the cross-platform process guard mentions launchctl and process primitives to block them safely",
}


def _test_files(targets):
    return sorted(str(path.relative_to(ROOT)) for target in targets
                  for path in (ROOT / target).rglob("*.py")
                  if path.name.startswith("test_") or path.name.endswith("_test.py"))


# ---------- the partition ----------

@pytest.mark.parametrize("lane", sorted(groups.LANES))
def test_every_lane_file_has_exactly_one_owner_per_chunk(lane):
    targets = groups.LANES[lane]
    # Directory discovery keeps root collect_ignore_glob active for Hermes tests.
    assert all((ROOT / target).is_dir() for target in targets)
    files = _test_files(targets)
    table, split = shards.load_durations(ROOT / f"ci/pytest_durations.{lane}.json")
    for count in (1, 2, 3, 6, 8, 14, len(files) + 3):
        owners, _ = shards.plan(files, count, table, split)
        assert sorted(owners) == files
        assert all(len(chunks) == 1 for name, chunks in owners.items() if name not in split)
        used = {shard for chunks in owners.values() for shard in chunks}
        assert used <= set(range(count)) and len(used) >= min(count, len(files))


def test_lanes_run_the_ci_targets():
    assert groups.LANES == {"linux": ("tests", "integration"), "macos": ("tests/meta", "tests/ops")}
    assert groups.REQUIRED_TESTS == {"macos": (
        "tests/extract/test_attachment_ocr.py::test_actual_sandbox_boots_python_through_alias_and_confines_source_and_cache",
        "tests/extract/test_bugsweep_ocr_sandbox_profile.py::test_sandbox_reads_synthetic_file_under_non_ascii_hub",
    )}


def _platform_sensitive(source):
    """Conservative check for OS branches and conditional skips in Linux-only PR tests."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(alias.name == "platform" for alias in node.names):
            return True
        if isinstance(node, ast.ImportFrom):
            if node.module == "platform" or any(alias.name in {"platform", "uname", "skip", "skipif", "importorskip"}
                                                for alias in node.names):
                return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            lowered = node.value.casefold()
            if lowered == "darwin" or any(token in lowered for token in
                                          ("/bin/sh", "/usr/bin/", "launchctl", "plutil", "openssl")):
                return True
        if isinstance(node, ast.Attribute):
            if (node.attr in {"platform", "uname", "skipif", "importorskip",
                              "flock", "kill", "killpg", "fork", "execv", "execve", "waitpid"}
                    or isinstance(node.value, ast.Name) and node.value.id == "platform"
                    or isinstance(node.value, ast.Name) and node.value.id == "os" and node.attr == "name"
                    or node.attr == "skip" and getattr(node.value, "attr", "") == "mark"):
                return True
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name in {"skip", "skipif", "importorskip"}:
                return True
    return False


def _platform_sensitive_files(root, names):
    paths = {Path(name) for name in names}
    configs = {parent / "conftest.py" for path in paths for parent in path.parents}
    return {str(path) for path in paths | configs if (root / path).is_file()
            and _platform_sensitive((root / path).read_text())}


def test_pr_exclusions_are_portable_checks_covered_by_linux():
    linux = set(_test_files(groups.LANES["linux"]))
    macos = set(_test_files(groups.LANES["macos"]))
    assert groups.LINUX_ONLY_ON_PR and set(groups.LINUX_ONLY_ON_PR) <= linux & macos
    assert all(name.startswith(("tests/meta/", "tests/ops/")) for name in groups.LINUX_ONLY_ON_PR)
    ops = {name for name in groups.LINUX_ONLY_ON_PR if name.startswith("tests/ops/")}
    assert ops == OPS_LINUX_ONLY_ON_PR
    flagged = _platform_sensitive_files(ROOT, groups.LINUX_ONLY_ON_PR)
    assert flagged <= set(PORTABLE_OS_ASSUMPTIONS) | set(PORTABLE_INFRASTRUCTURE_ASSUMPTIONS)
    assert set(PORTABLE_OS_ASSUMPTIONS) <= set(groups.LINUX_ONLY_ON_PR)
    assert all(PORTABLE_OS_ASSUMPTIONS.values())
    assert all(PORTABLE_INFRASTRUCTURE_ASSUMPTIONS.values())


@pytest.mark.parametrize("source", [
    "sys.platform", "platform.machine()", "os.uname()", "os.name", "system() == 'Darwin'",
    "from platform import system as current", "from pytest import importorskip as optional",
    "pytest.mark.skip", "pytest.skip('unavailable')", "skipif(condition)", "pytest.importorskip('module')",
    "'/usr/bin/git'", "'/bin/sh'", "'openssl verify'", "os.kill(1, 0)", "fcntl.flock(fd, 0)",
    "os.execv('x', [])",
])
def test_platform_guard_detects_os_checks_and_skips(source):
    assert _platform_sensitive(source)


def test_platform_guard_includes_ancestor_conftests_but_not_marker_names_or_comments(tmp_path):
    name = "tests/meta/test_repo.py"
    (tmp_path / name).parent.mkdir(parents=True)
    (tmp_path / name).write_text("markers = {'skipif', 'skip'}  # pytest.skip()\nexc = pytest.skip.Exception\n")
    assert not _platform_sensitive_files(tmp_path, [name])
    configs = {"conftest.py", "tests/conftest.py", "tests/meta/conftest.py"}
    for path in configs:
        (tmp_path / path).write_text("if sys.platform == 'darwin': pass\n")
    assert _platform_sensitive_files(tmp_path, [name]) == configs


@pytest.mark.parametrize("lane", ["linux", "macos"])
def test_durations_tables_are_readable_and_name_repository_files(lane):
    path = ROOT / f"ci/pytest_durations.{lane}.json"
    data = json.loads(path.read_text())
    assert set(data) == {"files", "split"}
    table, split = shards.load_durations(path)
    assert table and any(table.values())
    assert len(table) == len(data["files"]) and split == set(data["split"])
    assert all(not name.startswith(("/", "..")) for name in table)
    assert all((ROOT / name).is_file() for name in split)


def test_plan_is_deterministic_and_balances_recorded_seconds():
    table = {"a.py": 4.0, "b.py": 3.0, "c.py": 3.0, "d.py": 2.0}
    owners, info = shards.plan(list(table), 2, table)
    assert shards.plan(list(reversed(table)), 2, table) == (owners, info)
    assert info["unit"] == "seconds" and info["planned"] == [6.0, 6.0]
    assert owners == {"a.py": [0], "b.py": [1], "c.py": [1], "d.py": [0]}
    assert info["heaviest"] == {"file": "a.py", "weight": 4.0, "chunks": 1}


def test_unknown_files_weigh_the_median_and_an_empty_table_weighs_files_the_same():
    files = ["known.py", "slow.py", "new.py"]
    _, info = shards.plan(files, 1, {"known.py": 1.0, "slow.py": 9.0, "gone.py": 2.0})
    assert info["planned"] == [1.0 + 9.0 + 2.0]
    _, info = shards.plan(files, 1, {})
    assert info["unit"] == "files" and info["planned"] == [3.0]


def test_split_file_spreads_adjacent_expensive_parameters_across_shards():
    owners, info = shards.plan(["big.py", "small.py"], 3, {"big.py": 30.0, "small.py": 1.0}, {"big.py"})
    assert info["heaviest"]["chunks"] == 3 and sorted(owners["big.py"]) == [0, 1, 2]
    nodeids = [f"big.py::t{i:02d}" for i in range(12)]
    parts = [shards.share(nodeids, owners["big.py"], shard) for shard in range(3)]
    assert parts == [shards.share(nodeids[::-1], owners["big.py"], shard) for shard in range(3)]
    assert sorted(nodeid for part in parts for nodeid in part) == nodeids
    # neighbours in the sorted order never share a shard
    owner = {nodeid: shard for shard, part in enumerate(parts) for nodeid in part}
    assert all(owner[left] != owner[right] for left, right in zip(nodeids, nodeids[1:]))
    # with fewer tests than chunks, some shards simply get none
    assert sum(len(shards.share(nodeids[:2], owners["big.py"], shard)) for shard in range(3)) == 2


def test_zero_second_files_still_spread_over_every_shard():
    # Fast files are recorded as 0.0 s, and a 0.0 median weighs unknown files 0.0 too.
    files = [f"f{i}.py" for i in range(10)]
    for table in (dict.fromkeys(files, 0.0), {"f0.py": 0.0, "f1.py": 0.0}):
        owners, info = shards.plan(files, 4, table)
        assert info["unit"] == "seconds" and all(load > 0 for load in info["planned"])
        assert {shard for chunks in owners.values() for shard in chunks} == {0, 1, 2, 3}


def test_non_finite_or_huge_durations_are_dropped_and_split_still_plans(tmp_path):
    path = tmp_path / "durations.json"
    path.write_text('{"files": {"inf.py": 1e999, "nan.py": NaN, "huge.py": 1' + "0" * 400
                    + ', "ok.py": 2.5}, "split": ["inf.py"]}')
    table, split = shards.load_durations(path)
    assert table == {"ok.py": 2.5} and split == {"inf.py"}
    owners, _ = shards.plan(["inf.py", "nan.py", "huge.py", "ok.py"], 3, table, split)
    assert sorted(owners) == ["huge.py", "inf.py", "nan.py", "ok.py"]


@pytest.mark.parametrize("spec", ["", "1", "0/2", "3/2", "a/b", "1/0", "-1/2", "1/2/3"])
def test_invalid_shard_specs_are_rejected(spec):
    with pytest.raises(ValueError):
        shards.parse_spec(spec)


@pytest.mark.parametrize("text", [None, "{", "[]", '{"files": [], "split": {}}',
                                  '{"files": {"a.py": "slow", "b.py": -1, "c.py": true}}',
                                  '{"files": {"a.py": 1e999, "b.py": NaN, "c.py": -Infinity}}'])
def test_unreadable_durations_count_as_an_empty_table(tmp_path, text):
    path = tmp_path / "durations.json"
    if text is not None:
        path.write_text(text)
    assert shards.load_durations(path) == ({}, set())


def test_reports_account_for_every_test_of_every_planned_file():
    nodeids = [f"f{i % 4}.py::t{i}" for i in range(20)]
    table = {"f0.py": 1.0, "f1.py": 9.0, "f2.py": 1.0, "f3.py": 1.0}
    reports = _reports(nodeids, 3, table, {"f1.py"})
    assert sum(report["selected"] for report in reports.values()) == 20
    assert len({report["plan_digest"] for report in reports.values()}) == 1
    assert sum(report["files"]["f1.py"]["selected"] > 0 for report in reports.values()) == 3
    assert groups.union_problems(reports, 3) == []


# ---------- the root conftest option ----------

def _nested(tmp_path, *args):
    shutil.copy(ROOT / "conftest.py", tmp_path / "conftest.py")
    (tmp_path / "ci").mkdir(exist_ok=True)
    shutil.copy(ROOT / "ci/pytest_shards.py", tmp_path / "ci/pytest_shards.py")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    return subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=",
                           "--rootdir", str(tmp_path), *args],
                          cwd=tmp_path, capture_output=True, text=True, timeout=120)


def _synthetic_tests(tmp_path, files):
    (tmp_path / "tests").mkdir()
    for index in range(files):
        (tmp_path / f"tests/test_f{index}.py").write_text(
            "import pytest\n\n@pytest.mark.parametrize('n', range(3))\ndef test_case(n):\n    pass\n")
    (tmp_path / "tests/test_skipped_module.py").write_text(
        "import pytest\npytest.skip('synthetic module skip', allow_module_level=True)\n")


def test_only_a_passing_explicit_call_counts_as_evidence(tmp_path):
    (tmp_path / "test_native.py").write_text(
        "import pytest\n"
        "def test_pass(): pass\n"
        "def test_skip(): pytest.skip('runtime unavailable')\n"
        "@pytest.mark.skip(reason='not on this platform')\ndef test_absent(): pass\n"
        "@pytest.mark.xfail\ndef test_xpass(): pass\n")
    nodes = [f"test_native.py::test_{name}" for name in ("pass", "skip", "absent", "xpass")]
    report = tmp_path / "report.json"
    result = _nested(tmp_path, *nodes, "--mcs-shard=1/1", f"--mcs-shard-report={report}")
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(report.read_text())
    assert data["ran"] == len(nodes)
    assert data["passed_explicit"] == [nodes[0]]
    assert groups.union_problems({1: data}, 1, nodes)
    assert not groups.union_problems({1: data}, 1, [nodes[0]])


def _shard_runs(tmp_path, count, *args):
    """Yield each result before a later shard can write to the same import log."""
    for index in range(1, count + 1):
        report, xml = tmp_path / f"r{index}.json", tmp_path / f"s{index}.xml"
        result = _nested(tmp_path, "tests", f"--mcs-shard={index}/{count}", f"--mcs-shard-report={report}",
                         "-o", "junit_family=xunit1", f"--junitxml={xml}", *args)
        data = json.loads(report.read_text()) if report.exists() else None
        cases = [(c.get("file"), c.get("name")) for c in ET.parse(xml).getroot().iter("testcase")]
        yield result, data, cases


@pytest.mark.parametrize("count", [2, 7])
def test_conftest_shards_run_each_test_once(tmp_path, count):
    _synthetic_tests(tmp_path, 4)
    seen, reports = [], {}
    for index, (result, data, cases) in enumerate(_shard_runs(tmp_path, count), 1):
        reports[index] = data
        assert data["finished"] and data["ran"] == data["selected"]
        # Both the owner and its independent collector see the skipped module.
        assert data["collect_not_passed"] == ("tests/test_skipped_module.py" in data["files"])
        assert len(cases) == data["selected"] + data["collect_not_passed"]
        assert result.returncode == (5 if data["selected"] == 0 else 0), result.stdout + result.stderr
        seen += [case for case in cases if case[0] != "tests/test_skipped_module.py"]
    assert sorted(seen) == sorted((f"tests/test_f{i}.py", f"test_case[{n}]") for i in range(4) for n in range(3))
    assert groups.union_problems(reports, count) == []
    assert sum(not report["selected"] for report in reports.values()) == max(0, count - 4)


def test_shards_import_only_their_own_and_cross_checked_files(tmp_path):
    (tmp_path / "tests/sub").mkdir(parents=True)
    names = [f"tests/test_f{i}.py" for i in range(5)] + ["tests/sub/test_deep.py", "tests/sub/deep_test.py"]
    for name in names:
        (tmp_path / name).write_text("from pathlib import Path\n"
                                     f"with Path({str(tmp_path / 'imports.txt')!r}).open('a') as log:\n"
                                     f"    log.write({name + chr(10)!r})\ndef test_one(): pass\n")
    reports = {}
    for index, (result, data, _) in enumerate(_shard_runs(tmp_path, 3), 1):
        assert result.returncode == 0, result.stdout + result.stderr
        assert sorted((tmp_path / "imports.txt").read_text().split()) == sorted(data["files"])
        (tmp_path / "imports.txt").unlink()
        reports[index] = data
    assert sorted(name for data in reports.values() for name in data["files"]) == sorted(names * 2)
    for name in names:
        readers = {i - 1 for i, data in reports.items() if name in data["files"]}
        owner, = [i - 1 for i, data in reports.items() if data["files"].get(name, {}).get("selected")]
        assert readers == {owner, (owner + 1) % 3}
    assert groups.union_problems(reports, 3) == []


def test_collection_uses_path_patterns_and_recurses_into_directories_named_like_tests(tmp_path):
    folder = tmp_path / "tests/test_folder.py"
    folder.mkdir(parents=True)
    (folder / "case.py").write_text("def test_case(): pass\n")
    (tmp_path / "tests/test_unused.py").write_text("raise RuntimeError('not a matching file')\n")
    result, data, _ = next(_shard_runs(tmp_path, 1, "-o", "python_files=tests/test_*.py/*.py test_*.py",
                                      "--ignore=tests/test_unused.py"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(data["files"]) == ["tests/test_folder.py/case.py"]


def test_shards_share_the_tests_of_a_split_file(tmp_path):
    _synthetic_tests(tmp_path, 2)
    durations = tmp_path / "durations.json"
    durations.write_text(json.dumps({"files": {"tests/test_f0.py": 30.0, "tests/test_f1.py": 1.0,
                                               "tests/test_skipped_module.py": 0.1}, "split": ["tests/test_f0.py"]}))
    runs = _shard_runs(tmp_path, 3, f"--mcs-shard-durations={durations}")
    reports = {index: data for index, (_, data, _) in enumerate(runs, 1)}
    split = [data["files"]["tests/test_f0.py"] for data in reports.values()]
    assert [entry["total"] for entry in split] == [3, 3, 3] and [entry["selected"] for entry in split] == [1, 1, 1]
    assert groups.union_problems(reports, 3) == []


def test_a_test_named_outside_the_directories_runs_in_one_shard(tmp_path):
    # Like the macOS lane: pytest also comes across the named file's neighbours.
    _synthetic_tests(tmp_path, 3)
    (tmp_path / "other").mkdir()
    for name in ("native", "neighbour"):
        (tmp_path / f"other/test_{name}.py").write_text("def test_one(): pass\ndef test_two(): pass\n")
    node = "other/test_native.py::test_one"
    reports = {}
    for index, (result, data, _) in enumerate(_shard_runs(tmp_path, 2, node), 1):
        assert result.returncode == 0, result.stdout + result.stderr
        reports[index] = data
    assert groups.union_problems(reports, 2, [node]) == []
    assert not any("other/test_neighbour.py" in data["files"] for data in reports.values())


def test_an_import_error_fails_both_collectors_of_the_file(tmp_path):
    _synthetic_tests(tmp_path, 3)
    (tmp_path / "tests/test_broken.py").write_text("raise RuntimeError('synthetic import error')\n")
    runs = list(_shard_runs(tmp_path, 3))
    for result, data, _ in runs:
        assert result.returncode == (2 if "tests/test_broken.py" in data["files"] else 0), result.stdout
    assert sorted(result.returncode for result, _, _ in runs) == [0, 2, 2]


def test_files_that_pytest_finds_differently_from_the_plan_stop_the_shard(tmp_path):
    # The plan is made before pytest loads the conftest of a subdirectory.
    _synthetic_tests(tmp_path, 1)
    (tmp_path / "tests/sub").mkdir()
    (tmp_path / "tests/sub/test_hidden.py").write_text("def test_one(): pass\n")
    (tmp_path / "tests/sub/conftest.py").write_text("collect_ignore = ['test_hidden.py']\n")
    for result, data, _ in _shard_runs(tmp_path, 2):
        assert result.returncode == 4 and data is None
        assert "other test files than the plan has: tests/sub/test_hidden.py" in result.stderr


def test_conftest_without_the_option_collects_everything(tmp_path):
    _synthetic_tests(tmp_path, 2)
    result = _nested(tmp_path, "tests")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "6 passed, 1 skipped" in result.stdout


@pytest.mark.parametrize("args,message", [
    (["--mcs-shard=3/2"], "1 <= I <= N"),
    (["--mcs-shard=x"], "I/N"),
    (["--mcs-shard-report=r.json"], "need --mcs-shard"),
])
def test_conftest_rejects_invalid_shard_options(tmp_path, args, message):
    _synthetic_tests(tmp_path, 1)
    result = _nested(tmp_path, "tests", *args)
    assert result.returncode == 4
    assert message in result.stderr


# ---------- the runner ----------

STUB = '''import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

def publish(path, text):
    # Readers use the final name as the signal that the contents are ready.
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text)
    temporary.replace(path)

args = sys.argv[1:]
if args[0] == "--child":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    publish(Path(sys.argv[2]), str(os.getpid()))
    time.sleep(60)
    raise SystemExit(0)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci"))
import pytest_shards as shards
value = lambda prefix: next(arg.split("=", 1)[1] for arg in args if arg.startswith(prefix))
xml = Path(value("--junitxml="))
report = Path(value("--mcs-shard-report="))
index, count = map(int, value("--mcs-shard=").split("/"))
name = xml.stem
root = xml.parent
(root / (name + ".args.json")).write_text(json.dumps(args))
publish(root / (name + ".started"), json.dumps({"pid": os.getpid(), "pgid": os.getpgrp(),
                                              "parallel": os.environ.get("MCS_TEST_PARALLEL")}))
deadline = time.monotonic() + 10
# every shard this runner starts together (a slice runs only its own shards)
while len(list(root.glob("*.started"))) < int(os.environ.get("MCS_TEST_PARALLEL") or count):
    if time.monotonic() > deadline:
        raise SystemExit("the other shards never started")
    time.sleep(0.01)
if os.environ.get("SYNTHETIC_GROUP_CANCEL") or os.environ.get("SYNTHETIC_GROUP_ORPHAN"):
    subprocess.Popen([sys.executable, __file__, "--child", str(root / (name + ".child"))])
    while not (root / (name + ".child")).exists():
        if time.monotonic() > deadline:
            (root / (name + ".child-timeout")).touch()
            raise SystemExit("the synthetic child never started")
        time.sleep(0.01)
    print("synthetic child started", flush=True)
    if os.environ.get("SYNTHETIC_GROUP_CANCEL"):
        time.sleep(60)
empty = os.environ.get("SYNTHETIC_EMPTY", "")
owners = {f"f{k}.py": [k - 1] for k in range(1, count + 1) if f"shard-{k}" != empty}
mine = [] if name == empty else [f"t{index}"]
if name == os.environ.get("SYNTHETIC_DUPLICATE"):
    mine = ["t1"]
id_sum = lambda items: format(shards.id_sum(items), "064x")
own = {}
for file, assignment in owners.items():
    if index - 1 in shards.collectors(assignment, count):
        chosen = mine if index - 1 in assignment else []
        own[file] = {"owners": assignment, "total": 1, "total_sum": id_sum([f"t{assignment[0] + 1}"]),
                     "selected": len(chosen), "selected_sum": id_sum(chosen)}
data = {"index": index, "count": count, "plan_digest": shards.plan_digest(count, owners),
        "files_total": len(owners), "files": own,
        "passed_explicit": [arg for arg in args if "::" in arg] if index == 1 else [],
        "selected": len(mine),
        "collect_not_passed": 0, "unit": "files", "planned": float(len(mine)), "target": 1.0,
        "heaviest": {"file": "f.py", "weight": 1.0, "chunks": 1}, "finished": False}
report.write_text(json.dumps(data))
if name == os.environ.get("SYNTHETIC_DEAD"):
    print("synthetic last words", flush=True)
    os._exit(1)
code = 7 if name == os.environ.get("SYNTHETIC_GROUP_FAIL") else 0
if not mine:
    code = 5
time.sleep(0.1 if not code else 0)
cases = mine + (["extra"] if name == os.environ.get("SYNTHETIC_EXTRA_CASE") else [])
if name != os.environ.get("SYNTHETIC_NO_XML"):
    xml.write_text("<testsuite>" + "".join(f'<testcase file="f.py" classname="f" name="{i}"/>' for i in cases)
                   + "</testsuite>")
ran = len(mine) - (1 if name == os.environ.get("SYNTHETIC_RAN_SHORT") else 0)
data.update(finished=True, ran=ran, exitstatus=code)
report.write_text(json.dumps(data))
(root / (name + ".finished")).write_text(str(code))
print("synthetic result " + name, flush=True)
raise SystemExit(code)
'''


def _synthetic_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "ci").mkdir(parents=True)
    (repo / "scripts").mkdir()
    script = repo / "ci/run_pytest_groups.py"
    script.write_text(SOURCE.read_text())
    shutil.copy(ROOT / "ci/pytest_shards.py", repo / "ci/pytest_shards.py")
    stub = repo / "scripts/synthetic_group.py"
    stub.write_text(STUB)
    (repo / "scripts/run_tests.sh").write_text(
        "#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " + shlex.quote(str(stub)) + ' "$@"\n')
    return script, tmp_path / "reports"


def _runner(script, output, *args, timeout=30, **env):
    command = [sys.executable, str(script), "linux", *args]
    if output is not None:
        command += ["--output-dir", str(output)]
    return subprocess.run(command, env={**ENV, **env},
                          text=True, capture_output=True, timeout=timeout)


@pytest.mark.parametrize("failed,expected", [(None, 0), ("shard-1", 1), ("shard-3", 1)])
def test_every_shard_finishes_and_every_exit_is_checked(tmp_path, failed, expected):
    script, output = _synthetic_repo(tmp_path)
    result = _runner(script, output, "--shards", "3", SYNTHETIC_GROUP_FAIL=failed or "")
    assert result.returncode == expected, result.stdout + result.stderr
    assert "pytest shards: 3 (usable CPUs: " in result.stdout
    starts = []
    for index in (1, 2, 3):
        name = f"shard-{index}"
        starts.append(json.loads((output / (name + ".started")).read_text()))
        args = json.loads((output / (name + ".args.json")).read_text())
        assert args == ["tests", "integration", f"--mcs-shard={index}/3",
                        f"--mcs-shard-durations={script.parents[1].resolve() / 'ci/pytest_durations.linux.json'}",
                        f"--mcs-shard-report={output.resolve() / (name + '.report.json')}",
                        "-p", "no:cacheprovider", "-o", "junit_family=xunit1",
                        "-r", "fEs", "--durations=30", f"--junitxml={output.resolve() / (name + '.xml')}"]
        code = 7 if name == failed else 0
        assert (output / (name + ".finished")).read_text() == str(code)
        assert f"{name}: exit={code}; tests=1; planned=1.0 files; actual=" in result.stdout
        assert "synthetic result " + name in (output / (name + ".log")).read_text()
        assert (output / (name + ".xml")).is_file()
    assert len({start["pgid"] for start in starts}) == 3
    assert all(start["pid"] == start["pgid"] for start in starts)
    assert {start["parallel"] for start in starts} == {"3"}   # sizes run_tests.sh's /dev/shm check
    assert "durations: none usable in pytest_durations.linux.json, balancing by file count" in result.stdout
    assert "incomplete run" not in result.stderr


def test_elapsed_time_does_not_include_waiting_for_an_earlier_worker(monkeypatch):
    class Worker:
        def __init__(self, *states):
            self.states = iter(states)

        def poll(self):
            return next(self.states)

    clock = iter((12.0, 17.0))
    monkeypatch.setattr(groups, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda delay: None))
    workers = {"slow": Worker(None, 0), "fast": Worker(1)}
    assert list(groups._completed(workers, {"slow": 9.0, "fast": 10.0})) == [
        ("fast", 1, 2.0), ("slow", 0, 8.0)]
    assert set(workers) == {"slow", "fast"}  # cleanup still owns both process groups


@pytest.mark.parametrize("args,env,expected", [
    (["--shards", "4"], {}, 4),
    ([], {"MCS_TEST_SHARDS": "3"}, 3),
    (["--shards", "1"], {"MCS_TEST_SHARDS": "5"}, 1),
])
def test_shard_count_comes_from_the_option_then_the_environment(tmp_path, args, env, expected):
    script, output = _synthetic_repo(tmp_path)
    result = _runner(script, output, *args, **env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert {path.name for path in output.glob("*.xml")} == {f"shard-{i}.xml" for i in range(1, expected + 1)}


@pytest.mark.parametrize("value", ["0", "65", "two"])
def test_invalid_shard_counts_are_usage_errors(tmp_path, value):
    script, output = _synthetic_repo(tmp_path)
    assert _runner(script, output, "--shards", value).returncode == 2
    assert _runner(script, output, MCS_TEST_SHARDS=value).returncode == 2
    assert not output.exists()


def test_default_shard_count_uses_usable_cpus_between_two_and_eight(monkeypatch):
    for cpus, expected in ((1, 2), (3, 3), (64, 8)):
        monkeypatch.setattr(groups, "_cpu_count", lambda cpus=cpus: cpus)
        monkeypatch.delenv("MCS_TEST_SHARDS", raising=False)
        assert groups._shard_count(None, None) == expected


def test_a_shard_without_tests_passes_when_the_other_reports_cover_every_file(tmp_path):
    script, output = _synthetic_repo(tmp_path)
    result = _runner(script, output, "--shards", "3", SYNTHETIC_EMPTY="shard-3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "shard-3: exit=0; tests=0" in result.stdout


@pytest.mark.parametrize("fault,message", [
    ("SYNTHETIC_NO_XML", "shard-2: no readable junit XML"),
    ("SYNTHETIC_DEAD", "shard-2: the shard report was never completed"),
    ("SYNTHETIC_DUPLICATE", "f2.py: its shards did not select every collected test exactly once"),
    ("SYNTHETIC_RAN_SHORT", "shard-2: ran 0 of 1 selected tests"),
])
def test_a_missing_or_inconsistent_shard_fails_the_run(tmp_path, fault, message):
    script, output = _synthetic_repo(tmp_path)
    result = _runner(script, output, "--shards", "3", **{fault: "shard-2"})
    assert result.returncode == 1, result.stdout + result.stderr
    assert message in result.stderr
    if fault == "SYNTHETIC_DEAD":
        assert "shard-2: last " in result.stdout and "  synthetic last words" in result.stdout


def test_junit_count_mismatch_is_a_warning_when_every_selected_test_ran(tmp_path):
    # The finished report proves the coverage; the junit count follows pytest's writer.
    script, output = _synthetic_repo(tmp_path)
    result = _runner(script, output, "--shards", "3", SYNTHETIC_EXTRA_CASE="shard-2")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "warning: shard-2: junit has 2 testcases, expected 1 selected" in result.stderr
    assert "incomplete run" not in result.stderr


@pytest.mark.parametrize("scope", ["", "full", "macos-pr"])
def test_default_reports_use_runner_temp_outside_the_checkout(tmp_path, scope):
    script, _ = _synthetic_repo(tmp_path)
    result = subprocess.run([sys.executable, str(script), "macos", "--shards", "2"],
                            env=dict(ENV, RUNNER_TEMP=str(tmp_path), MCS_CI_TEST_SCOPE=scope),
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    output, = tmp_path.glob("mcs-pytest-macos-*")
    assert {path.name for path in output.glob("*.xml")} == {"shard-1.xml", "shard-2.xml"}
    for index in (1, 2):
        args = json.loads((output / f"shard-{index}.args.json").read_text())
        assert args[:4] == ["tests/meta", "tests/ops", *groups.REQUIRED_TESTS["macos"]]
        excluded = [arg.removeprefix("--ignore=") for arg in args if arg.startswith("--ignore=")]
        assert excluded == (list(groups.LINUX_ONLY_ON_PR) if scope == "macos-pr" else [])


def test_macos_pr_exclusions_cannot_affect_linux(tmp_path):
    script, output = _synthetic_repo(tmp_path)
    assert _runner(script, output, "--shards", "1", MCS_CI_TEST_SCOPE="macos-pr").returncode == 2
    assert not output.exists()


def test_existing_reports_and_checkout_paths_are_never_overwritten(tmp_path):
    script, output = _synthetic_repo(tmp_path)
    output.mkdir()
    marker = output / "prior.txt"
    marker.write_text("keep")
    for target in (output, script.parent / "reports"):
        result = subprocess.run([sys.executable, str(script), "linux", "--output-dir", str(target)],
                                env=ENV, text=True, capture_output=True, timeout=10)
        assert result.returncode == 2
    assert marker.read_text() == "keep"
    result = subprocess.run([sys.executable, str(script), "linux"],
                            env=dict(ENV, RUNNER_TEMP=str(script.parent)),
                            text=True, capture_output=True, timeout=10)
    assert result.returncode == 2
    assert not list(script.parent.glob("mcs-pytest-*"))


def _running(pid):
    result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                            text=True, capture_output=True, timeout=10)
    return result.returncode == 0 and result.stdout.strip() and not result.stdout.lstrip().startswith("Z")


def test_exited_worker_cannot_hang_the_run_with_an_orphaned_output_pipe(tmp_path):
    script, output = _synthetic_repo(tmp_path)
    result = _runner(script, output, "--shards", "2", timeout=20,
                     SYNTHETIC_GROUP_ORPHAN="1", SYNTHETIC_GROUP_FAIL="shard-1")
    assert result.returncode == 1, result.stdout + result.stderr
    for index, code in ((1, 7), (2, 0)):
        assert (output / f"shard-{index}.finished").read_text() == str(code)
        report = json.loads((output / f"shard-{index}.report.json").read_text())
        assert report["finished"] and report["exitstatus"] == code
        assert any(line.startswith(f"shard-{index}: exit={code}; tests=1;")
                   for line in result.stdout.splitlines()), result.stdout
    pids = [int(path.read_text()) for path in output.glob("*.child")]
    assert len(pids) == 2
    deadline = time.monotonic() + 5
    while any(_running(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not any(_running(pid) for pid in pids)
    assert "a worker output stream did not close" not in result.stderr.splitlines()


@pytest.mark.parametrize("signum,expected", [(signal.SIGTERM, 143), (signal.SIGINT, 130)])
def test_interruption_reaps_every_process_group_and_their_children(tmp_path, signum, expected):
    script, output = _synthetic_repo(tmp_path)
    process = subprocess.Popen([sys.executable, str(script), "linux", "--shards", "2",
                                "--output-dir", str(output)],
                               env=dict(ENV, SYNTHETIC_GROUP_CANCEL="1"),
                               text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 15
        while len(list(output.glob("*.child"))) < 2:
            assert process.poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.02)
        pids = [int(path.read_text()) for path in output.glob("*.child")]
        process.send_signal(signum)
        stdout, _ = process.communicate(timeout=15)
        assert process.returncode == expected, stdout
        deadline = time.monotonic() + 5
        while any(_running(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not any(_running(pid) for pid in pids)
        assert not list(output.glob("*.child-timeout")), stdout
        assert "a worker output stream did not close" not in stdout.splitlines()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        for marker in output.glob("*.started"):
            try:
                os.killpg(json.loads(marker.read_text())["pgid"], signal.SIGKILL)
            except ProcessLookupError:
                pass


# ---------- matrix slices ----------

def test_slice_runs_only_its_shards_of_the_fixed_total(tmp_path):
    script, output = _synthetic_repo(tmp_path)
    result = _runner(script, output, "--slice", "2/3", "--per-slice", "2", MCS_TEST_SHARDS="5")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pytest shards: 3-4 of 6 (slice 2/3; usable CPUs: " in result.stdout
    assert "MCS_TEST_SHARDS is ignored" in result.stdout
    assert {path.name for path in output.glob("*.xml")} == {"shard-3.xml", "shard-4.xml"}
    for index in (3, 4):
        args = json.loads((output / f"shard-{index}.args.json").read_text())
        assert f"--mcs-shard={index}/6" in args and "-m" not in args
        # only this slice's processes share the host's /dev/shm
        assert json.loads((output / f"shard-{index}.started").read_text())["parallel"] == "2"
    assert "incomplete run" not in result.stderr


def test_every_slice_together_is_verified_as_one_exact_run(tmp_path):
    script, _ = _synthetic_repo(tmp_path)
    reports = tmp_path / "downloaded"
    for number in (1, 2, 3):
        output = tmp_path / f"slice-{number}"
        assert _runner(script, output, "--slice", f"{number}/3", "--per-slice", "2").returncode == 0
        # the gate downloads every slice's shard reports into one directory tree
        (reports / f"mcs-pytest-linux-{number}").mkdir(parents=True)
        for path in output.glob("shard-*.report.json"):
            shutil.copy(path, reports / f"mcs-pytest-linux-{number}" / path.name)
    verify = [sys.executable, str(script), "linux", "--verify-reports", str(reports)]
    result = subprocess.run([*verify, "--slices", "3", "--per-slice", "2"], env=ENV,
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "3 slices x 2 shards = 6 shard reports; 6 tests in 6 files" in result.stdout
    # reports planned for another total, or a missing slice, are not this run
    # (the plan depends only on the total, so 2 x 3 would describe the same run)
    for slices, per_slice in (("2", "2"), ("4", "2")):
        result = subprocess.run([*verify, "--slices", slices, "--per-slice", per_slice], env=ENV,
                                text=True, capture_output=True, timeout=30)
        assert result.returncode == 1 and "incomplete run" in result.stderr
    shutil.rmtree(reports / "mcs-pytest-linux-3")
    result = subprocess.run([*verify, "--slices", "3", "--per-slice", "2"], env=ENV,
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 1
    assert "shard-5: 0 reports (slice 3 must upload exactly one)" in result.stderr


def _reports(nodeids, total, durations=None, split=()):
    """Finished reports of shards 1..total that ran `nodeids`."""
    collected = {}
    for nodeid in nodeids:
        collected.setdefault(shards.file_of(nodeid), []).append(nodeid)
    owners, info = shards.plan(collected, total, durations, split)
    out = {}
    for index in range(1, total + 1):
        report = shards.report(index, total, owners, info, collected, 0)
        report.update(finished=True, ran=report["selected"], exitstatus=0 if report["selected"] else 5)
        out[index] = report
    return out


def _write(directory, reports, per_slice):
    for index, report in reports.items():
        folder = directory / f"slice-{(index - 1) // per_slice + 1}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"shard-{index}.report.json").write_text(json.dumps(report))


@pytest.mark.parametrize("remaining", [0, 1])
def test_independent_collector_catches_partial_or_total_loss_in_single_owner_file(tmp_path, remaining):
    files = ["tests/a.py", "tests/b.py"]
    all_ids = ["tests/a.py::test_one", "tests/b.py::test_first", "tests/b.py::test_second"]
    reports = _reports(all_ids, 2)
    owners, info = shards.plan(files, 2)
    # The owner's report is internally consistent, including an empty pytest exit 5.
    result = shards.report(2, 2, owners, info, {files[0]: all_ids[:1], files[1]: all_ids[1:1 + remaining]}, 0)
    result.update(finished=True, ran=remaining, exitstatus=0 if remaining else 5)
    reports[2] = result
    _write(tmp_path, reports, 1)
    problems, _ = groups.verify_reports(tmp_path, 2, 1)
    assert problems == ["tests/b.py: its shards collected different tests"]


def test_empty_shard_fails_with_enough_runnable_files():
    owners = {"a.py": [0], "b.py": [0]}
    _, info = shards.plan(owners, 2)
    collected = {name: [f"{name}::test_one"] for name in owners}
    reports = {i: shards.report(i, 2, owners, info, collected, 0) for i in (1, 2)}
    assert groups.union_problems(reports, 2) == ["empty shard despite enough runnable files"]


@pytest.mark.parametrize("slices,per_slice", [(4, 2), (2, 3), (1, 2)])
def test_slices_partition_the_shards_and_their_reports_prove_the_union(tmp_path, slices, per_slice):
    total = slices * per_slice
    indexes = [i for number in range(1, slices + 1) for i in groups.slice_indexes(number, per_slice)]
    assert indexes == list(range(1, total + 1))   # disjoint and exact
    nodeids = [f"tests/f{i % 11}.py::t{i}" for i in range(60)]
    _write(tmp_path / "ok", _reports(nodeids, total), per_slice)
    problems, loaded = groups.verify_reports(tmp_path / "ok", slices, per_slice)
    assert problems == [] and sorted(loaded) == indexes


@pytest.mark.parametrize("fault", [None, "missing", "duplicate", "skipped", "invalid"])
def test_macos_gate_requires_both_native_tests_across_slices(tmp_path, fault):
    nodes = groups.REQUIRED_TESTS["macos"]
    reports = _reports(nodes, 2)
    for index, node in enumerate(nodes, 1):
        reports[index]["passed_explicit"] = [node]
    if fault == "missing":
        del reports[1]["passed_explicit"]
    elif fault == "duplicate":
        reports[2]["passed_explicit"].append(nodes[0])
    elif fault == "skipped":
        reports[1]["passed_explicit"] = []
    elif fault == "invalid":
        reports[1]["passed_explicit"] = nodes[0]
    _write(tmp_path, reports, 1)
    result = groups.main(["macos", "--verify-reports", str(tmp_path), "--slices", "2", "--per-slice", "1"])
    assert result == (0 if fault is None else 1)


@pytest.mark.parametrize("fault,message", [
    ("missing", "shard-2: 0 reports"),
    ("duplicate", "shard-1: 2 reports"),
    ("unfinished", "shard-2: the shard report was never completed"),
    ("short", "shard-2: ran 0 of"),
    ("failed", "shard-2: pytest exit status 1"),
    ("other plan", "shards planned different test files"),
    ("file count", "shards planned different test files"),
    ("renamed", "reported files do not match the shard plan"),
    ("lost file", "shards reported 5 of 6 planned test files"),
    ("lost check", "tests/f0.py: reported by shards"),
    ("wrong owner", "tests/big.py: reported by shards"),
    ("reordered owners", "tests/big.py: reported by shards"),
    ("other tests", "tests/big.py: its shards collected different tests"),
    ("double selection", "tests/big.py: its shards did not select every collected test exactly once"),
    ("dropped test", "tests/f0.py: its shards did not select every collected test exactly once"),
    ("miscount", "the selected tests do not match its files"),
    ("fields", "the reports lack the fields of shard reports"),
    ("stray", "shard-9: a report for a shard outside 1..4"),
])
def test_verify_reports_fails_closed(tmp_path, fault, message):
    nodeids = [f"tests/f{i % 5}.py::t{i}" for i in range(40)] + [f"tests/big.py::t{i}" for i in range(12)]
    table = {f"tests/f{i}.py": 1.0 for i in range(5)} | {"tests/big.py": 40.0}
    reports = _reports(nodeids, 4, table, {"tests/big.py"})
    big = {index: report["files"]["tests/big.py"] for index, report in reports.items()}
    assert len(big) == 4 and groups.union_problems(reports, 4) == []
    holder = next(index for index, report in reports.items() if report["files"].get("tests/f0.py", {}).get("selected"))
    small = reports[holder]["files"]["tests/f0.py"]
    if fault == "unfinished":
        reports[2]["finished"] = False
    elif fault == "short":
        reports[2]["ran"] = 0
    elif fault == "failed":
        reports[2]["exitstatus"] = 1
    elif fault == "other plan":
        reports[3] = _reports(nodeids + ["tests/new.py::t"], 4, table, {"tests/big.py"})[3]
    elif fault == "file count":
        reports[3]["files_total"] += 1
    elif fault == "renamed":
        for report in reports.values():
            if "tests/f0.py" in report["files"]:
                report["files"]["tests/new.py"] = report["files"].pop("tests/f0.py")
    elif fault == "lost file":
        for report in reports.values():
            report["files"].pop("tests/f0.py", None)
        reports[holder]["selected"] = reports[holder]["ran"] = reports[holder]["selected"] - small["selected"]
    elif fault == "lost check":
        del reports[(holder - 1 + 2) % 4 + 1]["files"]["tests/f0.py"]
    elif fault == "wrong owner":
        big[2]["owners"] = [0, 0, 0, 0]
    elif fault == "reordered owners":
        big[2]["owners"] = big[2]["owners"][::-1]
    elif fault == "other tests":
        big[2]["total_sum"] = big[2]["selected_sum"]
    elif fault == "double selection":
        big[2]["selected_sum"] = big[1]["selected_sum"]   # counts add up, the ids do not
    elif fault == "dropped test":
        small["selected"] -= 1
        reports[holder]["selected"] = reports[holder]["ran"] = reports[holder]["selected"] - 1
    elif fault == "miscount":
        big[2]["selected"] += 1
    elif fault == "fields":
        del big[2]["total_sum"]
    _write(tmp_path, reports, 2)
    if fault == "missing":
        (tmp_path / "slice-1/shard-2.report.json").unlink()
    elif fault == "duplicate":
        shutil.copy(tmp_path / "slice-1/shard-1.report.json", tmp_path / "slice-2/shard-1.report.json")
    elif fault == "stray":
        (tmp_path / "slice-2/shard-9.report.json").write_text(json.dumps(reports[1]))
    problems, _ = groups.verify_reports(tmp_path, 2, 2)
    assert any(message in problem for problem in problems), problems


@pytest.mark.parametrize("args", [
    ["--slice", "1/2", "--per-slice", "2", "--shards", "4"],
    ["--slice", "3/2", "--per-slice", "2"],
    ["--slice", "0/2", "--per-slice", "2"],
    ["--slice", "1/2"],
    ["--slice", "x", "--per-slice", "2"],
    ["--per-slice", "2"],
    ["--slice", "1/8", "--per-slice", "9"],
    ["--slices", "2", "--per-slice", "2"],
    ["--verify-reports", "reports", "--slices", "2"],
    ["--verify-reports", "reports", "--slices", "2", "--per-slice", "2", "--slice", "1/2"],
])
def test_invalid_slices_are_usage_errors(tmp_path, args):
    script, output = _synthetic_repo(tmp_path)
    assert _runner(script, output, *args).returncode == 2
    assert not output.exists()


def test_perf_tests_are_deselected_only_when_ci_asks(tmp_path):
    script, output = _synthetic_repo(tmp_path)
    assert _runner(script, output, "--shards", "2", MCS_CI_SKIP_PERF="1").returncode == 0
    args = json.loads((output / "shard-1.args.json").read_text())
    assert args[args.index("-m") + 1] == "not perf"
    assert _runner(script, tmp_path / "bad", MCS_CI_SKIP_PERF="yes").returncode == 2
    # unset or "0" keep the perf tests in the shard selection (the serial
    # slice-1 step selects them itself)
    for tag, value in (("unset", None), ("zero", "0")):
        out = tmp_path / tag
        env = {} if value is None else {"MCS_CI_SKIP_PERF": value}
        assert _runner(script, out, "--shards", "1", **env).returncode == 0
        args = json.loads((out / "shard-1.args.json").read_text())
        assert "-m" not in args


def test_docs_scope_passes_the_document_test_list_to_every_shard(tmp_path):
    script, output = _synthetic_repo(tmp_path)
    repo = script.parents[1]
    shutil.copy(ROOT / "ci/ci_scope.py", repo / "ci/ci_scope.py")
    for name, text in (("tests/meta/test_runner.py", ""), ("tests/core/test_readme.py", "README.md"),
                       ("tests/core/test_db.py", "x = 1\n")):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    (repo / "integration").mkdir()
    result = _runner(script, output, "--shards", "2", MCS_CI_TEST_SCOPE="docs")
    assert result.returncode == 0, result.stdout + result.stderr
    only = output / "only-files.txt"
    assert only.read_text() == "tests/core/test_readme.py\ntests/meta/test_runner.py\n"
    assert "test scope: docs, 2 test files" in result.stdout
    for index in (1, 2):
        assert f"--mcs-only-files={only.resolve()}" in json.loads((output / f"shard-{index}.args.json").read_text())


@pytest.mark.parametrize("count", [1, 2])
def test_conftest_only_files_limits_the_shards_and_plain_runs(tmp_path, count):
    _synthetic_tests(tmp_path, 4)
    listed = tmp_path / "only.txt"
    listed.write_text("tests/test_f1.py\ntests/test_f3.py\n")
    reports = {}
    for index, (result, data, _) in enumerate(_shard_runs(tmp_path, count, f"--mcs-only-files={listed}"), 1):
        assert result.returncode == 0, result.stdout + result.stderr
        reports[index] = data
    assert groups.union_problems(reports, count) == []
    assert sorted({name for data in reports.values() for name in data["files"]}) == ["tests/test_f1.py", "tests/test_f3.py"]
    assert sum(data["selected"] for data in reports.values()) == 6
    result = _nested(tmp_path, "tests", f"--mcs-only-files={listed}")
    assert "6 passed" in result.stdout and "skipped" not in result.stdout
    # a file given by name is not collected through its directory
    result = _nested(tmp_path, "tests/test_f0.py", "tests/test_f1.py", f"--mcs-only-files={listed}")
    assert "3 passed, 3 deselected" in result.stdout
    result = _nested(tmp_path, "tests", f"--mcs-only-files={tmp_path / 'absent.txt'}")
    assert result.returncode == 4 and "--mcs-only-files" in result.stderr


# ---------- the durations table ----------

def _junit(path, cases):
    body = "".join(
        f'<testcase file="{file}" classname="{file[:-3].replace("/", ".")}" name="{name}" time="{seconds}">'
        f"{'<' + outcome + '/>' if outcome else ''}</testcase>"
        for file, name, seconds, outcome in cases)
    path.write_text(f'<testsuites><testsuite tests="{len(cases)}">{body}</testsuite></testsuites>')
    return path


def test_durations_are_summed_per_file_and_keep_the_split_list(tmp_path):
    first = _junit(tmp_path / "shard-1.xml", [
        ("tests/a/test_slow.py", "test_x", "2.25", None),
        ("tests/a/test_slow.py", "test_y", "1.0", None),
        ("tests/test_mac_only.py", "test_launchd", "0.001", "skipped"),
        ("tests/test_skips_slowly.py", "test_z", "3.0", "skipped")])
    second = _junit(tmp_path / "shard-2.xml", [("tests/b/test_fast.py", "test_q", "0.04", None)])
    output = tmp_path / "durations.json"
    output.write_text(json.dumps({"files": {"old.py": 1}, "split": ["tests/a/test_slow.py"]}))
    assert durations_tool.main(["--output", str(output), str(first), str(second)]) == 0
    assert json.loads(output.read_text()) == {
        "files": {"tests/a/test_slow.py": 3.2, "tests/b/test_fast.py": 0.0, "tests/test_skips_slowly.py": 3.0},
        "split": ["tests/a/test_slow.py"]}
    assert shards.load_durations(output) == (
        {"tests/a/test_slow.py": 3.2, "tests/b/test_fast.py": 0.0, "tests/test_skips_slowly.py": 3.0},
        {"tests/a/test_slow.py"})


def test_durations_refuse_a_failing_run_unless_asked(tmp_path, capsys):
    xml = _junit(tmp_path / "shard-1.xml", [("tests/test_a.py", "test_x", "0.1", "failure"),
                                            ("tests/test_a.py", "test_x", "0.2", "error")])
    output = tmp_path / "durations.json"
    assert durations_tool.main(["--output", str(output), str(xml)]) == 2
    assert not output.exists() and "1 testcases failed" in capsys.readouterr().err
    assert durations_tool.main(["--allow-failures", "--output", str(output), str(xml)]) == 0
    assert json.loads(output.read_text())["files"] == {"tests/test_a.py": 0.2}


def test_durations_average_complete_runs_without_reintroducing_missing_or_skipped_files(tmp_path):
    current = _junit(tmp_path / "current.xml", [
        ("a.py", "x", "1.0", None), ("a.py", "y", "2.0", None), ("new.py", "x", "2.0", None),
        ("native.py", "x", "4.0", None), ("skipped.py", "x", "0.0", "skipped")])
    prior = _junit(tmp_path / "prior.xml", [
        ("a.py", "x", "7.0", None), ("old.py", "x", "1.0", None),
        ("native.py", "x", "0.0", "skipped"), ("skipped.py", "x", "6.0", None)])
    output = tmp_path / "durations.json"
    args = ["--output", str(output), str(current), "--also-run", str(prior)]
    assert durations_tool.main(args) == 0
    assert json.loads(output.read_text())["files"] == {"a.py": 5, "new.py": 2, "native.py": 4}
    original = output.read_bytes()
    _junit(prior, [("a.py", "x", "0.2", "failure")])
    assert durations_tool.main(args) == 2
    assert output.read_bytes() == original


def test_durations_resolve_a_file_from_the_classname_without_a_file_attribute(tmp_path):
    (tmp_path / "tests/pkg").mkdir(parents=True)
    (tmp_path / "tests/pkg/test_mod.py").write_text("")
    xml = tmp_path / "shard-1.xml"
    xml.write_text('<testsuite><testcase classname="tests.pkg.test_mod.TestGroup" name="test_a" time="1.5"/>'
                   '<testcase classname="elsewhere.test_gone" name="test_b" time="9"/></testsuite>')
    files = durations_tool.collect([xml], root=tmp_path)
    assert files == {"tests/pkg/test_mod.py": {"seconds": 1.5, "cases": 1, "skipped": 0, "failed": 0}}


@pytest.mark.parametrize("failed_run,case", [
    (0, "<testcase><error/></testcase><testcase/>"),
    (1, '<testcase classname="retired.test_gone" time="9"><failure/></testcase>'),
    (2, '<testcase file="../outside.py"><error/></testcase>'),
])
def test_durations_refuse_failures_without_a_usable_file_in_any_run(tmp_path, capsys, failed_run, case):
    output = tmp_path / "durations.json"
    original = b'{"files":{"old.py":9},"split":["z.py","a.py"]}\n'
    output.write_bytes(original)
    args = ["--output", str(output)]
    for index, seconds in enumerate((3, 7, 8)):
        xml = tmp_path / f"run-{index}.xml"
        xml.write_text(f'<testsuite><testcase file="a.py" name="x" time="{seconds}"/>'
                       f'{case if index == failed_run else ""}</testsuite>')
        if index:
            args.append("--also-run")
        args.append(str(xml))
    assert durations_tool.main(args) == 2
    assert "without a usable file" in capsys.readouterr().err
    assert output.read_bytes() == original
    assert durations_tool.main(["--allow-failures", *args]) == 0
    assert json.loads(output.read_text()) == {"files": {"a.py": 6.0}, "split": ["a.py", "z.py"]}


def test_durations_ignore_unresolved_passes_and_skips_but_require_a_file_per_run(tmp_path, capsys):
    current = _junit(tmp_path / "current.xml", [("a.py", "x", "3.0", None)])
    other = tmp_path / "other.xml"
    other.write_text('<testsuite><testcase classname="retired.test_gone" time="9"/>'
                     '<testcase><skipped/></testcase></testsuite>')
    output = tmp_path / "durations.json"
    args = ["--output", str(output), str(current)]
    assert durations_tool.main([*args, str(other)]) == 0
    original = output.read_bytes()
    assert json.loads(original)["files"] == {"a.py": 3.0}

    other.write_text("<testsuite><testcase><failure/></testcase></testsuite>")
    assert durations_tool.collect([other], root=tmp_path) == {}
    with pytest.raises(SystemExit) as exc:
        durations_tool.main(["--allow-failures", *args, "--also-run", str(other)])
    assert exc.value.code == 2 and "no testcases with a file" in capsys.readouterr().err
    assert output.read_bytes() == original
