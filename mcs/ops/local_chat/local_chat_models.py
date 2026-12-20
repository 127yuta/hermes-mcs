"""Restricted local-model controls and aggregate-only host metrics for the office screen."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import tempfile
import secrets
import time

import llm_switch as sw

_MUTEX = threading.Lock()
_JOB = {"state": "idle"}
_TARGETS = ("qwen", "inkling")
_RUN = None
_SCRIPT = Path(__file__).resolve().parents[3] / "scripts/evaluation/compare_local_backends.py"


def allowed(handler):
    if getattr(handler.server, "read_only", False):
        return False
    if handler.server.tailnet_host:
        return bool(handler.user and handler.user.get("admin"))
    return True  # token-authenticated local operator, same as office settings


def profile():
    try:
        data = json.loads((sw.ROOT / "profile.json").read_text())
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def system_value(*args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=2, check=False,
                                env={"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})
        return result.stdout if not result.returncode else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def host_metrics(settings):
    result = {"disk": shutil.disk_usage(Path.home()).free}
    try:
        weights = Path(settings["weights"])
        if weights.is_absolute() and weights.is_file():
            result["models"] = shutil.disk_usage(weights.parent).free
    except (OSError, KeyError, TypeError, ValueError):
        pass
    if sys.platform != "darwin":
        return result
    total = system_value("/usr/sbin/sysctl", "-n", "hw.memsize").strip()
    if total.isdecimal():
        result["ram"] = int(total)
    vm = system_value("/usr/bin/vm_stat")
    pages = re.search(r"page size of (\d+) bytes", vm)
    free = re.search(r"Pages free:\s+(\d+)", vm)
    if pages and free:
        result["free"] = int(pages[1]) * int(free[1])
    swap = system_value("/usr/sbin/sysctl", "-n", "vm.swapusage")
    used = re.search(r"used\s*=\s*([0-9]+(?:\.[0-9]+)?)([KMGT])", swap)
    if used:
        result["swap"] = round(float(used[1]) * 1024 ** (" KMGT".index(used[2])))
    return result


def summary():
    try:
        path = sw.ROOT / "comparison.json"
        with path.open("rb") as stream:
            data = json.loads(stream.read(32768))
        keys = ("n", "errors", "forbidden", "p50", "p95", "recall", "precision", "rss")
        scores = {name: {key: row[key] for key in keys if type(row.get(key)) in (int, float)
                       and 0 <= row[key] < 10**15}
                for name in _TARGETS if isinstance(row := data.get(name), dict)}
        for key in ("recorded", "regressions"):
            if type(data.get(key)) is int and 0 <= data[key] < 10**12:
                scores[key] = data[key]
        return scores
    except (OSError, ValueError, AttributeError):
        return {}


def recent_operations():
    """Read a bounded audit tail. Never send staff IDs or free text to the UI."""
    records = []
    try:
        with (sw.ROOT / "switch.jsonl").open("rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - 8192))
            for line in stream.read(8192).splitlines()[::-1]:
                try:
                    row = json.loads(line)
                    if (row.get("target") in (*_TARGETS, "check", "auto", "recover")
                            and row.get("state") in ("ready", "failed", "busy", "cancelled", "recovery")
                            and type(row.get("finished")) is int and 0 < row["finished"] < 10**10):
                        records.append({k: row[k] for k in ("target", "state", "finished")})
                except (ValueError, AttributeError):
                    continue
                if len(records) == 5:
                    break
    except OSError:
        pass
    return records


def status(handler):
    if not allowed(handler):
        return handler._send(403)
    settings = profile()
    active = "unknown"
    with _MUTEX:
        job = dict(_JOB)
        if _RUN is not None:
            try:
                progress = json.loads((_RUN / "progress.json").read_text())
                job.update({k: progress[k] for k in ("done", "total") if type(progress.get(k)) is int})
                for key in ("stage", "original", "corpus"):
                    if progress.get(key) in (*_TARGETS, "restore", "compare", "extract_cases.json",
                                              "extract_cases_safety_history.json"):
                        job[key] = progress[key]
            except (OSError, ValueError, AttributeError):
                pass
    pending = (sw.ROOT / "pending").exists()
    if sys.platform == "darwin" and settings and not pending and job["state"] != "running":
        try:
            model = sw.verified_backend()
            active = next((key for key in _TARGETS if settings.get(key) == model), "unknown")
        except Exception:
            pass  # no process paths, probe bodies or exceptions on the wire
    recovery = (sw.ROOT / "restore.json").exists()
    handler._json(200, {"active": active, "recovery": recovery,
                        "benchmark": settings.get("web_benchmark") is True and _SCRIPT.is_file(), "pending": pending, "job": job,
                        "enabled": sys.platform == "darwin" and settings.get("web_switch") is True,
                        "metrics": host_metrics(settings), "results": summary(), "recent": recent_operations()})


def paired_job(target):
    global _RUN
    with tempfile.TemporaryDirectory(dir=sw.ROOT) as directory:
        with _MUTEX:
            _RUN = Path(directory)
            if _JOB.get("stopping"):
                (_RUN / "cancel").touch()
        try:
            result = subprocess.run([sys.executable, str(_SCRIPT), target, directory],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, check=False, start_new_session=True)
            if (sw.ROOT / "restore.json").exists():
                return "recovery"
            if result.returncode == 20:
                return "cancelled"
            return "ready" if not result.returncode else "failed"
        finally:
            with _MUTEX:
                _RUN = None


def worker(target, actor):
    state = "failed"
    try:
        if target in ("auto", "recover"):
            state = paired_job(target)
            return
        with sw.guard(sw.ROOT / "operation"), sw.guard(sw.ROOT / "lock"):
            if (sw.ROOT / "restore.json").exists():
                raise sw.SwitchBusy("recovery needed")
            settings = profile()
            if settings.get("web_switch") is not True:
                return
            if target == "check":
                sw.preflight(settings)
                sw.verified_backend()
            else:
                sw.switch(target, settings)
            state = "ready"
    except sw.SwitchBusy:
        state = "busy"
    except Exception:
        state = "failed"
    finally:
        with _MUTEX:
            _JOB.update(state=state, finished=int(time.time()))
            try:
                fd = os.open(sw.ROOT / "switch.jsonl", os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "a") as audit:
                    audit.write(json.dumps(dict(_JOB, actor=actor)) + "\n")
            except OSError:
                _JOB["audit_failed"] = True


def change(handler, body):
    if (not allowed(handler) or not handler._csrf_ok() or sys.platform != "darwin"
            or profile().get("web_switch") is not True):
        return handler._send(403)
    if isinstance(body, dict) and set(body) == {"cancel"}:
        with _MUTEX:
            if (_JOB.get("state") != "running" or _JOB.get("target") != "auto"
                    or not isinstance(body["cancel"], str) or body["cancel"] != _JOB.get("id")):
                return handler._json(409, {"error": "stale"})
            _JOB["stopping"] = True
            if _RUN is not None:
                (_RUN / "cancel").touch()
        return handler._json(202, {"ok": True})
    if (not isinstance(body, dict) or set(body) != {"target", "confirm"}
            or body["target"] not in (*_TARGETS, "auto", "recover", "check") or body["confirm"] is not True):
        return handler._send(400)
    target = body["target"]
    if target == "auto" and profile().get("web_benchmark") is not True:
        return handler._send(403)
    if (target == "recover") != (sw.ROOT / "restore.json").exists():
        return handler._json(409, {"error": "recovery_state"})
    actor = handler.user["staff_id"] if handler.server.tailnet_host else "local"
    with _MUTEX:
        if _JOB["state"] == "running":
            return handler._json(409, {"error": "busy"})
        _JOB.clear()
        _JOB.update(state="running", id=secrets.token_hex(12), target=target, started=int(time.time()))
        try:
            threading.Thread(target=worker, args=(target, actor), daemon=False).start()
        except RuntimeError:
            _JOB["state"] = "failed"
            return handler._send(503)
    handler._json(202, {"ok": True})
