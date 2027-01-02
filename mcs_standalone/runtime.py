"""Own scheduled jobs and workers, draining active jobs before a host restart."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import errno
import fcntl
import json
import safe_io
import math
import os
from pathlib import Path
import plistlib
import re
import signal
import select
import sys
import stat
import subprocess
import time
import threading
import uuid

import runtime_entry
import update_journal
import worker_process
from run_log_install import current_helper, helper_path, LogInstallError
from xml.sax.saxutils import escape

from mcs_runtime import python_executable
from notify_spool import RECOVER_INTERVAL_S
from scheduled_jobs import (CRON_TIMEOUT_S, TIMEOUT_PERL, calendar_entries,
                            configured_cron_jobs, latest_calendar_slots, render_template)
from writer_lock import UPDATE_MARKER_NAME
from safe_io import atomic_write
from adapters.common.commands import NativeAdmission
from adapters.common.worker import await_settled

from . import config, service
from .restart_coordination import RestartCoordination
from .host import DeliveryAdmission, log

REPO = Path(__file__).resolve().parents[1]
BACKGROUND = {"extract-0": "ai.mcs.extract-drainer", "extract-2": "ai.mcs.extract-drainer-2",
              "extract-night": "ai.mcs.extract-drainer-night"}
COMMANDS = {"cmd": "local.mcs-cmd", "cmd_int": "local.mcs-int"}
# Restore witnesses whose hold run_check itself resolves (notify_spool.restore_writer_hold).
RESTORE_OWNERS = ("mcs_update", "mcs_recover")

# Crash restarts back off exponentially (30 s doubling) up to this cap, for
# child jobs and for the Slack/Discord connector alike; a success resets it.
RESTART_BACKOFF_S = 30
BACKOFF_CAP_S = 1800
# A connector or resident child that stayed up this long ended for a new
# reason: its failure streak starts over instead of continuing to grow the
# backoff or reporting an outage that has recovered.
CONNECTOR_STABLE_S = 600
# The status file is rewritten when its content changes and otherwise as a
# heartbeat well inside service.STATUS_TTL (15 s).
HEARTBEAT_S = 5
# A restart drain waits for running scheduled jobs at most this long, then
# stops them (they are lock-safe and caught up after the restart). `update`
# and the command intakes are never interrupted.
DRAIN_CAP_S = 600
STOP_GRACE_S = 10
# The connector and its accepted work get this long once owned children end.
CONNECTOR_DRAIN_S = 30
# Child work gets the drain cap plus its TERM/KILL grace, then the connector
# its 30 s. Past this one deadline the process must abandon stuck owned work
# rather than keep standalone.lock forever.
DRAIN_TOTAL_CAP_S = DRAIN_CAP_S + STOP_GRACE_S + CONNECTOR_DRAIN_S
# While a child the drain never interrupts is alive, the deadline moves to the
# update's own CRON_TIMEOUT_S bound instead (cmd/cmd_int have no wrapper: this
# is their only bound). It stays inside the service stop timeout (3660 s).
UNINTERRUPTED_DRAIN_CAP_S = CRON_TIMEOUT_S + STOP_GRACE_S + CONNECTOR_DRAIN_S
# A marker without its live writer is re-checked at most this often.
MARKER_PROBE_S = 60
SCHEDULE_FILE = "standalone-schedule.json"
# Missed calendar slots are looked up this far back (daily jobs included).
CATCHUP_WINDOW_MIN = 24 * 60
# The collection and the durable drain each need run.lock for a whole run. Started
# together, one of them only spends its bounded lock wait and ends not started, so
# a slot of either stays pending while the other runs.
COLLECTION, DRAIN = "mcs_check", "mcs_deep"
# A slot is held at most this long after the other job started: that job's lock wait
# (run_check.LOCK_WAIT_S) plus its run cap (RUN_DEADLINE_S), restated here and pinned
# by a test. The drain allows one more lock wait for a collection that closes past its
# cap. Later the other job is taken as wedged: this one starts, and its own bounded
# lock wait and failure count apply as for any other writer.
HOLD_S = {COLLECTION: 150 + 480, DRAIN: 150 + 480 + 150}
_CODE = re.compile(r"[a-z][a-z0-9_:.-]{0,63}")


def _is_background(job) -> bool:
    """A drainer or the LINE WORKS connector: stopped, never waited on, when orphaned."""
    return job in BACKGROUND or job == "lineworks"


def _backoff(failures):
    return min(RESTART_BACKOFF_S * 2 ** max(failures - 1, 0), BACKOFF_CAP_S)


def _error_code(exc):
    """A fixed code for a connector end: codes as raised, else the type name."""
    text = str(exc)
    return text if _CODE.fullmatch(text) else type(exc).__name__


def _credential_file(root, transport):
    """Lock-free stat signature of the private credentials JSON; no secret is read.

    A waiting connector polls this every tick, so it must not take the
    credential gate's shared lock that `init` needs exclusively. `.env` is
    deliberately not watched: `mcs setup init` saves it first and then runs
    `mcs_standalone init --yes` to import it into this JSON under that
    exclusive lock, and a connector reconnecting on the `.env` change would
    hold the shared lock and make the import fail as sender_busy."""
    try:
        path = config.credentials_path(root, transport)
    except ValueError:
        return None
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def _try_lock(path, *, require_known=False):
    fd = None
    retained = False
    try:
        fd = safe_io.open_lock_file(path)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise OSError(errno.EPERM, "standalone_lock_invalid")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        retained = True
        return fd
    except BlockingIOError:
        return None
    except OSError:
        if require_known:
            raise
        return None
    finally:
        if fd is not None and not retained:
            os.close(fd)


IDENTITY_BYTES = 16384
IDENTITY_TIMEOUT_S = 5.0
IDENTITY_RETRY_S = 30.0


def _drain_probe_stdout(probe, process) -> None:
    """Read what the identity probe wrote so far, up to one byte past the cap."""
    try:
        room = IDENTITY_BYTES + 1 - len(probe["raw"])
        if room > 0:
            probe["raw"].extend(os.read(process.stdout.fileno(), room))
    except BlockingIOError:
        pass
    except OSError:
        probe["discard"] = True


def _process_args(pid):
    """Read bounded ps output only inside the isolated identity worker."""
    child = None
    try:
        child = subprocess.Popen(["/bin/ps", "-ww", "-o", "ppid=", "-o", "args=", "-p", str(pid)],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        os.set_blocking(child.stdout.fileno(), False)
        raw = bytearray()
        until = time.monotonic() + 4.0
        while time.monotonic() < until:
            try:
                chunk = os.read(child.stdout.fileno(), IDENTITY_BYTES + 1 - len(raw))
            except BlockingIOError:
                chunk = None
            if chunk:
                raw.extend(chunk)
                if len(raw) > IDENTITY_BYTES:
                    return None
            elif chunk == b"" and child.poll() is not None:
                parts = raw.decode("utf-8", errors="strict").strip().split(None, 1)
                return ((int(parts[0]), parts[1]) if child.returncode == 0
                        and len(parts) == 2 and parts[0].isdigit() else None)
            select.select([child.stdout], [], [], min(0.05, max(0, until - time.monotonic())))
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None
    finally:
        if child is not None:
            if child.poll() is None:
                with suppress(OSError):
                    child.kill()
            with suppress(subprocess.SubprocessError):
                worker_process.reap_worker(child, discard_timeout=0.1)
    return None


def _is_orphan(pid, argv, owner_pid, starting_argv=None):
    found = _process_args(pid)
    if found is None:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
        return None
    if (found[0] != owner_pid and starting_argv is not None
            and found[1] == " ".join(starting_argv)):
        # The verified helper has not execed yet: neither duplicate nor signal it.
        return None
    return found[0] != owner_pid and found[1] == " ".join(argv)


def _identity_worker():
    """Probe and optionally signal one exact process; never load host state or credentials."""
    raw = sys.stdin.buffer.read(IDENTITY_BYTES + 1)
    request = json.loads(raw)
    required = {"pid", "argv", "operation", "generation", "owner_pid"}
    if not isinstance(request, dict) or set(request) not in (required, required | {"starting_argv"}):
        raise ValueError("identity_request_invalid")
    pid, argv, operation = request["pid"], request["argv"], request["operation"]
    if (len(raw) > IDENTITY_BYTES or type(pid) is not int or not 1 < pid < 2**31
            or type(request["owner_pid"]) is not int or not 1 < request["owner_pid"] < 2**31
            or not isinstance(request["generation"], str)
            or re.fullmatch("[0-9a-f]{32}", request["generation"]) is None
            or not isinstance(argv, list) or not argv
            or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
            or operation is not None and (type(operation) is not int
                or operation not in (signal.SIGTERM, signal.SIGKILL))):
        raise ValueError("identity_request_invalid")
    starting = request.get("starting_argv")
    if starting is not None:
        if (not isinstance(starting, list) or len(starting) != len(argv) + 7
                or not all(isinstance(arg, str) and "\0" not in arg for arg in starting)
                or starting[1:2] != ["-I"] or starting[3:5] != ["exec", "--data-dir"]
                or starting[6:7] != ["--"] or starting[7:] != argv):
            raise ValueError("identity_request_invalid")
        identity = _is_orphan(pid, argv, request["owner_pid"], starting)
    else:
        identity = _is_orphan(pid, argv, request["owner_pid"])
    sent = False
    if identity is True and operation is not None:
        try:
            os.kill(pid, operation)
            sent = True
        except ProcessLookupError:
            identity = False
        except OSError:
            pass
    print(json.dumps({"generation": request["generation"], "pid": pid,
                      "identity": identity, "sent": sent}))


class _Adopted:
    """Track an orphan; identity checks and signals belong to the bounded worker."""
    def __init__(self, pid, argv):
        self.pid, self.argv = pid, argv
        self.ended = False
        self.operation = None

    def poll(self):
        if not self.ended:
            try:
                os.kill(self.pid, 0)
            except ProcessLookupError:
                self.ended = True
            except OSError:
                pass
        return 0 if self.ended else None

    def terminate(self):
        self.operation = signal.SIGTERM

    def kill(self):
        self.operation = signal.SIGKILL


class Runtime(RestartCoordination):
    def __init__(self, root, cfg):
        self.root = Path(root).expanduser().resolve()
        self.data = self.root / "data"
        self.cfg = cfg
        self.generation = uuid.uuid4().hex
        self.native_admission = NativeAdmission()
        self.delivery_admission = DeliveryAdmission()
        self._delivery_identity = None
        self._reservation_owner_thread = threading.get_ident()
        self._restart_reservation = None
        self._restart_reservation_uncertain = False
        self._restart_carrier = None
        self._restart_execution_owner = None
        self._planning_host_fd = None
        self._support_restart = None
        self._restart_signal_seen = False
        self.started_at = time.time()
        self.children = {}
        self.orphan_candidates = {}
        self.identity_probe = None
        self.identity_due = {}
        self.identity_operation = {}
        self.identity_after = ""
        self.retry_at = {}
        # job -> last exit code/time, last success and consecutive failed exits
        # (one row per configured job, so bounded): a crash loop is visible in status
        self.exits = {}
        # Command inbox names drained by the last successful run; None after a failure.
        self.drained = {}
        self.last_minute = None
        self.restarting = False
        self.restart_since = None
        self.marker = None
        # Last calendar slot per job, or one second before a pending first slot.
        self.fired, self.inflight = self._load_fired()
        self.due = {}
        self.skipped = {}
        self.deferred = {}
        self.connector = {"state": "off", "failures": 0, "failing_since": None,
                          "last_error": None, "retry_at": None, "started_at": None}
        self.status_body = None
        self.status_written = None
        self.write_error = {}
        subs = {"PYTHON": python_executable(cfg, root=self.root), "REPO": str(REPO),
                "DATA": str(self.data), "RUNTIME_HOME": str(self.root)}
        self.argv = {}
        for job, label in {**BACKGROUND, **COMMANDS}.items():
            text = (REPO / "deployment/launchagents" / (label + ".plist")).read_text()
            argv = plistlib.loads(render_template(
                text, {k: escape(v) for k, v in subs.items()}).encode())["ProgramArguments"]
            # Reuse the independent exec helper when starting owned children.
            # Retain original argv here for post-exec orphan identity and TERM checks.
            if argv[1:2] == ["-I"] and argv[3:5] == ["exec", "--data-dir"] and argv[6:7] == ["--"]:
                argv = argv[7:]
            self.argv[job] = argv
        if (cfg.get("notify") or {}).get("interactive") == "lineworks":
            self.argv["lineworks"] = [subs["PYTHON"], "-m", "lineworks_adapter", "run",
                                      "--root", str(self.root)]
        self.schedules = []
        for _, schedule, script in configured_cron_jobs(cfg):
            job = "update" if script == "mcs_update.sh" else script.removesuffix(".sh")
            self.argv[job] = ["/usr/bin/perl", "-e", TIMEOUT_PERL, str(CRON_TIMEOUT_S),
                              "/bin/bash", str(self.root / "scripts" / script)]
            self.schedules.append((job, calendar_entries(schedule)))

    # ---------------------------------------------------------------- files

    def _write_failed(self, name, exc):
        code = errno.errorcode.get(exc.errno, "unknown") if isinstance(exc, OSError) else "unknown"
        if self.write_error.get(name) != code:
            # Logged once per distinct failure: a full disk must not crash-loop
            # the host or fill its own log.
            self.write_error[name] = code
            log("state_write_failed", file=name, code=code)

    def _write_ok(self, name):
        if self.write_error.pop(name, None) is not None:
            log("state_write_recovered", file=name)

    def _write_state(self, name, body) -> bool:
        """Replace one private state file with JSON; a failure is logged, never raised."""
        try:
            atomic_write(str(self.data / name),
                         lambda stream: json.dump(body, stream), mode=0o600)
        except OSError as exc:
            self._write_failed(name, exc)
            return False
        self._write_ok(name)
        return True

    def _load_fired(self):
        """(fired, inflight): the newest slot fired per job, and for a slot
        whose run has not been seen to end, the mark to restore if it never
        does (the host was killed with it)."""
        def stamps(rows):
            return {job: stamp for job, stamp in rows.items()
                    if isinstance(job, str) and type(stamp) in (int, float) and math.isfinite(stamp)}
        try:
            raw = safe_io.read_private_bytes(self.data / SCHEDULE_FILE, 65536)
            value = json.loads(raw)
            fired = stamps(value["fired"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return {}, {}
        try:
            return fired, stamps(value.get("inflight") or {})
        except (TypeError, AttributeError):
            return fired, {}

    def _save_fired(self):
        self._write_state(SCHEDULE_FILE, {"v": 1, "fired": self.fired, "inflight": self.inflight})

    def _publish_status(self, now, updating):
        body = {"pid": os.getpid(), "generation": self.generation, "started_at": self.started_at,
                "update_in_progress": updating,
                "update_marker": dict(self.marker) if self.marker else None,
                "restarting": self.restarting,
                "restart_reservation": ("uncertain" if self._restart_reservation_uncertain
                                        else "active" if self._restart_reservation is not None else None),
                "children": {
                    **{job: {"pid": pid, "kind": "background" if _is_background(job) else "core",
                             "state": "orphan_identity_unknown"}
                       for job, pid in self.orphan_candidates.items()},
                    **{job: {"pid": row["process"].pid, "kind": row["kind"]}
                       for job, row in self.children.items()}},
                "exits": self.exits,
                "connector": {key: value for key, value in self.connector.items()
                              if key != "started_at"}}
        text = json.dumps(body, sort_keys=True)
        if text == self.status_body and self.status_written is not None \
                and 0 <= now - self.status_written < HEARTBEAT_S:
            return
        snapshot = {**json.loads(text), "updated_at": now}
        if self._write_state(service.STATUS_FILE, snapshot):
            self.status_body, self.status_written = text, now

    # ------------------------------------------------------------- children

    def start(self, job, kind, now, pending=None):
        # A failed start earlier in this tick requested a restart: start nothing more.
        if (self.restarting or self._restart_reservation is not None or self._restart_reservation_uncertain
                or job in self.children or job in self.orphan_candidates
                or now < self.retry_at.get(job, 0)):
            return
        try:
            helper = current_helper(self.root, installed=helper_path)
            entry = runtime_entry.current()
            child = subprocess.Popen(
                [sys.executable,
                 "-I", helper, "exec", "--data-dir", str(self.data), "--", *self.argv[job]],
                cwd=REPO, env={**os.environ, "MCS_ROOT": str(self.root),
                               **(entry.child_env() if entry is not None else {})},
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True, pass_fds=entry.pass_fds() if entry is not None else ())
        except (OSError, LogInstallError):
            self.restarting = True
            log("child_start_failed", job=job)
            return
        self.children[job] = {"process": child, "kind": kind, "stopping_at": None,
                              "pending": pending, "started_at": now}
        log("child_started", job=job)

    def adopt_orphans(self, now=None):
        """Children of a host that was killed (SIGKILL, crash) outlive it under
        launchd's AbandonProcessGroup. Verified leftovers are taken back: a
        resident worker is stopped and started fresh, a core job is waited
        for so it never runs twice."""
        now = time.time() if now is None else now
        try:
            raw = safe_io.read_private_bytes(self.data / service.STATUS_FILE,
                                        1024 * 1024)
            previous = json.loads(raw)
            rows = previous["children"]
            if previous.get("pid") == os.getpid() or not isinstance(rows, dict):
                return
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return
        for job, row in rows.items():
            pid = row.get("pid") if isinstance(row, dict) else None
            if job not in self.argv or job in self.children or type(pid) is not int or pid <= 1:
                continue
            self.orphan_candidates[job] = pid

    def _identity_result(self, probe, result, now):
        job, pid = probe["job"], probe["pid"]
        child = (self.children.get(job) or {}).get("process")
        pending = self.orphan_candidates.get(job) == pid
        if (probe["generation"] != self.generation or self.argv.get(job) != probe["argv"]
                or not pending and not (isinstance(child, _Adopted) and child.pid == pid)):
            return
        identity = result.get("identity") if (result.get("pid") == pid
                    and result.get("generation") == self.generation) else None
        if identity is not True and identity is not False:
            identity = None
        self.identity_due[job] = time.monotonic() + IDENTITY_RETRY_S
        if pending and identity is not None:
            del self.orphan_candidates[job]
            if identity is True:
                kind = "background" if _is_background(job) else "core"
                child = _Adopted(pid, self.argv[job])
                self.children[job] = {"process": child, "kind": kind, "pending": None,
                                      "adopted": True, "stopping_at": None}
                if job in self.inflight:
                    self.children[job]["unfired"] = self.inflight[job]
                if kind == "background":
                    child.terminate()
                log("orphan_adopted", job=job, action="stop" if kind == "background" else "wait")
        if isinstance(child, _Adopted):
            if identity is False:
                child.ended = True
            elif identity is True and result.get("sent") is True:
                row = self.children[job]
                if probe["operation"] == signal.SIGTERM and row["stopping_at"] is None:
                    row["stopping_at"] = now
                if child.operation == probe["operation"]:
                    child.operation = None
        self.recover_inflight()

    def _poll_identity(self, now):
        probe = self.identity_probe
        if probe is None:
            return
        process = probe["process"]
        if not probe["discard"]:
            if probe["input"]:
                try:
                    written = os.write(process.stdin.fileno(), probe["input"])
                    del probe["input"][:written]
                except BlockingIOError:
                    pass
                except OSError:
                    probe["discard"] = True
                if not probe["input"]:
                    with suppress(OSError):
                        process.stdin.close()
            _drain_probe_stdout(probe, process)
        if (probe["discard"] or len(probe["raw"]) > IDENTITY_BYTES
                or time.monotonic() - probe["started"] >= IDENTITY_TIMEOUT_S):
            probe["discard"] = True
            if process.poll() is None:
                with suppress(OSError):
                    os.killpg(process.pid, signal.SIGKILL)
        if process.poll() is None:
            return
        # A killed probe may leave an uninterruptible ps in its session. Do not
        # launch another probe until that group is gone; a reaped leader never authorizes a signal.
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            pass
        except OSError:
            return
        else:
            return
        # A child can finish between the nonblocking read and poll; drain its final bytes.
        if not probe["discard"]:
            _drain_probe_stdout(probe, process)
        self.identity_probe = None
        worker_process.close_worker_pipes(process)
        try:
            result = (json.loads(probe["raw"]) if not probe["discard"]
                      and len(probe["raw"]) <= IDENTITY_BYTES and process.returncode == 0 else {})
            if not isinstance(result, dict):
                result = {}
        except (ValueError, UnicodeError):
            result = {}
        self._identity_result(probe, result, now)

    def _start_identity(self):
        if self.identity_probe is not None:
            return
        targets = {job: (pid, signal.SIGTERM if _is_background(job) else None)
                   for job, pid in self.orphan_candidates.items()}
        targets.update({job: (row["process"].pid, row["process"].operation)
                        for job, row in self.children.items()
                        if isinstance(row["process"], _Adopted) and not row["process"].ended})
        for job in sorted(targets, key=lambda name: (name <= self.identity_after, name)):
            pid, operation = targets[job]
            if (time.monotonic() < self.identity_due.get(job, 0)
                    and self.identity_operation.get(job) == operation):
                continue
            self.identity_after = job
            self.identity_operation[job] = operation
            request = {"pid": pid, "argv": list(self.argv[job]), "operation": int(operation) if operation else None,
                       "generation": self.generation, "owner_pid": os.getpid()}
            try:
                helper = current_helper(self.root, installed=helper_path)
                request["starting_argv"] = [sys.executable, "-I", helper, "exec", "--data-dir",
                                            str(self.data), "--", *self.argv[job]]
            except (OSError, LogInstallError):
                # Without verified startup identity, hold the candidate rather than clear it.
                self.identity_due[job] = time.monotonic() + IDENTITY_RETRY_S
                return
            code = ("import sys; sys.path.insert(0,sys.argv[1]); "
                    "sys.path.insert(0,sys.argv[1]+'/mcs'); import _mcs_path; "
                    "from mcs_standalone.runtime import _identity_worker; _identity_worker()")
            raw = json.dumps(request).encode()
            if len(raw) > IDENTITY_BYTES:
                self.identity_due[job] = time.monotonic() + IDENTITY_RETRY_S
                return
            try:
                process = subprocess.Popen([sys.executable, "-I", "-c", code, str(REPO)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, start_new_session=True)
            except OSError:
                self.identity_due[job] = time.monotonic() + IDENTITY_RETRY_S
                return
            self.identity_probe = {**request, "job": job, "process": process,
                                   "started": time.monotonic(), "raw": bytearray(),
                                   "input": bytearray(raw), "discard": False}
            try:
                os.set_blocking(process.stdin.fileno(), False)
                os.set_blocking(process.stdout.fileno(), False)
            except OSError:
                self.identity_probe["discard"] = True
                with suppress(OSError):
                    os.killpg(process.pid, signal.SIGKILL)
            return

    def recover_inflight(self):
        """A slot whose run outlived neither the host nor as an adopted
        orphan was cut short by an abrupt shutdown: keep it pending so it
        is caught up (after adopt_orphans)."""
        lost = [job for job in self.inflight
                if job not in self.children and job not in self.orphan_candidates]
        for job in lost:
            self.fired[job] = self.inflight.pop(job)
            log("slot_interrupted", job=job)
        if lost:
            self._save_fired()

    def _ended(self, job, row, code, now, updating):
        del self.children[job]
        if self.inflight.pop(job, None) is not None:
            self._save_fired()
        prev = self.exits.get(job) or {}
        if row.get("adopted"):
            # The exit status of a process we did not start is unknown.
            self.exits[job] = {**prev, "last_exit": None, "ended_at": now}
            self.retry_at[job] = now
            log("child_ended", job=job, code=None, adopted=True)
            return
        failures = prev.get("failures", 0) + 1 if code else 0
        if updating and not row.get("restore_hold"):
            backoff = 0
        elif code == 0:
            # Card/approval intake is local and cheap: match launchd's 10 s throttle
            # after success. `cmd` contacts MCS, so it keeps the 30 s backoff.
            backoff = 10 if job == "cmd_int" else RESTART_BACKOFF_S
        else:
            backoff = _backoff(failures)
        self.retry_at[job] = now + backoff
        self.drained[job] = row.get("pending") if code == 0 else None
        self.exits[job] = {"last_exit": code, "ended_at": now, "failures": failures,
                           "last_ok_at": now if code == 0 else prev.get("last_ok_at")}
        log("child_ended", job=job, code=code, failures=failures, retry_in=backoff)

    def _child_running(self, job, row, now):
        """A resident child that stayed up ends its failure streak, as the connector's does.

        Its exit is the only other reset; a recovered LINE WORKS adapter never
        exits, so the streak would keep reporting it as failing."""
        prev = self.exits.get(job)
        started = row.get("started_at")
        if (row["kind"] == "background" and prev and prev.get("failures")
                and started is not None and now - started >= CONNECTOR_STABLE_S):
            self.exits[job] = {**prev, "failures": 0}
            log("child_stable", job=job)

    def _lineworks_registered(self):
        """Start LINE WORKS only once `lineworks_adapter init` saved its credentials file.

        `run` lets the host start before init (first day); a child that only
        fails on the missing file would back off up to BACKOFF_CAP_S and count
        as failing. Until the file appears it waits uncounted, then starts on
        the next tick. A present but invalid file still runs and backs off.
        Lock-free lstat only: the adapter reads it under the credential gate."""
        if "lineworks" not in self.argv:
            return False
        from adapters.lineworks.config import credentials_path
        if os.path.lexists(credentials_path(self.root)):
            return True
        self.retry_at.pop("lineworks", None)
        return False

    def _should_stop(self, job, row, now, updating):
        if row["stopping_at"] is not None:
            return True
        if row["kind"] == "background":
            return updating or self.restarting
        return (self.restarting and self._interruptible(job)
                and now - self.restart_since >= DRAIN_CAP_S)

    def _interruptible(self, job):
        """A restart drain may stop this job; `update` and the command intakes run to the end."""
        return _is_background(job) or (job in self.scheduled and job != "update")

    def drain_hold_until(self, started):
        """Monotonic time a restart drain started at `started` waits for owned
        children: the common cap, or the uninterrupted cap (less the
        connector's share) while an uninterruptible child is alive."""
        alive = (*self.children, *self.orphan_candidates)
        if all(self._interruptible(job) for job in alive):
            return started + DRAIN_TOTAL_CAP_S
        return started + UNINTERRUPTED_DRAIN_CAP_S - CONNECTOR_DRAIN_S

    @property
    def scheduled(self):
        return {job for job, _ in self.schedules}

    # --------------------------------------------------------------- update

    def _updating(self, now):
        """The update marker pauses every job while its writer lives. A marker
        left without one (no update.lock holder, empty journal) is an orphan:
        it is cleared under the updater's own locks, exactly as recovery does.
        A marker kept by an unfinished journal stays: recovery owns it."""
        path = self.data / UPDATE_MARKER_NAME
        try:
            since = os.lstat(path).st_mtime
        except FileNotFoundError:
            self.marker = None
            try:
                import notify_spool
                return notify_spool.restore_writer_hold(str(self.data)) is not None
            except Exception:
                return True
        except OSError:
            since = now
        if self.marker is None:
            self.marker = {"since": since, "state": "present", "probed_at": None}
            log("update_marker_seen")
        marker = self.marker
        if "update" in self.children:
            marker["state"] = "updating"
            return True
        probed = marker["probed_at"]
        if now - marker["since"] < MARKER_PROBE_S or (
                probed is not None and 0 <= now - probed < MARKER_PROBE_S):
            return True
        marker["probed_at"] = now
        verdict = self._probe_marker(path)
        if verdict == "orphan_cleared":
            log("update_marker_orphan_cleared", age_s=int(now - marker["since"]))
            self.marker = None
            return False
        if verdict != marker["state"]:
            log("update_marker_held", state=verdict, age_s=int(now - marker["since"]))
        marker["state"] = verdict
        return True

    def _probe_marker(self, path):
        update_fd = _try_lock(self.data / "update.lock")
        if update_fd is None:
            return "updater_alive"
        try:
            run_fd = _try_lock(self.data / "run.lock")
            if run_fd is None:
                return "run_busy"
            try:
                state = update_journal.load_state(self.data / "update_state.json")
                if state.get("_corrupt"):
                    return "journal_unreadable"
                if state.get("applying") or state.get("stages"):
                    return "journal_pending"
                try:
                    import notify_spool
                    held = notify_spool.restore_writer_hold(str(self.data))
                except (ImportError, AttributeError):
                    # Cannot verify the restore witness: an empty journal
                    # is not proof the updater's restore hold is done.
                    return "journal_unreadable"
                if held is not None:
                    return "journal_pending"
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                except OSError:
                    return "marker_unremovable"
                return "orphan_cleared"
            finally:
                os.close(run_fd)
        finally:
            os.close(update_fd)

    # ------------------------------------------------------------- schedule

    def _held_by(self, job, now):
        """The running job that keeps this slot of `job` pending, or None."""
        other = {COLLECTION: DRAIN, DRAIN: COLLECTION}.get(job)
        if other not in self.children and other not in self.orphan_candidates:
            return None
        # A job left by the previous host started before this host did.
        started = self.children.get(other, {}).get("started_at", self.started_at)
        return other if 0 <= now - started < HOLD_S[job] else None

    def _drain_overtaken(self):
        """Whether a collection of a later slot started while a drain slot was pending.

        Read from the saved marks and the calendar, so it holds across a restart:
        the newest drain slot before the last collection's has not been fired."""
        minute, second = divmod(self.fired[COLLECTION], 60)
        if second:
            # Only calendar slots start on a minute boundary. A first slot's
            # pending mark (slot - 1) can also be restored after an interruption.
            return False
        entries = [row for row in self.schedules if row[0] == DRAIN]
        try:
            before = latest_calendar_slots(entries, int(minute) - 1,
                                           CATCHUP_WINDOW_MIN, time.localtime).get(DRAIN)
        except (OverflowError, OSError, ValueError):
            # A finite saved stamp can still be outside the platform clock's range.
            # Without evidence of an overtake the normal collection goes first.
            return False
        return before is not None and before > self.fired[DRAIN]

    def _due_order(self):
        """The due jobs in calendar order, with only the two lock rivals swapped if needed.

        With both pending the collection goes first, or the drain once it was overtaken."""
        jobs = list(self.due)
        if all(job in self.due and self.fired.get(job) is not None
               and self.due[job] > self.fired[job] for job in (COLLECTION, DRAIN)):
            order = (DRAIN, COLLECTION) if self._drain_overtaken() else (COLLECTION, DRAIN)
            places = sorted(jobs.index(job) for job in order)
            for place, job in zip(places, order):
                jobs[place] = job
        return jobs

    def _schedule(self, now):
        if self._restart_reservation is not None or self._restart_reservation_uncertain:
            return
        minute = int(now // 60)
        if minute != self.last_minute:
            self.last_minute = minute
            self.due = latest_calendar_slots(
                self.schedules, minute, CATCHUP_WINDOW_MIN, time.localtime)
        changed = False
        fresh = {job: minute * 60 - 1 for job in (COLLECTION, DRAIN)
                 if self.fired.get(job) is None and self.due.get(job) == minute * 60
                 and job not in self.children and job not in self.orphan_candidates}
        if fresh:
            # Pending on first sight. Saved before any start: one that is held, or not
            # reached after another job's failed start, would read as first sight again.
            # A surviving run of the job itself may be this very slot: not repeated.
            self.fired.update(fresh)
            self._save_fired()
        for job in self._due_order():
            slot = self.due[job]
            fired = self.fired.get(job)
            current = slot == minute * 60
            if fired is None and not current:
                # First sight of this job: no history to replay.
                self.fired[job] = slot
                changed = True
                continue
            if fired is not None and slot <= fired:
                continue
            if job in self.children or job in self.orphan_candidates:
                if self.skipped.get(job) != slot:
                    self.skipped[job] = slot
                    log("slot_skipped_running", job=job, slot=int(slot))
                continue
            holder = self._held_by(job, now)
            if holder is not None:
                # Leave the slot pending: it starts once `holder` has ended, or is
                # caught up after a restart.
                if self.deferred.get(job) != slot:
                    self.deferred[job] = slot
                    log("slot_deferred", job=job, slot=int(slot), reason=holder)
                continue
            if not current:
                log("slot_catchup", job=job, slot=int(slot))
            # The crash-loop backoff is for workers; a slot fires only once,
            # so a run that ended just before it must not drop it (launchd parity).
            self.retry_at.pop(job, None)
            self.start(job, "core", now)
            if self.restarting:
                break   # a failed start: the slot is caught up after the restart
            if job in self.children:
                # What to restore if the drain cap kills this run: the slot
                # must stay pending so it is caught up after the restart.
                # Never None: an unknown job past its slot reads as first sight.
                self.children[job]["unfired"] = fired if fired is not None else slot - 1
                self.inflight[job] = self.children[job]["unfired"]
            self.fired[job] = slot
            changed = True
        if changed:
            self._save_fired()

    # ----------------------------------------------------------------- tick

    def tick(self, now=None, *, draining=False):
        now = time.time() if now is None else now
        if not draining:
            self.restarting |= self._restart_requested(now)
        if self.restarting and self.restart_since is None:
            self.restart_since = now
        if self.restarting:
            self.native_admission.close()
            self.delivery_admission.close()
        # Our reservation owns update.lock; do not probe/reacquire it as an updater.
        updating = (False if self._restart_reservation is not None or self._restart_reservation_uncertain
                    else self._updating(now))
        self._poll_identity(now)
        for job, row in list(self.children.items()):
            child = row["process"]
            code = child.poll()
            if code is not None:
                self._ended(job, row, code, now, updating)
            elif self._should_stop(job, row, now, updating):
                if row["stopping_at"] is None:
                    first = not isinstance(child, _Adopted) or child.operation is None
                    child.terminate()
                    if not isinstance(child, _Adopted):
                        row["stopping_at"] = now
                    if row["kind"] == "core" and first:
                        log("drain_cap_reached", job=job)
                        if row.get("unfired") is not None:
                            # killed before it finished: keep its slot pending
                            self.fired[job] = row["unfired"]
                            self._save_fired()
                elif now - row["stopping_at"] >= STOP_GRACE_S:
                    child.kill()
            else:
                self._child_running(job, row, now)
        if (not self.restarting and not draining
                and self._restart_reservation is None and not self._restart_reservation_uncertain
                and self.native_admission.snapshot()["open"]):
            if not updating:
                for job in [*BACKGROUND, *(["lineworks"] if self._lineworks_registered() else [])]:
                    self.start(job, "background", now)
                last_pass = self.exits.get("cmd_int", {}).get("ended_at", self.started_at)
                recovery_due = now - last_pass >= RECOVER_INTERVAL_S
                self._start_commands(now, COMMANDS, ("cmd_int",) if recovery_due else ())
                self._schedule(now)
            else:
                self._start_commands(now, *self._restore_intakes(), hold=True)
        self._start_identity()
        self._publish_status(now, updating)
        if self.restarting:
            self.native_admission.close()
            self.delivery_admission.close()
        native = self.native_admission.snapshot()
        return (self.restarting and not self.children and not self.orphan_candidates
                and self.identity_probe is None and not native["queued"]
                and not native["running"] and not self.delivery_admission.snapshot()["active_passes"])

    def _start_commands(self, now, jobs, unconditional=(), *, hold=False):
        for job in jobs:
            names = {path.name for path in (self.data / job).glob("*.json")}
            if not names and job not in unconditional:
                if self.drained.get(job) is not None:
                    self.drained[job] = set()
                continue
            # A new interactive or resident-screen command after a successful run must not wait out
            # the backoff (Discord waits 20 s). Only cmd_int: `cmd` contacts MCS. Failures and
            # files left by a consent hold still wait.
            drained = self.drained.get(job)
            if job == "cmd_int" and drained is not None and names - drained:
                self.retry_at.pop(job, None)
            self.start(job, "core", now, names)
            if hold and job in self.children:
                # files a hold leaves queued must not restart it every tick
                self.children[job]["restore_hold"] = True

    def _restore_intakes(self):
        """(jobs, start-without-files) still run during an updater/recover
        restore hold. run_check limits itself there, as under Hermes launchd:
        an awaiting consent drains only ops.restore_approve from data/cmd, and
        --commands-only runs the reconcile that clears a restored marker.
        Every other hold (unreadable, journal-only, a backup restore, a live
        update) starts nothing."""
        if "update" in self.children:
            return (), ()
        try:
            import notify_spool
            root = str(self.data)
            marker = notify_spool.restore_awaiting_consent(root)
            if marker is not None:
                return ((("cmd",), ()) if marker.get("phase") == "awaiting_consent"
                        and marker.get("by") in RESTORE_OWNERS else ((), ()))
            marker = notify_spool.restore_pending(root)
            if (marker is not None and marker.get("phase") == "restored"
                    and marker.get("by") in RESTORE_OWNERS
                    and not os.path.lexists(self.data / UPDATE_MARKER_NAME)):
                return ("cmd_int",), ("cmd_int",)
        except Exception:
            pass
        return (), ()

    # ------------------------------------------------------------ connector

    def connector_started(self, now):
        self.connector.update(state="running", started_at=now, retry_at=None)
        log("connector_started", failures=self.connector["failures"])

    def connector_running(self, now):
        """A connection that stayed up ends the failure streak."""
        row = self.connector
        if row["failures"] and now - row["started_at"] >= CONNECTOR_STABLE_S:
            row.update(failures=0, failing_since=None)
            log("connector_stable")

    def connector_ended(self, task, now):
        if task.cancelled():
            code = "cancelled"
        else:
            exc = task.exception()
            code = "returned" if exc is None else _error_code(exc)
        row = self.connector
        if now - (row["started_at"] or now) >= CONNECTOR_STABLE_S:
            row.update(failures=0, failing_since=None)
        if code.endswith("_restart_required"):
            # Changed settings or credentials: reconnect with the new ones now.
            delay = 0
        else:
            row["failures"] += 1
            # Waiting for credentials to be registered is not an outage: a
            # different failure after it starts its own streak.
            if row["failing_since"] is None or (
                    row.get("last_error") == "credentials_missing" and code != "credentials_missing"):
                row["failing_since"] = now
            delay = _backoff(row["failures"])
        row.update(state="waiting", last_error=code, retry_at=now + delay, started_at=None)
        log("connector_ended", code=code, failures=row["failures"], retry_in=delay)


def _prepare_data_dir(runtime):
    """Create the private data directory and refuse a foreign or linked one."""
    runtime.data.mkdir(mode=0o700, parents=True, exist_ok=True)
    if runtime.data.is_symlink() or runtime.data.stat().st_uid != os.getuid():
        raise config.ConfigError("standalone_data_directory_invalid")
    os.chmod(runtime.data, 0o700)


def _lock_host(fd):
    """Take the single-host lock on standalone.lock, or refuse."""
    if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_uid != os.getuid():
        raise config.ConfigError("standalone_lock_invalid")
    os.fchmod(fd, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise config.ConfigError("standalone_already_running") from None


def _reap_connector(runtime, worker, now):
    """Record an ended connector task (None) or a still running one (itself)."""
    if worker is not None and worker.done():
        runtime.delivery_admission.end_connector(runtime._delivery_identity)
        runtime._delivery_identity = None
        runtime.connector_ended(worker, now)
        return None
    if worker is not None:
        runtime.connector_running(now)
    return worker


def _start_connector(runtime, root, cfg, connector, stopping):
    """Start the connector task: (credential file it waits on, task)."""
    # Taken before the connector reads: a JSON saved after this
    # point differs from it even if the connector ends first.
    waiting_file = _credential_file(root, config.interactive(cfg))
    runtime._delivery_identity = runtime.delivery_admission.begin_connector()
    worker = asyncio.create_task(connector(
        root, stopping, native_admission=runtime.native_admission,
        delivery_admission=runtime.delivery_admission,
        delivery_identity=runtime._delivery_identity))
    return waiting_file, worker


def _release_host(runtime, registered):
    """Release a held restart reservation, then restore the signal handlers."""
    try:
        if runtime._restart_reservation is not None:
            runtime.release_restart(runtime._restart_reservation["handle"])
    finally:
        for sig, previous in reversed(registered):
            signal.signal(sig, previous)


async def serve(root, cfg, connector=None, *, restart_provision=None):
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("standalone_main_thread_required")
    runtime = Runtime(root, cfg)
    _prepare_data_dir(runtime)
    fd = safe_io.open_lock_file(runtime.data / "standalone.lock")
    try:
        _lock_host(fd)
        runtime._planning_host_fd = fd
        stopping = asyncio.Event()
        registered = []
        worker = None
        drain_started = None
        held_at = None

        def hold_until(started):
            # Remember the last time an uninterruptible child held the drain.
            nonlocal held_at
            until = runtime.drain_hold_until(started)
            if until > started + DRAIN_TOTAL_CAP_S:
                held_at = time.monotonic()
            return until

        async def drain():
            """Wait for owned work under one bound, then free the singleton.

            Closing the restart transport and owned children get
            runtime.drain_hold_until: `update` and cmd/cmd_int are never
            interrupted, so while one lives that is the uninterrupted cap.
            The connector and its accepted work then share the common
            deadline, or CONNECTOR_DRAIN_S once a held child ends past it. When
            that child ended before this drain began, closing the restart transport
            shares the same CONNECTOR_DRAIN_S. Work still running at its bound is abandoned with
            os._exit so the OS frees standalone.lock."""
            started = time.monotonic() if drain_started is None else drain_started
            deadline = started + DRAIN_TOTAL_CAP_S
            if held_at is not None and held_at > deadline and hold_until(started) <= deadline:
                # The restart waited for a held child past the common deadline and it has
                # ended: the transport close starts only now, so it gets the connector's share.
                deadline = min(time.monotonic() + CONNECTOR_DRAIN_S,
                               started + UNINTERRUPTED_DRAIN_CAP_S)
            timed_out = False
            runtime.restarting = True
            runtime.native_admission.close()
            runtime.delivery_admission.close()
            try:
                closing = asyncio.create_task(runtime._close_restart_transport())
                next_tick = time.monotonic()
                try:
                    while (not closing.done() or runtime.children or runtime.orphan_candidates
                           or runtime.identity_probe):
                        hold = max(hold_until(started), deadline)
                        if time.monotonic() >= hold:
                            timed_out = True
                            break
                        if time.monotonic() >= next_tick and (
                                runtime.children or runtime.orphan_candidates or runtime.identity_probe):
                            next_tick = time.monotonic() + 1
                            with suppress(OSError):
                                runtime.tick(draining=True)
                        step = 1 if closing.done() else 0.05
                        await asyncio.sleep(min(step, max(0.0, hold - time.monotonic())))
                finally:
                    if not closing.done():
                        closing.cancel()
                if not timed_out:
                    closing.result()
            finally:
                if held_at is not None and held_at > deadline:
                    # A held child outlived the common deadline: the
                    # connector keeps its own share after it.
                    deadline = min(time.monotonic() + CONNECTOR_DRAIN_S,
                                   started + UNINTERRUPTED_DRAIN_CAP_S)
                stopping.set()
                worker_done = worker is None

                def note_worker_done():
                    nonlocal worker_done
                    if not worker_done and worker.done():
                        try:
                            worker.result()
                        except (Exception, asyncio.CancelledError) as exc:
                            log("connector_ended", code=_error_code(exc), stopping=True)
                        worker_done = True
                    return worker_done

                try:
                    if worker is not None and not note_worker_done():
                        wait_s = min(CONNECTOR_DRAIN_S, max(0.0, deadline - time.monotonic()))
                        if wait_s > 0:
                            await asyncio.wait({worker}, timeout=wait_s)
                        if not note_worker_done():
                            log("connector_stop_timeout")
                            worker.cancel()
                finally:
                    # A cancelled waiter is not proof that its owned work ended.
                    while True:
                        native = runtime.native_admission.snapshot()
                        delivery = runtime.delivery_admission.snapshot()
                        if (note_worker_done() and not native["queued"] and not native["running"]
                                and not delivery["active_passes"]):
                            break
                        if time.monotonic() >= deadline:
                            timed_out = True
                            break
                        await asyncio.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
                    if timed_out:
                        log("connector_drain_timeout")
                        os._exit(1)
                    if runtime._delivery_identity is not None:
                        runtime.delivery_admission.end_connector(runtime._delivery_identity)
                        runtime._delivery_identity = None

        try:
            for sig in (signal.SIGTERM, signal.SIGINT):
                # Observe a stop during synchronous SPENT fsync before its final latch.
                previous = signal.signal(sig, runtime._restart_signal)
                registered.append((sig, previous))
            # Only after the single-host lock: the previous host is gone.
            runtime.adopt_orphans()
            runtime.recover_inflight()
            if connector:
                runtime.connector["retry_at"] = 0
            waiting_file = None
            while True:
                try:
                    runtime.restarting |= config.load(root) != cfg
                except ValueError:
                    runtime.restarting = True
                if connector:
                    # The connection is supervised on its own: its failure
                    # (token revoked, Slack/Discord outage, network down at
                    # start) backs off and reconnects without stopping the
                    # scheduler or the workers.
                    now = time.time()
                    worker = _reap_connector(runtime, worker, now)
                    if (worker is None and not runtime.restarting
                            and now < runtime.connector["retry_at"]
                            and runtime.connector.get("last_error") == "credentials_missing"
                            and _credential_file(root, config.interactive(cfg)) != waiting_file):
                        # Saved credentials reconnect now instead of after the backoff;
                        # the connector itself reads them under the credential gate.
                        from .credential_gate import inspect as _inspect_gate
                        with suppress(Exception):
                            if _inspect_gate(root) not in ("held", "unknown"):
                                runtime.connector.update(retry_at=0, failures=0)
                    if worker is None and not runtime.restarting \
                            and runtime._restart_reservation is None and not runtime._restart_reservation_uncertain \
                            and now >= runtime.connector["retry_at"]:
                        waiting_file, worker = _start_connector(runtime, root, cfg, connector, stopping)
                        runtime.connector_started(now)
                if runtime.tick():
                    break
                if runtime.restarting:
                    if drain_started is None:
                        drain_started = time.monotonic()
                    elif time.monotonic() >= hold_until(drain_started):
                        break
                runtime._respond_restart_planning(restart_provision)
                await asyncio.sleep(1)
        finally:
            try:
                await await_settled(drain())
            finally:
                _release_host(runtime, registered)
    finally:
        runtime._planning_host_fd = None
        os.close(fd)
    return 0
