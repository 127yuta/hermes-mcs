"""Restricted local-model controls and aggregate-only host metrics for the office screen."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

import llm_switch as sw

_MUTEX = threading.Lock()
_JOB = {"state": "idle"}
_TARGETS = ("qwen", "inkling")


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
        return {name: {key: row[key] for key in keys if type(row.get(key)) in (int, float)
                       and 0 <= row[key] < 10**15}
                for name in _TARGETS if isinstance(row := data.get(name), dict)}
    except (OSError, ValueError, AttributeError):
        return {}


def status(handler):
    if not allowed(handler):
        return handler._send(403)
    settings = profile()
    active = "unknown"
    with _MUTEX:
        job = dict(_JOB)
    pending = (sw.ROOT / "pending").exists()
    if sys.platform == "darwin" and settings and not pending and job["state"] != "running":
        try:
            model = sw.verified_backend()
            active = next((key for key in _TARGETS if settings.get(key) == model), "unknown")
        except Exception:
            pass  # no process paths, probe bodies or exceptions on the wire
    handler._json(200, {"active": active, "pending": pending, "job": job,
                        "enabled": sys.platform == "darwin" and settings.get("web_switch") is True,
                        "metrics": host_metrics(settings), "results": summary()})


def worker(target, actor):
    state = "failed"
    try:
        with sw.guard(sw.ROOT / "lock"):
            settings = profile()
            if settings.get("web_switch") is not True:
                return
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
    if (not isinstance(body, dict) or set(body) != {"target", "confirm"}
            or body["target"] not in _TARGETS or body["confirm"] is not True):
        return handler._send(400)
    target = body["target"]
    actor = handler.user["staff_id"] if handler.server.tailnet_host else "local"
    with _MUTEX:
        if _JOB["state"] == "running":
            return handler._json(409, {"error": "busy"})
        _JOB.clear()
        _JOB.update(state="running", target=target, started=int(time.time()))
        try:
            threading.Thread(target=worker, args=(target, actor), daemon=False).start()
        except RuntimeError:
            _JOB["state"] = "failed"
            return handler._send(503)
    handler._json(202, {"ok": True})
