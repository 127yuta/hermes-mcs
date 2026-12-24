"""The office screen's side of comparing several registered local models: choose, confirm, start, stop, read.

The comparison itself is ``scripts/evaluation/compare_local_backends.py series <run>``, started in a session of
its own, so that neither the browser nor this server has to stay. What is shown is decided from its files and
its lock (``llm_runs``) and from the recovery record alone. Nothing here loads, stops or selects a model.

The answers carry registered names, identifiers, codes and numbers: no path, command, case or model response.
"""
from contextlib import suppress
import hashlib
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

import error_codes
import llm_candidates
import llm_monitor
import llm_operation
import llm_runs
import llm_switch as sw
import llm_transition
import local_chat_models as panel
import mcs_util
import update_journal
import update_reservation

_START = threading.Lock()       # one start at a time, from the check of the plan until the process exists
_CHILD = {}                     # the comparison this server started last: run, process, and code once it was refused
_SCORING = {}                   # the current way of scoring. It changes only with the program, so with a restart
_VIEWS = {}                     # most recent successful views, oldest first
_VIEWS_LOCK = threading.Lock()
_VIEWS_LIMIT = 256
VIEW_GAP_S = 120                # a later read is a new look, not the same open screen asking again
SETTLE_S = 60                   # between the end of a measurement and its report nobody holds the lock for a moment
_OPAQUE = re.compile(r"c-[0-9a-f]{20}")
_WORD = re.compile(r"[a-z_]{1,40}")
_ACTIONS = {"inspect": set(), "plan": {"candidates"}, "start": {"run", "plan"}, "cancel": {"run"}}
_FINGERPRINT = ("Macの端末で python3 mcs/llm/transport/llm_candidates.py fingerprint を実行してから、"
                "「登録モデルを再検査」を押してください。")
_DEFINITION = "登録の内容をこの版で使えません。登録のファイル（candidates.json か profile.json）を直してください。"
TASKS = llm_runs.TASKS
PLAN_TEXTS = {
    "baseline_changed": "動いているモデルが、登録の内容か起動したときのファイルと違います。元のモデルを起動し直してから、再検査してください。",
    "baseline_missing": "動いているモデルのファイルか空き容量が足りません。保存先の接続と空き容量を確認してください。",
    "baseline_recheck": "動いているモデルの識別情報がないか、古くなっています。" + _FINGERPRINT,
    "baseline_unsupported": "動いているモデルの起動設定は、この版の比較では扱えません。",
    "baseline_unverified": "動いているモデルを確認できません。AIサーバーが起動しているか確認し、時間を置いて再検査してください。",
    "candidate_changed": "確認した後に、候補の登録かファイルが変わりました。再検査して選び直してください。",
    "no_comparison": "現行のモデルと中身が違う候補がありません。別の候補を選んでください。",
    "plan_changed": "確認した後に、モデルか設定が変わりました。何も始めていません。再検査して選び直してください。",
    "profile_unreadable": "モデルの登録（profile.json）を読み取れません。Macで内容を確認してください。",
    "selection_invalid": "候補の選択を受け付けられません。画面を更新して選び直してください。",
    "volume_space": "空き容量が足りません。各ディスクに5 GiB以上の空きを作ってから、もう一度確認してください。",
}
CANDIDATE_TEXTS = {
    "capability_unknown": "この版が知らない機能が登録されています。登録を直すか、ケアボードの更新を確認してください。",
    "catalog_limit": "登録が上限の16件を超えています。使わない登録を外してください。",
    "context_too_small": "文脈長が16384に足りないため、比較に使えません。",
    "engine_permission": "起動用のプログラムを実行できません。ファイルの権限を確認してください。",
    "engine_unverified": "いまのStrataは、この候補で動作を確かめた版ではありません。動作を確かめてから、登録の engine_builds を更新してください。",
    "entity_indistinct": "同じモデルIDの別の候補と、起動した後に見分けられません。設定ファイルを分けて登録してください。",
    "file_changed": "確認中にファイルが変わりました。書き込みが終わってから、もう一度確認してください。" + _FINGERPRINT,
    "file_unreadable": "ファイルを読み取れません。保存先の接続と権限を確認してください。",
    "fingerprint_needed": "モデルの識別情報がないか、古くなっています。" + _FINGERPRINT,
    "id_conflict": "登録IDがほかの候補と重なっています。別のIDで登録してください。",
    "launch_unsupported": "この版が対応していない起動方式です。登録を直すか、ケアボードの更新を確認してください。",
    "model_volume_space": "モデルの保存先の空きが5 GiB未満です。空きを作ってから再検査してください。",
    "same_entity": "現行のモデルと中身が同じなので、比較できません。",
    "shards_incomplete": "分割されたモデルのファイルがそろっていません。足りないファイルを確認してください。",
}
_STATUS_TEXTS = {
    llm_candidates.MISSING: "登録したファイルが見つかりません。保存先の接続とファイルを確認してから、再検査してください。",
    llm_candidates.RECHECK: CANDIDATE_TEXTS["fingerprint_needed"],
    llm_candidates.UNSUPPORTED: _DEFINITION,
}
_RUN_FIELDS = ("run", "updated", "phase", "outcome", "restored", "waiting", "position", "candidates", "condition",
               "condition_done", "condition_planned", "done", "planned", "counts", "alive", "cancel_requested",
               "interrupted", "recovery_required", "published", "history", "publish_code")
