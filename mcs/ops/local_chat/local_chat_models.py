"""Restricted local-model controls and aggregate-only host metrics for the office screen."""
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import tempfile
import secrets
import time

import error_codes
import homecare_store
import llm_operation
import llm_switch as sw
import mcs_util

_MUTEX = threading.Lock()
_JOB = {"state": "idle"}
_TARGETS = ("qwen", "inkling")
_REASONS = error_codes.LLM_OPERATION_CODES | error_codes.LLM_TRANSITION_CODES
_RUN = None
_SCRIPT = Path(__file__).resolve().parents[3] / "scripts/evaluation/compare_local_backends.py"
_RECOVER = Path(__file__).resolve().parents[3] / "mcs/llm/transport/llm_switch.py"


def permitted(server):
    """Whether this launch may operate or watch the host models at all. The switch is host-wide, so it
    belongs to the full operational workspace only: never a patient-scoped board, never read-only,
    and never the ledger-less viewer — a viewing credential must not administer the host."""
    return (getattr(server, "allowed", None) is None and not getattr(server, "read_only", False)
            and getattr(server, "homecare", None) is not None)


def allowed(handler):
    if not permitted(handler.server):
        return False
    if handler.server.tailnet_host:
        # Tenant administrators only: the switch interrupts every extraction on the host, and a
        # resident session is a real verified identity to hold to that bar.
        return bool(handler.user and handler.user.get("admin"))
    # The local workspace resolves no session user at all — the holding token is its credential,
    # same as office settings. The acting staff's administrator bar is applied by the screen
    # (staffCanManage), exactly like staff management and every other administrator feature there.
    return True


def office(handler):
    """Bind the board to this installation before reading its health, settings or key presence."""
    if not allowed(handler):
        return None
    server = handler.server
    try:
        root = Path(mcs_util.HOME).resolve()
        data = root / "data"
        if (data.resolve() != data or Path(server.homecare).resolve() != homecare_store.default_path(root)
                or Path(server.snapshot).resolve() != data / "snapshots" / "ledger-snapshot.db"
                or server.tailnet_host and Path(server.access_log_dir).resolve() != data):
            return None
        return root
    except (OSError, ValueError, RuntimeError, TypeError):
        return None


def profile():
    try:
        data = sw.read_profile()
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError, sw.Refused):
        return {}


def model_names(settings):
    """The configured model names for display; the folders of a path-like id stay on the host."""
    return {key: sw.model_label(settings[key]) for key in _TARGETS if isinstance(settings.get(key), str)}


def presets(settings):
    catalog = settings.get("profiles")
    result = ["inkling"]
    if isinstance(catalog, dict) and len(catalog) <= 16:
        result.extend(k for k in catalog if re.fullmatch("[a-z0-9_-]{1,40}", k)
                      and k not in ("inkling", "qwen"))
    return result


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


def summary(settings):
    try:
        path = sw.ROOT / "comparison.json"
        with path.open("rb") as stream:
            data = json.loads(stream.read(32768))
        identity = sw.comparison_key(settings)
        if (not identity or data.get("comparison_key") != identity
                or data.get("preset") != settings.get("preset", "inkling")):
            return {}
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
                    if (row.get("target") in (*_TARGETS, "check", "auto", "recover", "profile")
                            and row.get("state") in ("ready", "failed", "busy", "cancelled", "recovery", "stale")
                            and type(row.get("finished")) is int and 0 < row["finished"] < 10**10):
                        entry = {k: row[k] for k in ("target", "state", "finished")}
                        preset = row.get("preset")
                        if isinstance(preset, str) and re.fullmatch("[a-z0-9_-]{1,40}", preset):
                            entry["preset"] = preset
                        records.append(entry)
                except (ValueError, AttributeError):
                    continue
                if len(records) == 5:
                    break
    except OSError:
        pass
    return records


def tenant(server, settings):
    import llm_monitor
    directory = getattr(server, "access_log_dir", None)
    try:
        return llm_monitor.owner(settings) and (not server.tailnet_host or
            (directory is not None and Path(directory).resolve() == llm_monitor.home() / "data"))
    except (OSError, RuntimeError, TypeError, ValueError):
        return False                    # a tenant_home that names no folder is nobody's


def recovery_record():
    """What the recovery record says about whose it is, or {} without a readable one."""
    try:
        with (sw.ROOT / "restore.json").open("rb") as stream:
            data = json.loads(stream.read(4 * 1024 * 1024))
        return {key: data[key] for key in ("run", "tenant_home") if isinstance(data.get(key), str)}
    except (OSError, ValueError, AttributeError, RecursionError):
        return {}


def recovery_tenant(server, settings):
    """``tenant`` for stopping and for the way back. The record names its own office, so a damaged or
    changed profile.json neither closes the way back nor opens another office's."""
    home = recovery_record().get("tenant_home")
    return tenant(server, {"tenant_home": home} if home else settings)


