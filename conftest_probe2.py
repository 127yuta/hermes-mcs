"""Repo-root pytest guard.

`integration/test_hermes_*` requires a hermes-agent checkout on sys.path
(it imports `gateway.*`). On a plain clone of this repo there is no
hermes — skip those files instead of failing at import. Inside a hermes
checkout they are collected and run normally
(scripts/run_tests.sh <abs path>).

The skip is FILE-scoped, not directory-scoped: pure-synthetic
narratives (mcs + hermes_plugin + fake clients only — e.g.
`test_mcs_recovery_narrative.py`) run without the hermes checkout.
New gateway-bound tests MUST keep the `test_hermes_*` prefix.
"""
import errno
import faulthandler
import importlib.util
import json
import os

import pytest


@pytest.fixture
def snapshot_child_clock():
    """Pass a test's current mocked clock into each synthetic snapshot child."""
    import snapshots

    prepare = snapshots._prepare_in_child

    def with_clock(*args, **kwargs):
        code = snapshots._PREPARE_CODE
        stamp = snapshots.time.time()
        snapshots._PREPARE_CODE = f"import time\ntime.time = lambda: {stamp!r}\n" + code
        try:
            return prepare(*args, **kwargs)
        finally:
            snapshots._PREPARE_CODE = code

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(snapshots, "_prepare_in_child", with_clock)
        yield


# Per-test hang guard (stdlib only): a test whose setup, call and teardown
# together exceed the limit dumps every thread's traceback and exits the
# run, so a wedged test cannot hold a CI runner until the job timeout.
# MCS_TEST_TIMEOUT overrides the limit in seconds; 0 disables the guard.
# The dump goes to a copy of the real stderr taken before output capture
# redirects fd 2, otherwise it would vanish with the exiting process. The
# functions are captured at import so a test that monkeypatches
# faulthandler (tests/ingest/test_run_watchdog.py) cannot disarm the guard
# for later tests. A test that arms its own in-process faulthandler timer
# replaces the guard for the rest of that test only.
_dump_later = faulthandler.dump_traceback_later
_cancel_dump = faulthandler.cancel_dump_traceback_later
_hang_stderr = None


def _test_timeout():
    try:
        return max(0.0, float(os.environ.get("MCS_TEST_TIMEOUT", "300")))
    except ValueError:
        return 300.0


# CI sharding (ci/run_pytest_groups.py): --mcs-shard=I/N keeps the I-th of N
# deterministic parts of the collected tests and deselects the rest, so N
# processes together run every test exactly once. Without the option nothing
# changes. ci/pytest_shards.py is loaded by path only when the option is used,
# because nested runs copy this file alone into a temporary directory.
# --mcs-only-files=PATH first deselects every test outside the listed files
# (docs-only pull requests, ci/ci_scope.py). The lane is still collected by
# directory, so collect_ignore_glob stays active, and the shards then split
# the remaining tests with the same completeness report.
_shard = None
_only_files = None


def pytest_addoption(parser):
    group = parser.getgroup("mcs-shard", "CI shards (ci/run_pytest_groups.py)")
    group.addoption("--mcs-shard", default=None, metavar="I/N",
                    help="run only the I-th of N deterministic test-file shards")
    group.addoption("--mcs-shard-durations", default=None, metavar="PATH",
                    help="per-file seconds used to balance --mcs-shard")
    group.addoption("--mcs-shard-report", default=None, metavar="PATH",
                    help="write the shard's selection and completion report here")
    group.addoption("--mcs-only-files", default=None, metavar="PATH",
                    help="keep only tests in the files listed in PATH (one rootdir-relative path per line)")