_NAMES = ("position", "name", "quantization", "revision", "short")
_MODEL_FIELDS = (*_NAMES, "status", "status_reasons", "counts", "times", "speed", "seconds", "process", "host", "json",
                 "critical", "tasks", "reasons")
_DECISION_FIELDS = ("decision", "reason", "positions", "pending", "attempts")


class Unavailable(sw.Refused):
    """Why nothing was done, as one of the registered codes."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def picked(source, names):
    return {name: source[name] for name in names if name in source}


def known(code):
    return code if code in error_codes.KNOWN_ERROR_CODES else "llm_run_failed"


# ---- what is on disk ----

def _mine(run):
    """The plan of a run of this office, or None."""
    with suppress(sw.Refused):
        plan = llm_runs.read_plan(run)
        if llm_runs.belongs_here(plan):
            return plan
    return None


def _runs():
    """The plans and states of this office's runs that began, or that were refused at the start."""
    for plan in llm_runs.plans():
        with suppress(sw.Refused, OSError):
            state = llm_runs.status(plan["run"])
            if state["phase"] != "planned" or state["code"] or state["alive"] or _CHILD.get("run") == plan["run"]:
                yield plan, state


def _starting(run):
    """Whether the process this server started for the run is still there."""
    return _CHILD.get("run") == run and _CHILD["process"].poll() is None


def _busy(state):
    """Whether the run is being carried out, including the moments before it holds its lock and between the
    end of the measurement and the report."""
    return bool(state["alive"] or _starting(state["run"]) or (
        state["phase"] == "finished" and state["outcome"] == "completed" and state["published"] is None
        and not state["publish_code"] and time.time() - state["updated"] < SETTLE_S))


def current():
    """The run to show: the one being carried out, else the one that waits for recovery, else the latest."""
    return max(_runs(), default=None, key=lambda row: (_busy(row[1]), row[1]["recovery_required"], row[1]["updated"],
                                                  row[1]["run"]))


def shown(plan, state):
    """A run for the screen."""
    code = state["code"]
    if state["phase"] == "planned" and _CHILD.get("run") == state["run"]:
        code = _CHILD.get("code") or code           # refused before the run could write it down
    moving = state["transition"]
    return dict(picked(state, _RUN_FIELDS), code=known(code) if code else None,
                transition=moving if isinstance(moving, str) and _WORD.fullmatch(moving) else None,
                models=[picked(row, ("name", "quantization", "revision")) for row in plan["plan"]["order"]])


def _selected():
    """An opaque mark of the selected model. A result is checked against the registrations again when it changes."""
    with suppress(sw.Refused, OSError, ValueError):
        return hashlib.sha256((sw.selected_model(sw.ENDPOINT, None) or "").encode()).hexdigest()[:12]
    return None


def situation(server):
    """``state`` of the whole, with the run. ``idle`` alone allows a comparison to be started.

    The recovery record outlives every process; whether somebody is working on it is what tells a change of
    model from one that was left behind. Work this server did not start, such as the terminal's, is ``busy``."""
    with panel._MUTEX:
        job = dict(panel._JOB)
    found = current()
    run = shown(*found) if found else None
    recovery = None
    if found and _busy(found[1]):
        state = "running"
    elif job["state"] == "running":
        state = "recovering" if job.get("target") == "recover" else "busy"
    else:
        state = panel.unfinished(server, panel.profile()) or "idle"
        if (state == "recovery" and job.get("target") == "recover" and job["state"] != "ready"
                and job.get("run") == panel.recovery_record().get("run")):
            recovery = {"failed": True, "reason": known(job["reason"]) if job.get("reason") else None}
    return {"state": state, "run": run, "recovery": recovery,
            "blocked": llm_operation.leftover(sw.ROOT) if state == "idle" else None, "selected": _selected()}


