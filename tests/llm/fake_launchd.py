"""One Mac in memory for tests of model changes: launchd, processes, port 8080, memory and the clock.

Only the model folders are real files, below a temporary folder. Every command the code under test runs is
answered here, so no real service, process or port is reached. Loading a model while another process group
is alive fails the test at that moment."""
import errno
import json
import os
from pathlib import Path
import plistlib
import re
import struct
import subprocess
import time
from types import SimpleNamespace

import cloud_backlog_pool
import llm_candidates as lc
import llm_operation
import llm_switch as sw
import llm_transition as moves
import mcs_util
import runtime_entry
import safe_io

GIB = 1024**3
LABEL = sw.LABELS[0]


class Killed(BaseException):
    """The process under test ends here: nothing after it runs, as after SIGKILL."""


class FakeMac:
    def __init__(self, folder, monkeypatch, *, hashed=True):
        self.root, self.home, self.models = folder / ".mcs-llm-switch", folder, folder / "models"
        self.data = folder / ".mcs/data"
        self.agents = folder / "Library/LaunchAgents"
        for path in (self.root, self.models, self.data, self.agents):
            path.mkdir(parents=True)
        self.now = time.time() + 100            # later than every file the test writes
        self.pressure, self.headroom, self.swap = 1, 4 * GIB, 0
        self.hardware = ["Mac99,1", "Imaginary M9", "10", str(16 * GIB)]
        self.unreadable = set()                 # names of readings that fail
        self.on_sleep = lambda: None
        self.job = None                         # [label, plist, process or None]
        self.groups, self.foreign = {}, False
        self.exit_delay, self.start_delay, self.never_ready = 3, 5, set()
        self.busy, self.pid = False, 100
        self.events, self.points, self.kill_at, self.fail_save = [], 0, None, None
        self.rss = {}                           # model -> resident KiB of its process group
        self.full = False                       # nothing more can be written below the switch folder
        self._patch(monkeypatch)
        self._install(hashed)

    # ---- files ----

    def file(self, name, body=None):
        path = self.models / name
        path.write_text(body or f"synthetic {name}")
        return str(path)

    def _install(self, hashed):
        engines = []
        for name in ("strata", "llama-server"):
            path = Path(self.file(name))
            path.write_bytes(b"\xcf\xfa\xed\xfe" + struct.pack("<7I", 0x0100000C, 0, 2, 0, 0, 0, 0))
            path.chmod(0o755)
            engines.append(str(path))
        self.engine = engines[0]
        self.qwen = self.agents / (LABEL + ".plist")
        self.write_qwen()
        self.profile = {"label": LABEL, "qwen": "Q", "inkling": "I", "strata": self.engine, "config": "/x",
                        "weights": "/x", "draft": "/x", "web_switch": True, "web_benchmark": True,
                        "profiles": {"a": dict(self.config("a", "Model-A", "a-draft"), model="Model-A",
                                               weights=str(self.models / "a.strata"),
                                               draft=str(self.models / "a-draft.strata"))}}
        self.profile["profiles"]["a"].pop("served")
        self.rows = []
        self.save()
        (self.root / "preset").write_text("a")
        if hashed:
            lc.fingerprint()
            for key, model in (("b", "Imaginary-B"), ("c", "Imaginary-C"), ("a2", "Model-A")):
                self.register(key, model)
            lc.fingerprint()

    def write_qwen(self, **extra):
        command = [str(self.models / "llama-server"), "-m", self.file("qwen.gguf"), "--alias", "Q",
                   "--host", "127.0.0.1", "--port", "8080"]
        wrapper = ["/usr/bin/python3", "-I", "/x/run_log.py", "exec", "--data-dir", "/x", "--"]
        self.qwen.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": wrapper + command, **extra}))

    def config(self, key, model, *aux):
        paths = [self.file(f"{name}.strata") for name in (key, *aux)]
        return {"config": self.file(f"{key}.json", json.dumps({"files": paths, "served": model})), "served": model}

    def register(self, key, model, **values):
        """A model the program has never heard of, without a draft file."""
        config = self.config(key, model)["config"]
        self.rows.append({"id": key, "name": f"架空 {key}", "model": model, "launch": lc.LAUNCH_STRATA,
                          "engine_builds": [lc.engine_build()], "config": config,
                          "weights": [str(self.models / f"{key}.strata")], "context": 16384, **values})
        self.save()

    def save(self):
        (self.root / "profile.json").write_text(json.dumps(self.profile))
        path = self.root / lc.DEFINITIONS
        path.write_text(json.dumps({"version": 1, "candidates": self.rows}))
        path.chmod(0o600)

    # ---- processes ----

    def run_original(self, key):
        """What a person left running before the comparison."""
        if key == "a":
            item = moves.registered("a")
            (self.root / "inkling.plist").write_bytes(sw.strata_plist(LABEL, list(item.argv), item.cwd))
            (self.root / "active").write_text(item.model)
        self._spawn(self.root / "inkling.plist" if key == "a" else self.qwen)
        self.now += self.start_delay
        self.events.clear()

    def _spawn(self, plist):
        data = plistlib.loads(plist.read_bytes())
        argv = data["ProgramArguments"]
        argv = argv[argv.index("--") + 1:] if "--" in argv else argv
        self.pid += 1
        if "--profile" in argv:
            config = json.loads(Path(argv[argv.index("--profile") + 1]).read_text())
            model, opened = config["served"], config["files"]
        else:
            model, opened = argv[argv.index("--alias") + 1], [argv[argv.index("-m") + 1]]
        self.groups = {pid: row for pid, row in self.groups.items() if self.alive(pid)}
        process = SimpleNamespace(pid=self.pid, argv=argv, model=model, opened=opened, started=int(self.now),
                                  ready=self.now + self.start_delay, ends=None, leader=True)
        self.groups[self.pid] = process
        self.job = [data["Label"], plist, process]
        self.events.append(("start", self.name(plist, model), self.now))
        return process

    def name(self, plist, model):
        return "Q" if plist == self.qwen else Path(
            plistlib.loads(plist.read_bytes())["ProgramArguments"][3]).stem

    def login(self):
        """The Mac restarted: every process ended, and only the LaunchAgent came back."""
        self.groups, self.job = {}, None
        self.events.clear()
        self._spawn(self.qwen)
        self.now += 60

    def put_back(self, path):
        """The same contents in a new file, long after the running process opened the old one."""
        body = path.read_bytes()
        path.unlink()
        path.write_bytes(body)
        self.job[2].started = int(time.time()) - 3600       # real file times cannot be moved, the start can
        record = self.record()
        record["group"]["started"] = self.job[2].started
        (self.root / "restore.json").write_text(json.dumps(record))

    def crash(self, *, children=False):
        """The server ends while its job stays registered."""
        process = self.job[2]
        process.leader, self.job[2] = False, None
        process.ends = None if children else self.now

    def reuse(self, pid):
        """An unrelated program that got the number of a process that ended."""
        self.now += 1000
        self.groups[pid] = SimpleNamespace(pid=pid, argv=["other"], model=None, opened=[], started=int(self.now),
                                           ends=None, leader=True)

    def alive(self, group):
        process = self.groups.get(group)
        return process is not None and (process.ends is None or self.now < process.ends)

    @property
    def loaded(self):
        return self.name(self.job[1], None) if self.job and self.job[2] else None

    def listener(self):
        process = self.job and self.job[2]
        return process if process and process.model not in self.never_ready and self.now >= process.ready else None

    # ---- what the program sees ----

    def point(self, name):
        """A moment at which the process under test can be killed."""
        self.points += 1
        if self.points == self.kill_at:
            raise Killed(name)

    def run(self, *args):
        text, code = "", 0
        command = [part for part in args if not part.startswith(("LC_ALL", "TZ"))]
        command = command[1:] if command[0] == "/usr/bin/env" else command
        if command[0] == "/bin/launchctl":
            text, code = self._launchctl(*command[1:])
        elif command[0] == "/usr/sbin/sysctl":
            if "sysctl" in self.unreadable:
                return SimpleNamespace(returncode=1, stdout="", stderr="")
            text = "\n".join(self.hardware) + "\n" if "hw.model" in command else f"{self.pressure}\nvfs total = 9999.00M  used = {self.swap / 1024**2:.2f}M  free = 1.00M\n"
        elif command[0] == "/bin/ps" and "pgid=,rss=" in command:
            if "rss" in self.unreadable:
                raise subprocess.TimeoutExpired("ps", 20)
            text = "".join(f"{pid} {self.rss.get(row.model, 1000)}\n" for pid, row in list(self.groups.items())
                           if self.alive(pid))
        elif command[0] == "/bin/ps":
            if "ps" in self.unreadable:
                raise subprocess.TimeoutExpired("ps", 20)
            if "-axww" in command:
                # The children of a server whose first process ended keep its group and its arguments.
                rows = [(row.pid if row.leader else row.pid + 50000, row.pid, int(self.now - row.started), " ".join(row.argv))
                        for row in self.groups.values() if self.alive(row.pid)]
                text = "".join(f"{pid:5} {group:5} {age // 3600:02}:{age // 60 % 60:02}:{age % 60:02} {args}\n"
                               for pid, group, age, args in [(1, 1, 9999, "/sbin/launchd"), *rows])
                return SimpleNamespace(returncode=0, stdout=text, stderr="")
            process = self.groups.get(int(command[-1]))
            if process is None or not process.leader or not self.alive(process.pid):
                code = 1
            elif "lstart=" in command:
                text = time.strftime("%a %b %d %H:%M:%S %Y\n", time.gmtime(process.started))
            else:
                age = int(self.now - process.started)
                text = f"{age // 3600:02}:{age // 60 % 60:02}:{age % 60:02} {' '.join(process.argv)}\n"
        elif command[0] == "/usr/sbin/lsof" and "-g" in command:
            process = self.groups[int(command[command.index("-g") + 1])]
            text = f"p{process.pid}\n"
            for path in process.opened:
                info = os.stat(path)
                text += f"ftxt\ntREG\nD{hex(info.st_dev)}\ns{info.st_size}\ni{info.st_ino}\nn{path}\n"
        elif command[0] == self.engine and "--plan" in command:
            pass
        else:
            raise AssertionError(f"unexpected command {command}")
        return SimpleNamespace(returncode=code, stdout=text, stderr="")

    def _launchctl(self, action, *rest):
        if action == "print":
            if not self.job or rest[0] != f"{sw.DOMAIN}/{self.job[0]}":
                return "", 113
            state = f"\tstate = running\n\tpid = {self.job[2].pid}\n" if self.job[2] else "\tstate = not running\n"
            return f"\tpath = {self.job[1]}\n{state}", 0
        self.point(f"before {action}")
        if action == "bootout":
            assert self.job and rest[0] == f"{sw.DOMAIN}/{self.job[0]}"
            process = self.job[2]
            if process and process.ends is None:
                process.ends = self.now + self.exit_delay
                process.leader = False
                self.events.append(("end", self.name(self.job[1], process.model), process.ends))
            self.job = None
        else:
            assert action == "bootstrap" and self.job is None
            assert not [pid for pid, row in self.groups.items() if row.model and self.alive(pid)], "two models would be loaded"
            self._spawn(Path(rest[1]))
        self.point(f"after {action}")
        return "", 0

    def probe(self, path):
        process = self.listener()
        if process is None:
            raise ConnectionRefusedError
        return ({"data": [{"id": process.model}]} if path == "/v1/models" else
                [{"is_processing": self.busy, "n_ctx": 16384}])

    def getpgid(self, pid):
        if not self.alive(pid):
            raise ProcessLookupError
        return pid

    def owns_port(self, pid):
        process = self.listener()
        return not self.foreign and process is not None and process.pid == pid

    def sleep(self, seconds):
        self.now += seconds
        self.on_sleep()

    def write(self, path, writer, *args, **kwargs):
        self.point("before a write")
        if self.fail_save is not None and str(path).endswith("restore.json"):
            self.fail_save -= 1
            if self.fail_save < 0:
                raise OSError(errno.ENOSPC, "synthetic")
        self._need_space(Path(path))
        self.atomic_write(path, writer, *args, **kwargs)
        self.point("after a write")

    def _need_space(self, path):
        if self.full and path.is_relative_to(self.root):
            raise OSError(errno.ENOSPC, "synthetic")

    def write_text(self, path, *args, **kwargs):
        """Path.write_text: a full disk leaves an empty file, and ``retiring`` bears the time of the fake clock."""
        noted = path.parent == self.root and path.name.startswith("retiring")
        if noted:
            self.point("before the group is noted")
        if self.full and path.is_relative_to(self.root):
            path.write_bytes(b"")
        self._need_space(path)
        written = self.real_write_text(path, *args, **kwargs)
        if noted:
            os.utime(path, (self.now, self.now))
            self.point("after the group is noted")
        return written

    def _patch(self, monkeypatch):
        monkeypatch.setenv("HOME", str(self.home))
        clock = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now, sleep=self.sleep,
                                strptime=time.strptime)
        for module in (sw, lc, moves):
            monkeypatch.setattr(module, "time", clock)
        for module in (sw, llm_operation):
            monkeypatch.setattr(module, "ROOT", self.root)
        monkeypatch.setattr(mcs_util, "HOME", str(self.data.parent))
        monkeypatch.setattr(runtime_entry, "control_root", lambda _home=None: self.home / "no-control-root")
        monkeypatch.setattr(sw, "run", self.run)
        monkeypatch.setattr(sw, "probe", self.probe)
        monkeypatch.setattr(sw, "owns_port", self.owns_port)
        monkeypatch.setattr(sw, "vacant", lambda: not self.foreign and self.listener() is None)
        monkeypatch.setattr(sw, "group_alive", self.alive)
        monkeypatch.setattr(sw.os, "getpgid", self.getpgid)
        monkeypatch.setattr(sw.shutil, "disk_usage", lambda _path: SimpleNamespace(free=100 * GIB))
        monkeypatch.setattr(cloud_backlog_pool, "memory_headroom",
                            lambda: None if "headroom" in self.unreadable else self.headroom)
        self.atomic_write = safe_io.atomic_write
        monkeypatch.setattr(safe_io, "atomic_write", self.write)
        self.real_write_text = Path.write_text
        monkeypatch.setattr(Path, "write_text", lambda path, *args, **kwargs: self.write_text(path, *args, **kwargs))

    # ---- what a test asks ----

    def record(self):
        path = self.root / "restore.json"
        return json.loads(path.read_text()) if path.exists() else None

    def starts(self):
        return [name for kind, name, _at in self.events if kind == "start"]

    def assert_one_at_a_time(self):
        """Every start comes no earlier than the end of what ran before it."""
        ended = None
        for kind, _name, at in self.events:
            if kind == "start":
                assert ended is None or ended <= at
            else:
                ended = at


def reason(call, *args, **kwargs):
    """The code a call is refused with."""
    try:
        call(*args, **kwargs)
    except sw.Refused as refusal:
        assert re.match(r"llm_[a-z_]+: ", str(refusal))
        return refusal.code
    raise AssertionError("not refused")