def viewer(server, settings):
    """Whether the state may be shown: also with a damaged or changed profile.json while this office owes a
    recovery."""
    return bool(settings) and tenant(server, settings) or recovery_tenant(server, settings)


def interrupted():
    """Whether a recovery record was left behind. Every comparison and recovery, also of the terminal or of an
    earlier server, holds the operation lock until its record is gone."""
    record = sw.ROOT / "restore.json"
    return os.path.lexists(record) and not llm_operation.busy(sw.ROOT) and os.path.lexists(record)


def unfinished(server, settings):
    """None without a recovery record, ``recovery`` where this office may take the way back, or ``busy`` while
    somebody is at work on it or it is another office's. Both parts of the screen decide by this."""
    if interrupted():
        return "recovery" if recovery_tenant(server, settings) else "busy"
    return "busy" if os.path.lexists(sw.ROOT / "restore.json") else None


def record_operation(entry):
    """Append who did what to the host's log of model operations. The screen never shows the staff ID."""
    try:
        fd = os.open(sw.ROOT / "switch.jsonl", os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as audit:
            audit.write(json.dumps(entry) + "\n")
    except OSError:
        return False
    return True


def actor_of(handler):
    return handler.user["staff_id"] if handler.server.tailnet_host else "local"


def sample_host(server):
    """Called from the resident service loop, at most once per five minutes.

    Sampling is best-effort telemetry: a failed sample is missing data, never a service error,
    so every failure stays inside this function and nothing propagates to the service loop."""
    try:
        now = time.time()
        if (server.allowed is not None or getattr(server, "read_only", False)
                or now < getattr(server, "_model_sample_after", 0)):
            return
        server._model_sample_after = now + 300
        settings = profile()
        if settings.get("monitor") is not True or not tenant(server, settings):
            return
        import llm_monitor
        import operational_status
        report = operational_status.stored_status(llm_monitor.home(), {}, now=now)
        pressure = system_value("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level").strip()
        metrics = host_metrics(settings)
        active = None
        if not any((sw.ROOT / key).exists() for key in ("pending", "restore.json")):
            active = settings.get("preset", "inkling") if (sw.ROOT / "active").exists() else "qwen"
        llm_monitor.sample(now, int(pressure) if pressure in ("1", "2", "4") else None,
                           metrics.get("swap"), report, active)
    except Exception:
        return


def _status_settings(handler, *, progress_only=False):
    """Authenticate the office and audit before reading either kind of status."""
    if not allowed(handler):
        handler._send(403)
        return None
    settings = profile()
    if progress_only and not settings and not os.path.lexists(sw.ROOT / "restore.json"):
        # Published counts do not need a switch profile. Bind the snapshot, ledger
        # and audit directory just as the office activity panel does.
        authorized = office(handler) is not None
    else:
        authorized = viewer(handler.server, settings)
    if not authorized:
        handler._send(403)
        return None
    if not tenant(handler.server, settings):
        settings = {}                   # only the way back is this office's, not what the profile says
    if handler.server.tailnet_host and not handler._audit("view", "system_status", outcome="ok"):
        handler._send(503)
        return None
    return settings


def progress(handler, query):
    """Only anonymous totals from the office's published copy. Never probe or start the model."""
    if _status_settings(handler, progress_only=True) is None:
        return
    if query:
        return handler._error(400, "bad_request")
    import local_ai_progress
    try:
        with handler._view() as view:
            result = local_ai_progress.report(view, now=time.time())
    except (OSError, sqlite3.Error, ValueError):
        return handler._error(503, "snapshot_unavailable")
    handler._json(200, result)


def status(handler):
    settings = _status_settings(handler)
    if settings is None:
        return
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
            model = sw.verified_backend(require_idle=False)
            active = next((key for key in _TARGETS if settings.get(key) == model), "unknown")
        except Exception:
            pass  # no process paths, probe bodies or exceptions on the wire
    left = unfinished(handler.server, settings)
    preset = settings.get("preset", "inkling")
    monitoring = None
    if settings.get("monitor") is True:
        try:
            import llm_monitor
            monitoring = llm_monitor.snapshot(preset if active == "inkling" else
                                              "qwen" if active == "qwen" else None)
        except Exception:
            monitoring = {"unavailable": True}
    handler._json(200, {"active": active, "monitor": monitoring, "preset": preset,
                        "models": model_names(settings), "profiles": presets(settings),
                        "recovery": left == "recovery", "busy": left == "busy",
                        "benchmark": settings.get("web_benchmark") is True and _SCRIPT.is_file(), "pending": pending, "job": job,
                        "enabled": sys.platform == "darwin" and settings.get("web_switch") is True,
                        "metrics": host_metrics(settings), "results": summary(settings), "recent": recent_operations()})


def paired_job(target, preset):
    global _RUN
    with tempfile.TemporaryDirectory(dir=sw.ROOT) as directory:
        with _MUTEX:
            _RUN = Path(directory)
            if _JOB.get("stopping"):
                (_RUN / "cancel").touch()
        try:
            if target == "auto":
                args = [sys.executable, str(_SCRIPT), target, directory, "--expected-preset=" + (preset or "inkling")]
            else:
                # The same way back as in the terminal, without the evaluation code in between.
                args = [sys.executable, str(_RECOVER), "recover"]
            result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE if target == "recover" else subprocess.DEVNULL,
                                    check=False, start_new_session=True)
            if target == "recover" and result.returncode:
                code = result.stderr.partition(b":")[0].decode(errors="replace")
                if code in _REASONS:
                    with _MUTEX:
                        _JOB["reason"] = code
            if result.returncode == 22:
                with _MUTEX:
                    _JOB["reason"] = refusal_code(Path(directory) / "refused.json")
            if os.path.lexists(sw.ROOT / "restore.json"):
                return "recovery"
            if result.returncode == 22:
                return "busy"
            if result.returncode == 21:
                return "stale"
            if result.returncode == 20:
                return "cancelled"
            return "ready" if not result.returncode else "failed"
        finally:
            with _MUTEX:
                _RUN = None