def _brief(report):
    """What an older result still says, from the report or from the longer kept history."""
    return {**picked(report, ("run", "recorded")), "models": [picked(row, _NAMES) for row in report["models"]],
            "decisions": {task: picked(row, ("decision", "reason", "positions"))
                          for task, row in report["decisions"].items()}}


def results():
    """The latest result with all that is shown of it, and the older ones in brief. A run that ended early
    never replaces a result."""
    reports = [report for report in llm_runs.reports() if report["kind"] == "result"]
    briefs = {}
    with suppress(OSError, ValueError, KeyError, TypeError, IndexError, RecursionError):
        briefs = {row["run"]: _brief(row) for row in llm_monitor.comparisons() if llm_runs.valid_history(row)}
    briefs.update((report["run"], _brief(report)) for report in reports)
    latest = None
    if reports:
        first = reports[0]
        briefs.pop(first["run"])
        latest = {**picked(first, ("run", "recorded", "restore_seconds")),
                  "models": [picked(row, _MODEL_FIELDS) for row in first["models"]],
                  "decisions": {task: picked(row, _DECISION_FIELDS) for task, row in first["decisions"].items()}}
    return {"result": latest, "older": sorted(briefs.values(), key=lambda row: row["recorded"], reverse=True)}


def texts():
    """The sentences for every code in an answer, so that the screen keeps no list of its own."""
    return {"codes": {**llm_runs.MESSAGES, **PLAN_TEXTS}, "decisions": llm_runs.DECISIONS,
            "decision_reasons": llm_runs.DECISION_REASONS, "model_reasons": llm_runs.MODEL_REASONS,
            "standings": llm_runs.STANDINGS, "outdated": llm_runs.OUTDATED, "tasks": TASKS}


# ---- the registered models ----

def scoring():
    """The key of the current way of scoring, or None. The scorer is not importable from here."""
    if "key" not in _SCORING:
        with suppress(OSError, subprocess.SubprocessError):
            found = subprocess.run([sys.executable, str(panel._SCRIPT), "series", "--scoring"], capture_output=True,
                                   stdin=subprocess.DEVNULL, text=True, timeout=60, check=False)
            if found.returncode == 0 and re.fullmatch(r"[0-9a-f]{64}\n?", found.stdout):
                _SCORING["key"] = found.stdout.strip()
    return _SCORING.get("key")


def _reason(item, baseline):
    """Why a candidate cannot be chosen and what to do about it, or None."""
    if item.status == llm_candidates.READY:
        same = baseline is not None and item.key != baseline.key and item.identity == baseline.identity
        return CANDIDATE_TEXTS["same_entity"] if same else None
    return CANDIDATE_TEXTS.get(item.reasons[0] if item.reasons else "", _STATUS_TEXTS[item.status])


def _listed(item):
    return dict(picked(item.public(), ("candidate", "key", "name", "model", "quantization", "revision", "context", "bytes")),
                short=item.identity[:12])


def inspect():
    """Read the registrations again. It opens no model file as a whole and starts nothing.

    ``unchecked`` names what could not be compared with the latest result: that it still holds is then unknown."""
    found = llm_candidates.inventory()
    reports, key, here, baseline = llm_runs.reports(), scoring(), llm_runs.machine(), found.baseline
    rows = [dict(_listed(item), current=baseline is not None and item.key == baseline.key,
                 reason=_reason(item, baseline),
                 # Without the key of the scoring every result would look outdated.
                 standing=llm_runs.standing(item, reports, key, here) if key else None) for item in found.candidates]
    latest = next((report for report in reports if report["kind"] == "result"), None)
    stale, unknown = llm_runs.recheck(latest, found, key, here) if latest else ([], [])
    return {"candidates": rows, "baseline_reason": found.baseline_reason or None,
            "definitions_broken": found.definitions_broken,
            "result": latest and latest["run"], "outdated": stale, "unchecked": unknown}