def _shards():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ci", "pytest_shards.py")
    spec = importlib.util.spec_from_file_location("_mcs_pytest_shards", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_shard_report(state):
    path = state["path"]
    if path:
        temporary = path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(state["report"], handle, sort_keys=True)
        os.replace(temporary, path)


def _configure_only_files(config):
    global _only_files
    path = config.getoption("--mcs-only-files")
    if path is None:
        return
    try:
        with open(path, encoding="utf-8") as handle:
            _only_files = {line.strip() for line in handle if line.strip()}
    except OSError as error:
        raise pytest.UsageError(f"--mcs-only-files: {error}") from None


def _configure_shard(config):
    global _shard
    spec = config.getoption("--mcs-shard")
    if spec is None:
        if config.getoption("--mcs-shard-durations") or config.getoption("--mcs-shard-report"):
            raise pytest.UsageError("--mcs-shard-durations/--mcs-shard-report need --mcs-shard")
        return
    shards = _shards()
    try:
        index, count = shards.parse_spec(spec)
    except ValueError as error:
        raise pytest.UsageError(str(error)) from None
    _shard = {"module": shards, "index": index, "count": count,
              "durations": config.getoption("--mcs-shard-durations"),
              "path": config.getoption("--mcs-shard-report"),
              "explicit": {arg for arg in config.args if "::" in arg}, "passed": set(),
              "collect_not_passed": 0, "ran": set(), "report": None}


def pytest_collectreport(report):
    if _shard is not None and not report.passed:
        _shard["collect_not_passed"] += 1


# trylast: -k/-m/--deselect run first, so the shards split what would run.
@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    if _only_files is not None:
        outside = [item for item in items if item.nodeid.split("::", 1)[0] not in _only_files]
        if outside:
            config.hook.pytest_deselected(items=outside)
            items[:] = [item for item in items if item.nodeid.split("::", 1)[0] in _only_files]
    if _shard is None:
        return
    shards = _shard["module"]
    durations, split = shards.load_durations(_shard["durations"]) if _shard["durations"] else ({}, set())
    nodeids = [item.nodeid for item in items]
    assignment, info = shards.plan(nodeids, _shard["count"], durations, split)
    mine = _shard["index"] - 1
    keep = [item for item in items if assignment[item.nodeid] == mine]
    drop = [item for item in items if assignment[item.nodeid] != mine]
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep
    _shard["selected"] = {item.nodeid for item in keep}
    _shard["report"] = shards.report(nodeids, _shard["index"], _shard["count"], assignment, info,
                                     _shard["collect_not_passed"])
    _write_shard_report(_shard)


def pytest_runtest_logfinish(nodeid, location):
    if _shard is not None:
        _shard["ran"].add(nodeid)


def pytest_runtest_logreport(report):
    _probe_phase(report)
    # logfinish also fires for skips. Only a successful, non-xfail call
    # counts as evidence for a specific node requested by the lane.
    if _shard is None or report.nodeid not in _shard["explicit"]:
        return
    if not report.passed or hasattr(report, "wasxfail"):
        _shard["passed"].discard(report.nodeid)
    elif report.when == "call":
        _shard["passed"].add(report.nodeid)


def pytest_sessionfinish(session, exitstatus):
    if _shard is not None and _shard["report"] is not None:
        _shard["report"].update(finished=True, exitstatus=int(exitstatus),
                                ran=len(_shard["ran"] & _shard["selected"]),
                                passed_explicit=sorted(_shard["passed"] & _shard["selected"]),
                                collect_not_passed=_shard["collect_not_passed"])
        _write_shard_report(_shard)


def pytest_sessionstart(session):
    # Kept out of pytest_configure: that hook is the hang guard's and is tested in isolation.
    _configure_only_files(session.config)
    _configure_shard(session.config)


def pytest_configure(config):
    global _hang_stderr
    if _hang_stderr is None and _test_timeout():
        duplicate = os.dup(2)
        try:
            _hang_stderr = os.fdopen(duplicate, "w")
        except BaseException:
            try:
                os.close(duplicate)
            except OSError as cleanup_error:
                if cleanup_error.errno != errno.EBADF:
                    raise
            raise


def pytest_unconfigure(config):
    _probe_dump(config)
    global _hang_stderr, _shard, _only_files
    _shard = None
    _only_files = None
    _cancel_dump()
    if _hang_stderr is not None:
        _hang_stderr.close()
        _hang_stderr = None


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item, nextitem):
    _probe_begin(item.nodeid)
    try:
        return (yield from _probe_guarded())
    finally:
        _probe_end()


def _probe_guarded():
    limit = _test_timeout()
    if limit and _hang_stderr is not None:
        _dump_later(limit, exit=True, file=_hang_stderr)
        try:
            return (yield)
        finally:
            _cancel_dump()
    return (yield)


collect_ignore_glob = []
# the hermes checkout's own venv carries every third-party import the
# hermes-bound files need at collection time — a partial environment
# (gateway importable, discord/slack_sdk/dotenv missing) must
# skip too, not fail at import
_hermes_deps = ("gateway", "hermes_cli", "discord", "dotenv", "slack_sdk")
if any(importlib.util.find_spec(mod) is None for mod in _hermes_deps):
    collect_ignore_glob.append("integration/test_hermes_*")


def _deeper_than(text, limit):
    depth, in_string, escaped = 0, False, False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > limit:
                return True
        elif char in "]}":
            depth -= 1
    return False