def refusal_code(path):
    """The fixed code the comparison left; anything else is reported as unverifiable."""
    try:
        code = json.loads(path.read_text()).get("code")
    except (OSError, ValueError, AttributeError):
        code = None
    return code if code in _REASONS else "llm_operation_unverifiable"


def worker(target, actor, preset=None):
    state = "failed"
    try:
        if target in ("auto", "recover"):
            state = paired_job(target, preset)
            return
        with llm_operation.operation(sw.ROOT), sw.guard(sw.ROOT / "lock"):
            if os.path.lexists(sw.ROOT / "restore.json"):
                raise sw.SwitchBusy("recovery needed")
            settings = profile()
            if settings.get("web_switch") is not True:
                return
            if target == "inkling" and settings.get("preset", "inkling") != preset:
                state = "stale"
                return
            if target == "profile":
                sw.choose_profile(preset)
            elif target == "check":
                sw.preflight(settings)
                sw.verified_backend()
            else:
                if target == "inkling":
                    llm_operation.require_no_update()
                sw.switch(target, settings)
            state = "ready"
    except llm_operation.OperationRefused as refusal:
        state = "busy"
        with _MUTEX:
            _JOB["reason"] = refusal.code
    except sw.SwitchBusy:
        state = "busy"
    except Exception:
        state = "failed"
    finally:
        with _MUTEX:
            _JOB.update(state=state, finished=int(time.time()))
            if not record_operation(dict(_JOB, actor=actor)):
                _JOB["audit_failed"] = True


def change(handler, body):
    if not allowed(handler) or not handler._csrf_ok() or sys.platform != "darwin":
        return handler._send(403)
    settings = profile()
    # Taking the permission to switch away must not close the way back to the original model.
    if isinstance(body, dict) and (set(body) == {"cancel"} or body.get("target") == "recover"):
        if not recovery_tenant(handler.server, settings):
            return handler._send(403)
    elif settings.get("web_switch") is not True or not tenant(handler.server, settings):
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
    preset = None
    if isinstance(body, dict) and body.get("target") in ("inkling", "auto"):
        # Older clients only knew the original Inkling target.
        preset = body.get("preset", "inkling")
        if preset not in presets(profile()):
            return handler._send(400)
        body = {key: value for key, value in body.items() if key != "preset"}
    if isinstance(body, dict) and body.get("target") == "profile":
        if set(body) != {"target", "confirm", "preset"} or body.get("preset") not in presets(profile()):
            return handler._send(400)
        preset = body["preset"]
        body = {"target": "profile", "confirm": body["confirm"]}
    if (not isinstance(body, dict) or set(body) != {"target", "confirm"}
            or body["target"] not in (*_TARGETS, "auto", "recover", "check", "profile") or body["confirm"] is not True):
        return handler._send(400)
    target = body["target"]
    if target == "auto" and profile().get("web_benchmark") is not True:
        return handler._send(403)
    if (target == "recover") != os.path.lexists(sw.ROOT / "restore.json"):
        return handler._json(409, {"error": "recovery_state"})
    actor = actor_of(handler)
    with _MUTEX:
        if _JOB["state"] == "running":
            return handler._json(409, {"error": "busy"})
        _JOB.clear()
        _JOB.update(state="running", id=secrets.token_hex(12), target=target, started=int(time.time()))
        if preset:
            _JOB["preset"] = preset
        if target == "recover":
            _JOB["run"] = recovery_record().get("run")      # a later record is not the one that was tried
        try:
            threading.Thread(target=worker, args=(target, actor, preset), daemon=False).start()
        except RuntimeError:
            _JOB["state"] = "failed"
            return handler._send(503)
    handler._json(202, {"ok": True})