def _memory():
    with suppress(sw.Refused, OSError, subprocess.SubprocessError):
        return llm_transition.observe()
    return {}


def _update_reserved(server):
    """``now`` or ``morning`` when an approved update waits: a comparison that is still running then makes it
    miss its turn."""
    ledger = getattr(server, "live_ledger", None)
    if ledger is None:
        return None
    with suppress(OSError, ValueError, sqlite3.Error):
        state = update_journal.load_state(os.path.join(mcs_util.HOME, "data", "update_state.json"))
        row = update_reservation.read(ledger, state)
        if row and row["status"] in update_reservation.UNFINISHED:
            return row["start"]
    return None


def _cases(key):
    """How many cases each model gets, as the last result under the same scoring had it."""
    return next((report["models"][0]["counts"]["planned"] for report in llm_runs.reports()
                 if key and report["scoring"]["key"] == key), None)


def make_plan(server, selection):
    """Fix what would be measured, in which order. The answer is what the person confirms."""
    memory = _memory()
    plan = llm_candidates.plan(selection, memory=memory)
    if any(row["reason"] != "same_entity" for row in plan.excluded):
        raise llm_runs.RunRefused("llm_run_not_ready")
    run = llm_runs.create(plan, selection)
    names = {item.opaque: item for item in llm_candidates.inventory(baseline=False).candidates} if plan.excluded else {}
    metrics = panel.host_metrics({})
    return {"run": run, "plan": plan.plan_id,
            "order": [dict(_listed(item), config_only=row["config_only"])
                      for item, row in zip(plan.order, plan.public()["order"], strict=True)],
            "left_out": [_listed(names[row["candidate"]]) for row in plan.excluded if row["candidate"] in names],
            "volumes": [dict(row) for row in plan.volumes],
            "memory": {**picked(metrics, ("ram", "free")), **picked(memory, ("pressure", "swap"))},
            "cases": _cases(scoring()), "update": _update_reserved(server)}


# ---- carrying it out ----

def _watch(run, process, errors, entry):
    """Wait for the process and keep the reason when it was refused before the run could write its own."""
    with errors:
        returncode = process.wait()
        errors.seek(0)
        lines = errors.read(65536).decode(errors="replace").splitlines() if returncode else ()
    found = [code for line in lines if (code := line.partition(":")[0].strip()) in error_codes.KNOWN_ERROR_CODES]
    if _CHILD.get("run") == run:
        _CHILD["code"] = (found[-1] if found else "llm_run_failed") if returncode else None
    panel.record_operation(dict(entry, state="ready" if not returncode else "cancelled" if returncode == 20 else
                                "busy" if returncode == 22 else "failed", finished=int(time.time())))


def launch(run, entry):
    """Start the comparison in its own session. A file takes its messages: a pipe would break with this server."""
    errors = tempfile.TemporaryFile()               # noqa: SIM115 -- closed by the thread that reads it
    try:
        process = subprocess.Popen([sys.executable, str(panel._SCRIPT), "series", run], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=errors, start_new_session=True)
    except OSError:
        errors.close()
        raise
    _CHILD.update(run=run, process=process, code=None)
    try:
        threading.Thread(target=_watch, args=(run, process, errors, entry), daemon=True).start()
    except Exception:
        errors.close()
        raise


def start(server, run, plan_id, actor):
    """Carry out a confirmed plan. Sending it again finds the run already begun and changes nothing."""
    with _START:
        plan = _mine(run)
        if plan is None:
            raise llm_runs.RunRefused("llm_run_invalid")
        if plan["plan_id"] != plan_id:
            raise Unavailable("plan_changed")
        state = llm_runs.status(run)
        if state["phase"] != "planned" or _busy(state):
            return
        if state["cancel_requested"]:
            raise llm_runs.RunRefused("llm_run_finished")
        _require_idle(server)
        # The process confirms it once more, with every lock held.
        llm_candidates.confirm(plan_id, plan["selection"])
        entry = {"target": "series", "run": run, "actor": actor, "started": int(time.time())}
        if not panel.record_operation(dict(entry, state="started")):
            raise OSError("model operation log")
        launch(run, entry)


def _require_idle(server):
    now = situation(server)
    if now["state"] != "idle":
        raise Unavailable("llm_recovery_required" if now["state"] in ("recovery", "recovering") else "llm_operation_busy")
    if now["blocked"]:
        raise Unavailable(now["blocked"])