@pytest.fixture
def recursion_limited_json(monkeypatch):
    """Decode like the recursion-limited json of Python <= 3.12.

    Python 3.13+ decodes deep nesting iteratively, so the unreadable-record
    branches are kept under test by failing nesting deeper than the old
    limit. The returned list records each deep payload that was refused."""
    original, hits = json.JSONDecoder.raw_decode, []

    def raw_decode(self, text, idx=0):   # json.loads/load decode through here too
        if _deeper_than(text[idx:], 990):
            hits.append(len(text))
            raise RecursionError("synthetic decoder depth failure")
        return original(self, text, idx)

    monkeypatch.setattr(json.JSONDecoder, "raw_decode", raw_decode)
    return hits


@pytest.fixture(autouse=True)
def _isolate_cloud_diagnostic_coalescing():
    import sys
    module = sys.modules.get("cloud_inference")
    if module is not None:
        module._EVENT_LOG_STATE.clear()
    yield
    module = sys.modules.get("cloud_inference")
    if module is not None:
        module._EVENT_LOG_STATE.clear()


# ==== 計測用の一時コード（使い捨てブランチだけに置く） ====
def _probe_install():
    import resource, subprocess, sys, threading, time
    P = {"cur": None, "fn": None, "rows": {}, "cov": {}, "ids": {}, "names": [], "depth": 0,
         "fns": {}, "fn_names": [], "lines": {}, "code": {}, "keep": [], "s": [0, 0], "sig": {}, "exe": {}}
    KEYS = ("wall", "cpu", "child_cpu", "sleep", "sub_wait", "sub_n", "led_new_n", "led_new_s", "led_open_n", "led_open_s",
            "hc_new_n", "hc_new_s", "hc_open_n", "hc_open_s", "setup", "call", "teardown", "sync_n", "sync_s")
    root = os.path.dirname(os.path.abspath(__file__)) + os.sep
    PRODUCT = ("mcs/", "adapters/", "hermes_plugin/", "lineworks_adapter/", "mcs_standalone/", "deployment/", "scripts/", "ci/")
    CAP = 9   # 1行につき覚えるテスト関数の数（超えたら「多数」）

    def add(key, value):
        row = P["rows"].setdefault(P["cur"] or "(outside)", dict.fromkeys(KEYS, 0))
        row[key] += value

    mon = sys.monitoring
    TOOL = 4
    mon.use_tool_id(TOOL, "mcs-probe")
    EV = mon.events

    def started(code, offset):
        cur = P["cur"]
        if cur is None:
            return mon.DISABLE
        info = P["code"].get(id(code))
        if info is None:
            P["keep"].append(code)
            name = code.co_filename
            rel = name[len(root):] if name.startswith(root) else ""
            if rel.startswith(PRODUCT) and code.co_flags & 1:   # 関数だけ（モジュール・クラス本体は除く）
                key = (rel, code.co_qualname, code.co_firstlineno)
                number = P["ids"].get(key)
                if number is None:
                    number = P["ids"][key] = len(P["names"])
                    P["names"].append(key)
                info = (number, P["lines"].setdefault(rel, {}))
                mon.set_local_events(TOOL, code, EV.LINE)
            else:
                info = False
            P["code"][id(code)] = info
        if info:
            P["cov"].setdefault(cur, set()).add(info[0])
        return mon.DISABLE

    def line(code, number):
        fn = P["fn"]
        if fn is not None:
            info = P["code"].get(id(code))
            if info:
                s = P["s"]
                s[0] += 1
                s[1] = (s[1] + hash((info[0], number))) & 0xFFFFFFFFFFFFFFFF
                seen = info[1].get(number)
                if seen is None:
                    info[1][number] = {fn}
                elif len(seen) < CAP:
                    seen.add(fn)
        return mon.DISABLE
    mon.register_callback(TOOL, EV.PY_START, started)
    mon.register_callback(TOOL, EV.LINE, line)
    mon.set_events(TOOL, EV.PY_START)

    real_sleep = time.sleep

    def sleep(seconds):
        begin = time.perf_counter()
        try:
            return real_sleep(seconds)
        finally:
            if threading.current_thread() is threading.main_thread():
                add("sleep", time.perf_counter() - begin)
    time.sleep = sleep

    real_fsync = os.fsync

    def fsync(fd):
        begin = time.perf_counter()
        try:
            return real_fsync(fd)
        finally:
            add("sync_n", 1)
            add("sync_s", time.perf_counter() - begin)
    os.fsync = fsync

    signature = __import__("inspect").signature

    def program(args, kwargs):
        argv = args[0] if args else kwargs.get("args")
        if isinstance(argv, (str, bytes, os.PathLike)):
            argv = [argv]
        try:
            argv = [os.fsdecode(a) for a in argv][:8]
        except TypeError:
            return "?"
        name = os.path.basename(argv[0]) if argv else "?"
        if name.startswith("python") or name in ("sh", "bash", "zsh", "dash", "env"):
            rest = [os.path.basename(a) if a.endswith((".py", ".sh")) else a for a in argv[1:] if a.endswith((".py", ".sh")) or a in ("-c", "-m")]
            name = ("python" if name.startswith("python") else name) + ":" + (rest[0] if rest else "?")
        return name[:60]

    def timed(function, first):
        def call(self, *args, **kwargs):
            if first:
                P["exe"].setdefault(P["fn"], set()).add(program(args, kwargs))
            outer = P["depth"] == 0
            P["depth"] += 1
            begin = time.perf_counter()
            try:
                return function(self, *args, **kwargs)
            finally:
                P["depth"] -= 1
                if outer:
                    add("sub_wait", time.perf_counter() - begin)
                if first:
                    add("sub_n", 1)
        call.__name__ = getattr(function, "__name__", "call")
        call.__signature__ = signature(function)
        return call
    subprocess.Popen.__init__ = timed(subprocess.Popen.__init__, True)
    subprocess.Popen.wait = timed(subprocess.Popen.wait, False)
    subprocess.Popen.communicate = timed(subprocess.Popen.communicate, False)

    def fresh(path):
        try:
            return not os.path.exists(path) or os.path.getsize(path) == 0
        except (OSError, TypeError, ValueError):
            return False

    def wrap_modules():
        ledger = sys.modules.get("ledger")
        if ledger is not None and hasattr(ledger, "Ledger") and not getattr(ledger.Ledger, "_probe", False):
            original = ledger.Ledger.__init__

            def init(self, path, *args, **kwargs):
                new = fresh(path)
                begin = time.perf_counter()
                try:
                    return original(self, path, *args, **kwargs)
                finally:
                    add("led_new_n" if new else "led_open_n", 1)
                    add("led_new_s" if new else "led_open_s", time.perf_counter() - begin)
            init.__signature__ = signature(original)
            ledger.Ledger.__init__ = init
            ledger.Ledger._probe = True
        store = sys.modules.get("homecare_store")
        if store is not None and not getattr(store, "_probe", False) and hasattr(store, "connect"):
            original_connect = store.connect

            def connect(path, *args, **kwargs):
                new = fresh(path)
                begin = time.perf_counter()
                try:
                    return original_connect(path, *args, **kwargs)
                finally:
                    add("hc_new_n" if new else "hc_open_n", 1)
                    add("hc_new_s" if new else "hc_open_s", time.perf_counter() - begin)
            connect.__signature__ = signature(original_connect)
            store.connect = connect
            store._probe = True

    def begin(nodeid):
        wrap_modules()
        function = nodeid.split("[", 1)[0]
        number = P["fns"].get(function)
        if number is None:
            number = P["fns"][function] = len(P["fn_names"])
            P["fn_names"].append(function)
        P["cur"], P["fn"], P["s"] = nodeid, number, [0, 0]
        P["t0"] = time.perf_counter()
        P["c0"] = time.process_time()
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        P["u0"] = usage.ru_utime + usage.ru_stime
        mon.restart_events()

    def end():
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        add("wall", time.perf_counter() - P["t0"])
        add("cpu", time.process_time() - P["c0"])
        add("child_cpu", usage.ru_utime + usage.ru_stime - P["u0"])
        P["sig"][P["cur"]] = P["s"]
        P["cur"] = P["fn"] = None

    def dump(config):
        path = getattr(config.option, "xmlpath", None)
        if not path:
            return
        out = {"keys": KEYS, "rows": {k: [round(v, 4) for v in row.values()] for k, row in P["rows"].items()},
               "names": P["names"], "cov": {k: sorted(v) for k, v in P["cov"].items()},
               "fns": P["fn_names"], "sig": P["sig"], "exe": {str(k): sorted(v) for k, v in P["exe"].items()},
               "lines": {f: {n: (sorted(s) if len(s) < CAP else 0) for n, s in d.items()} for f, d in P["lines"].items() if d}}
        with open(path[:-4] + ".probe.json", "w", encoding="utf-8") as handle:
            json.dump(out, handle, separators=(",", ":"))

    def phase(report):
        if P["cur"] == report.nodeid and report.when in ("setup", "call", "teardown"):
            add(report.when, report.duration)
    return begin, end, dump, phase


if os.environ.get("MCS_TEST_SANDBOX") == "1":
    _probe_begin, _probe_end, _probe_dump, _probe_phase = _probe_install()
else:
    _probe_begin = _probe_end = _probe_dump = _probe_phase = lambda *_a: None