# ---- requests ----

def enabled(settings):
    return (sys.platform == "darwin" and settings.get("web_switch") is True
            and settings.get("web_benchmark") is True and panel._SCRIPT.is_file())


def _recorded(handler, now):
    """Log a look at the state, not every repetition of an open screen's question."""
    if not handler.server.tailnet_host:
        return True
    run = now["run"] or {}
    seen = (now["state"], *(run.get(name) for name in ("run", "phase", "position", "transition", "outcome")))
    who = handler.user["staff_id"]
    # Concurrent polls must not refresh a failed audit or drop another viewer's entry.
    with _VIEWS_LOCK:
        at = time.monotonic()
        while _VIEWS:
            oldest = next(iter(_VIEWS))
            if at - _VIEWS[oldest][1] <= VIEW_GAP_S:
                break
            del _VIEWS[oldest]
        last = _VIEWS.get(who)
        if (last is None or last[0] != seen) and not handler._audit("view", "system_status", outcome="ok"):
            return False
        # Eviction can only cause an additional audit, never exempt a new read.
        _VIEWS.pop(who, None)
        if len(_VIEWS) >= _VIEWS_LIMIT:
            del _VIEWS[next(iter(_VIEWS))]
        _VIEWS[who] = seen, at
    return True


def status(handler):
    """The state from the files and locks alone, so that an open screen may ask every few seconds."""
    settings = panel.profile()
    if not panel.allowed(handler) or not panel.viewer(handler.server, settings):
        return handler._send(403)
    now = situation(handler.server)
    if not _recorded(handler, now):
        return handler._send(503)
    # While something runs, the results neither change nor are shown.
    found = results() if now["state"] == "idle" else {}
    handler._json(200, {**now, **found, "enabled": enabled(settings), "texts": texts()})


def _well_formed(body):
    if not isinstance(body, dict) or not isinstance(body.get("action"), str) or body["action"] not in _ACTIONS:
        return False
    if set(body) != _ACTIONS[body["action"]] | {"action"}:
        return False
    chosen = body.get("candidates", [""])
    return (isinstance(chosen, list) and 0 < len(chosen) <= llm_candidates.LIMIT + 2
            and all(isinstance(row, str) for row in chosen) and len(set(chosen)) == len(chosen)
            and ("candidates" not in body or all(_OPAQUE.fullmatch(row) for row in chosen))
            and all(isinstance(body[name], str) and 0 < len(body[name]) <= 80 for name in ("run", "plan") if name in body))


def change(handler, body):
    """``inspect``, ``plan`` and ``start`` need both permissions of profile.json. ``cancel`` does not: taking a
    permission away must not keep a comparison going."""
    if not panel.allowed(handler) or not handler._csrf_ok():
        return handler._send(403)
    settings, stopping = panel.profile(), isinstance(body, dict) and body.get("action") == "cancel"
    if stopping:
        if not panel.recovery_tenant(handler.server, settings):
            return handler._send(403)
    elif not enabled(settings) or not panel.tenant(handler.server, settings):
        return handler._send(403)
    if not _well_formed(body):
        return handler._send(400)
    try:
        if stopping:
            return cancel(handler, body["run"])
        if body["action"] == "start":
            start(handler.server, body["run"], body["plan"], panel.actor_of(handler))
            return handler._json(202, {"ok": True, "run": body["run"]})
        _require_idle(handler.server)
        found = inspect() if body["action"] == "inspect" else make_plan(handler.server, body["candidates"])
    except sw.Refused as refusal:
        return handler._json(409, {"error": known(getattr(refusal, "code", None))})
    except (OSError, subprocess.SubprocessError):
        return handler._json(503, {"error": "llm_run_failed"})
    handler._json(200, {"ok": True, **found})


def cancel(handler, run):
    """Ask this run, and no other, to stop. Repeating it is harmless; a run that is over is refused."""
    plan = _mine(run)
    if plan is None or not _busy(llm_runs.status(run)):
        return handler._json(409, {"error": "stale"})
    if not llm_runs.cancelled(run):
        llm_runs.cancel(run)
        panel.record_operation({"target": "series", "run": run, "actor": panel.actor_of(handler), "state": "cancelling",
                                "finished": int(time.time())})
    handler._json(202, {"ok": True, "run": run})
