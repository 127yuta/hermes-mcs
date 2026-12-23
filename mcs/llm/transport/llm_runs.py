"""What one comparison of several local models keeps on disk, for the program that runs it and the screen.

``~/.mcs-llm-switch/runs/<run>/`` holds the fixed plan, the state, a request to stop, the lock of the
process that carries it out, and the results. This module only reads and writes those files: the order of
the models and the measurements belong to ``scripts/evaluation/local_backend_run.py``, stopping and
starting a model to ``llm_transition``.

The plan, the state and ``status`` carry identifiers, codes and counts only. ``results/`` holds synthetic
inputs' answers and stays inside the folder until the run is published; then only ``result.json`` or
``diagnosis.json`` is left. Those two are made by ``scripts/evaluation/local_backend_results.py`` and are
written once: the last successful result survives whatever a later run does.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager, suppress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time

import llm_candidates
import llm_operation
import llm_switch as sw
import mcs_util
import safe_io

VERSION = 1
LIMIT = 1024 * 1024
LOCK_WAIT_S = 2                 # ``alive`` holds the lock for an instant
DAY = 86400
KEEP = 20                       # runs of this tenant, counted apart for published and unpublished ones
KEEP_DAYS = 90
UNPUBLISHED_DAYS = 7            # a plan nobody started, or answers that could not be published
REPORTS = {"result": "result.json", "diagnosis": "diagnosis.json"}
HISTORY = ("saved", "off", "failed")
CONDITIONS = ("short", "long")
PHASES = ("planned", "preparing", "measuring", "switching", "restoring", "finished")
OUTCOMES = ("completed", "stopped", "unrestored")
COUNTS = ("completed", "failed", "truncated", "unsupported", "not_run")     # of attempts
_RUN = re.compile(r"[a-z0-9-]{1,40}")
_RESULT = re.compile(r"[a-z]{1,20}")

MESSAGES = {
    "llm_run_cancelled": "比較を中止しました",
    "llm_run_deadline": "比較の時間の上限に達したため、残りを測らずに終えました",
    "llm_run_disabled": "モデルの比較が許可されていません。profile.json の web_switch と web_benchmark を確認してください",
    "llm_run_disk_low": "ディスクの空きが少ないため、残りを測らずに終えました",
    "llm_run_failed": "比較を続けられない問題が起きたため、残りを測らずに終えました",
    "llm_run_history_failed": "比較の結果は保存しましたが、履歴に追加できませんでした",
    "llm_run_finished": "この比較はすでに実行されています。新しい計画を作ってください",
    "llm_run_invalid": "比較の計画を読み取れません。新しい計画を作ってください",
    "llm_run_memory_pressure": "メモリの圧迫が続いたため、残りを測らずに終えました",
    "llm_run_no_response": "モデルが応答しないか、要求を送れなかったため、残りを測らずに終えました",
    "llm_run_not_ready": "選んだ候補に測れないものがあります。登録とファイルを確認し、"
                         "llm_candidates.py fingerprint を実行してから、新しい計画を作ってください",
    "llm_run_not_started": "この比較はまだ実行されていないので、結果がありません",
    "llm_run_plan_failed": "モデルの起動計画を確認できません。登録と Strata の設定を確認してください",
    "llm_run_publish_failed": "測定は終わりましたが、結果をまとめて保存できませんでした。前回の結果は変わりません。"
                              "空き容量が足りないときは、空きを作って保存し直してください。"
                              "応答や測定記録に欠落や破損があるとき、または計画と合わないときは、新しい計画で測り直してください",
    "llm_run_scoring_changed": "測定した後に採点の版か測定の条件が変わったため、結果を判定できません。"
                               "前回の結果は変わりません。新しい計画を作って測り直してください",
    "llm_run_write_failed": "測定の結果を保存できないため、残りを測らずに終えました",
}

# What a result says about one task, and why.
TASKS = {"extraction": "情報抽出", "tasks_deadlines": "対応タスク・期限", "summary": "要約",
         "structured_output": "JSON形式"}
DECISIONS = {
    "keep": "現行維持",
    "equal": "同等",
    "recommend": "推薦",
    "none": "推薦なし",
    "review": "要確認",
}
_DECISION_TEXT = {
    "baseline_not_eligible": ("review", "現行のモデルが基準を満たさないため、差を出していません"),
    "baseline_review_pending": ("review", "現行のモデルに、人が確認する項目が残っています"),
    "baseline_time_missing": ("review", "現行のモデルの処理時間に欠測があり、順位を付けられません"),
    "candidate_review_pending": ("review", "候補に、人が確認する項目が残っています"),
    "candidate_unranked": ("review", "基準を満たした候補はありますが、測定の条件がそろわず、順位を付けられません"),
    "current_fastest": ("keep", "基準を満たした候補より、現行のモデルの処理時間が短いためです"),
    "faster_with_quality": ("recommend", "基準を満たし、同じ入力の処理時間が現行のモデルより短いためです"),
    "no_eligible_candidate": ("none", "基準を満たした候補がありません"),
    "no_eligible_model": ("none", "現行のモデルも候補も、基準を満たしていません"),
    "within_margin": ("equal", "基準を満たし、同じ入力の処理時間の差が5%以内です"),
}
DECISION_FOR = {key: kind for key, (kind, _) in _DECISION_TEXT.items()}
DECISION_REASONS = {key: text for key, (_, text) in _DECISION_TEXT.items()}
# Why a model is not recommended, or not ranked, for a task.
MODEL_REASONS = {
    "attempts_unpaired": "現行のモデルと測定した件数がそろっていません",
    "below_threshold": "合格率が基準に届きません",
    "condition_differs": "現行のモデルと測定の条件が違います",
    "condition_missing": "照合に必要な測定の条件が記録されていません",
    "critical_mistake": "重大な誤りがあります",
    "declaration_unmet": "登録した文脈長か応答形式に届きません",
    "identity_duplicated": "同じ中身のモデルを2回測っています",
    "identity_missing": "モデルの中身を識別できません",
    "incomplete": "未実施か無効の測定があり、必要な件数に足りません",
    "not_measured": "最後まで測定していません",
    "record_invalid": "測定の記録が壊れているか、重複しています",
    "review_pending": "人が確認する項目が残っています",
    "scoring_differs": "測定したときと採点の版か条件が違います",
    "time_missing": "処理時間に欠測があります",
}
# Whether a registered model has a result that still counts (``standing``), and why one no longer does.
STANDINGS = {
    "measured": "測定済み",
    "changed": "要再評価",
    "unmeasured": "未測定",
    "unverified": "識別情報を確認できません",
}
OUTDATED = {
    "machine_changed": "測定した Mac と、いまの Mac が同じ構成だと確認できません",
    "scoring_changed": "採点の版か測定の条件が変わりました",
    "baseline_changed": "現行のモデルか、その設定が変わりました",
    "model_changed": "測定した候補が変更されたか、登録から外れました",
}


class RunRefused(sw.Refused):
    """Why a comparison did not start, or ended before all of it was measured."""

    def __init__(self, code):
        super().__init__(f"{code}: {MESSAGES[code]}")
        self.code, self.untouched = code, True      # whether no model was stopped for it


def folder(run):
    if not isinstance(run, str) or not _RUN.fullmatch(run):
        raise RunRefused("llm_run_invalid")
    place = sw.ROOT / "runs" / run
    if place.parent.is_symlink() or place.is_symlink():
        raise RunRefused("llm_run_invalid")
    return place


def _write(path, data):
    safe_io.atomic_write(str(path), lambda stream: json.dump(data, stream, ensure_ascii=False, allow_nan=False),
                         0o600, makedirs=False)


def _read(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            raw = stream.read(LIMIT + 1)
        data = mcs_util.strict_json(raw.decode()) if len(raw) <= LIMIT else None
    except (OSError, ValueError, RecursionError):
        raise RunRefused("llm_run_invalid") from None
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != VERSION:
        raise RunRefused("llm_run_invalid")
    return data


def machine():
    """What the times depend on besides the model: the kind of Mac, without anything that names this one.
    None when it cannot be read, which matches no other reading."""
    try:
        result = sw.run("/usr/sbin/sysctl", "-n", "hw.model", "machdep.cpu.brand_string", "hw.ncpu", "hw.memsize")
        model, chip, cores, memory = result.stdout.strip().split("\n")
        return {"model": sw.model_label(model), "chip": sw.model_label(chip),
                "cores": int(cores), "memory_bytes": int(memory)} if not result.returncode else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


# ---- plan and state ----

def create(plan, selection):
    """Keep a plan of ``llm_candidates.plan(selection)`` and return the name of its run. Starts nothing."""
    run = f"{int(time.time())}-{secrets.token_hex(4)}"
    place = folder(run)
    place.parent.mkdir(mode=0o700, exist_ok=True)
    place.mkdir(mode=0o700)
    (place / "results").mkdir(mode=0o700)
    _write(place / "plan.json", {
        "version": VERSION, "run": run, "plan_id": plan.plan_id, "selection": list(selection),
        "tenant_home": mcs_util.HOME, "created": int(time.time()), "plan": plan.public()})
    write_state(run, {
        "phase": "planned", "outcome": None, "code": None, "restored": None, "waiting": None,
        "position": None, "candidates": len(plan.order), "condition": None,
        "condition_done": 0, "condition_planned": 0, "done": 0, "planned": None, "machine": None,
        "counts": dict.fromkeys(COUNTS, 0), "measured": None, "history": None, "publish_code": None})
    return run


def read_plan(run):
    data = _read(folder(run) / "plan.json")
    plan = data.get("plan")
    if (data.get("run") != run or not isinstance(data.get("plan_id"), str)
            or not isinstance(data.get("selection"), list) or not all(isinstance(key, str) for key in data["selection"])
            or not isinstance(plan, dict) or plan.get("plan") != data["plan_id"]
            or not isinstance(plan.get("order"), list) or len(plan["order"]) < 2
            or not all(isinstance(item, dict) and isinstance(item.get("candidate"), str) for item in plan["order"])
            or not isinstance(plan.get("excluded"), list)):
        raise RunRefused("llm_run_invalid")
    return data


def write_state(run, state):
    _write(folder(run) / "state.json", dict(state, version=VERSION, run=run, updated=int(time.time())))


def read_state(run):
    data = _read(folder(run) / "state.json")
    if (data.get("run") != run or data.get("phase") not in PHASES or type(data.get("updated")) is not int
            or not {"code", "outcome", "restored", "position", "condition", "condition_done"} <= data.keys()
            or data["outcome"] not in (None, *OUTCOMES) or data["condition"] not in (None, *CONDITIONS)
            or data["code"] is not None and not isinstance(data["code"], str)
            or data["restored"] is not None and type(data["restored"]) is not bool
            or type(data["condition_done"]) is not int or data["condition_done"] < 0):
        raise RunRefused("llm_run_invalid")
    return data


# ---- stopping, and whether it still runs ----

def cancel(run):
    """Ask the run to stop. It works from any process: the run looks for the file before each request."""
    place = folder(run)
    if not (place / "plan.json").exists():
        raise RunRefused("llm_run_invalid")
    os.close(os.open(place / "cancel", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600))


def cancelled(run):
    return os.path.lexists(folder(run) / "cancel")


@contextmanager
def held(run):
    """The lock of the process that carries the run out, from before its first check to its last write."""
    if not (folder(run) / "plan.json").exists():
        raise RunRefused("llm_run_invalid")
    with ExitStack() as stack:
        try:
            stack.enter_context(sw.guard(folder(run) / "lock", wait_s=LOCK_WAIT_S))
        except sw.SwitchBusy:
            raise llm_operation.OperationRefused("llm_operation_busy") from None
        yield


def alive(run):
    path = folder(run) / "lock"
    if not path.exists():
        return False
    try:
        with sw.guard(path, False):
            return False
    except sw.SwitchBusy:
        return True


def status(run):
    """The state as the files and the lock show it now, also after a restart of the screen's server.

    ``interrupted``: the process ended without its last write. ``recovery_required``: this run's recovery
    record is left and nobody is working on it. ``transition``: the step of the change of model.
    ``published``: which report there is. ``history`` and ``publish_code`` tell what became of it, apart from
    ``code`` and ``restored``, which are about the measurement and the way back."""
    running, state = alive(run), read_state(run)    # in this order: a run that ends in between has written its state
    record = _recovery(run)
    report = read_report(run)
    return dict({"history": None, "publish_code": None, **state}, published=report and report["kind"], alive=running,
                cancel_requested=cancelled(run), transition=record,
                interrupted=not running and state["phase"] not in ("planned", "finished"),
                recovery_required=not running and record is not None)


def _recovery(run):
    """The phase in the recovery record when it belongs to this run."""
    try:
        with open(sw.ROOT / "restore.json", "rb") as stream:
            record = json.loads(stream.read(4 * LIMIT))
        return str(record["phase"]) if record["run"] == run else None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


# ---- results ----

def _result_path(run, position, name):
    if (type(position) is not int or not 0 <= position <= llm_candidates.LIMIT + 2
            or not isinstance(name, str) or not _RESULT.fullmatch(name)):
        raise ValueError("llm_run_invalid")
    place = folder(run) / "results" / str(position)
    if place.parent.is_symlink() or place.is_symlink():
        raise ValueError("llm_run_invalid")
    return place / (name + ".json")


def write_result(run, position, name, data):
    """``results/<position>/<name>.json``: position 0 is the original model, then the order of the plan."""
    path = _result_path(run, position, name)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    _write(path, dict(data, version=VERSION, run=run, position=position))


def read_result(run, position, name):
    """One result, or None when that part was not measured."""
    try:
        path = _result_path(run, position, name)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            data = mcs_util.strict_json(stream.read())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        raise RunRefused("llm_run_invalid") from None
    if (not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != VERSION
            or data.get("run") != run or type(data.get("position")) is not int or data["position"] != position
            or name in CONDITIONS and data.get("condition", name) != name):
        raise RunRefused("llm_run_invalid")
    return data


# ---- reports ----

def _published(place):
    kinds = [kind for kind, name in REPORTS.items() if os.path.lexists(place / name)]
    if len(kinds) > 1:
        raise RunRefused("llm_run_invalid")
    return kinds[0] if kinds else None


def _valid_decision(row, models, task, *, history=False):
    if (not isinstance(row, dict) or row.get("decision") not in DECISIONS
            or DECISION_FOR.get(row.get("reason")) != row["decision"]):
        return False
    for name in (("positions",) if history else ("positions", "pending")):
        positions = row.get(name)
        if (not isinstance(positions, list) or not all(type(pos) is int and 0 < pos < len(models) for pos in positions)
                or len(set(positions)) != len(positions)):
            return False
    if bool(row["positions"]) != (row["decision"] in ("recommend", "equal")):
        return False
    if not history:
        pending = [i for i, model in enumerate(models) if i and model["tasks"][task]["state"] == "review"]
        if row["pending"] != pending:
            return False
    if row["decision"] in ("recommend", "equal", "keep"):
        for pos in (0, *row["positions"]):
            model = models[pos]
            if history and not {"tasks", "critical", "status"} & model.keys():
                continue    # older summaries only named the models
            state = model["tasks"][task]
            if (model["status"] != "measured" or type(model["critical"]) is not int or model["critical"] != 0
                    or (state if history else state["state"]) != "eligible"):
                return False
    return True


def valid_history(row):
    """An older entry has no measurements or pending decisions. It still needs identifiable models."""
    try:
        return (isinstance(row["run"], str) and _RUN.fullmatch(row["run"]) is not None
                and type(row["recorded"]) is int and isinstance(row["models"], list) and bool(row["models"])
                and all(isinstance(model, dict) and type(model["position"]) is int
                        and model["position"] == i and isinstance(model["name"], str)
                        for i, model in enumerate(row["models"]))
                and isinstance(row["decisions"], dict) and bool(row["decisions"])
                and all(_valid_decision(decision, row["models"], task, history=True)
                        for task, decision in row["decisions"].items()))
    except (KeyError, TypeError, IndexError):
        return False


def _valid_model(row, position):
    if (type(row["position"]) is not int or row["position"] != position
            or not all(isinstance(row[key], str) for key in ("name", "key", "status", "identity", "short", "quantization"))
            or not all(isinstance(row[key], dict) for key in ("times", "counts", "seconds", "speed", "process", "host", "tasks"))
            or "critical" not in row or not all(isinstance(row[name], dict) and "declared" in row[name]
                                                for name in ("context", "structured_output"))):
        return False
    return (type(row["counts"]["planned"]) is int and "failure_rate" in row["counts"]
            and isinstance(row["times"]["all"], dict) and {"median", "p95"} <= row["times"]["all"].keys()
            and row["tasks"].keys() == TASKS.keys()
            and all(isinstance(task["reasons"], list) and task["state"] in ("eligible", "ineligible", "unranked", "review")
                    and (task["state"] != "eligible" or row["identity"] and not task["reasons"]
                         and all(type(task[k]) is int and task[k] == 0 for k in ("invalid", "review")))
                    for task in row["tasks"].values()))


def _valid_report(data, run, kind):
    """Check the fields used by the history, the screen and the command before trusting or retiring a run."""
    try:
        if (data["run"] != run or data["kind"] != kind or type(data["recorded"]) is not int
                or not isinstance(data["scoring"]["key"], str) or not data["scoring"]["key"]
                or not isinstance(data["models"], list) or len(data["models"]) < 2
                or not all(_valid_model(row, pos) for pos, row in enumerate(data["models"]))):
            return False
        if kind == "diagnosis":
            return data["decisions"] is None
        return (kind == "result" and data["outcome"] == "completed" and data["restored"] is True
                and isinstance(data["decisions"], dict) and data["decisions"].keys() == TASKS.keys()
                and all(_valid_decision(row, data["models"], task) for task, row in data["decisions"].items()))
    except (KeyError, TypeError, IndexError):
        return False


def read_report(run):
    """The published result or diagnosis of a run, or None. Its ``kind`` tells which."""
    kind = _published(folder(run))
    if kind is None:
        return None
    data = _read(folder(run) / REPORTS[kind])
    if not _valid_report(data, run, kind):
        raise RunRefused("llm_run_invalid")
    return data


def publish(run, report):
    """Keep a report. The first one stands: publishing again changes nothing and returns it.

    A result exists only once the original model is confirmed, so never beside a recovery record."""
    if (kept := read_report(run)) is not None:
        return kept
    if os.path.lexists(sw.ROOT / "restore.json"):
        raise llm_operation.OperationRefused("llm_recovery_required")
    data = dict(report, version=VERSION, run=run)
    try:
        raw_size = len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode())
    except ValueError:
        raise RunRefused("llm_run_publish_failed") from None
    if raw_size > LIMIT:
        raise RunRefused("llm_run_publish_failed")
    if not _valid_report(data, run, report.get("kind")):
        raise ValueError("llm_run_invalid")
    try:
        _write(folder(run) / REPORTS[report["kind"]], data)
    except OSError:
        raise RunRefused("llm_run_publish_failed") from None
    return data


def reports():
    """This tenant's reports, newest first. One that cannot be read is left out."""
    found = []
    for plan in plans():
        with suppress(RunRefused):
            if report := read_report(plan["run"]):
                found.append(report)
    return sorted(found, key=lambda report: (report["recorded"], report["run"]), reverse=True)


def _same_machine(report, here):
    return here is not None and report.get("machine") == here


def _registered(item):
    """What ties a registered model to its measurement: the contents, and what the registration promises, because
    a model that falls short of that is not eligible. The same shape as ``_measured``."""
    absent = {"missing": "not_declared"}
    return [item.identity, item.context or absent, item.structured_output or absent]


def _measured(model):
    return [model["identity"], model["context"]["declared"], model["structured_output"]["declared"]]


def standing(item, known, scoring, here):
    """What the results in ``known`` (``reports()``) say about a registered model as it is now: a key of
    ``STANDINGS`` and the run. Only the identity of the contents, the declared context length and response format,
    the scoring key and the Mac (``here``, from ``machine()``) count. A new name keeps a result; new contents or
    declarations under an old id, another way of scoring or another Mac do not. Neither does a model whose
    measurement could not be judged (``critical`` is then a reason and not a number)."""
    seen = False
    for report in known:
        for model in report["models"] if report["kind"] == "result" else ():
            same = bool(item.identity) and model["identity"] == item.identity
            if (same and _measured(model) == _registered(item) and report["scoring"]["key"] == scoring and _same_machine(report, here)
                    and model["status"] in ("measured", "failed") and type(model["critical"]) is int):
                return {"state": "measured", "run": report["run"], "recorded": report["recorded"]}
            seen = seen or same or model["key"] == item.key
    return {"state": "unverified" if not item.identity else "changed" if seen else "unmeasured",
            "run": None, "recorded": None}


def recheck(report, inventory, scoring, here):
    """Reasons a result no longer applies, separate from checks that could not be made.

    A candidate may match under a new id. Only the ones that no longer match by contents need a look at
    the registration: a missing id in an unreadable list is not evidence of a removal."""
    now = [_registered(item) for item in inventory.candidates if item.identity]
    current = inventory.baseline
    first, *others = report["models"]
    changed, unchecked = [], set()
    if here is None or report.get("machine") is None:
        unchecked.add("machine_changed")
    elif not _same_machine(report, here):
        changed.append("machine_changed")
    if scoring is None:
        unchecked.add("scoring_changed")
    elif report["scoring"]["key"] != scoring:
        changed.append("scoring_changed")
    if not (current and current.identity):
        unchecked.add("baseline_changed")
    elif _measured(first) != _registered(current):
        changed.append("baseline_changed")
    readable = {item.key for item in inventory.candidates if item.identity}
    unread = {item.key for item in inventory.candidates if not item.identity}
    incomplete = getattr(inventory, "definitions_broken", False) or "" in unread
    for model in others:
        if _measured(model) in now:
            continue
        if model["key"] not in readable and (model["key"] in unread or incomplete):
            unchecked.add("model_changed")
        elif "model_changed" not in changed:
            changed.append("model_changed")
    return changed, sorted(unchecked)


def outdated(report, inventory, scoring, here):
    """All reasons not to rely on this result now, including checks that could not be made."""
    changed, unchecked = recheck(report, inventory, scoring, here)
    return [code for code in OUTDATED if code in changed or code in unchecked]


# ---- cleaning up ----

def _names():
    """The runs on disk. A link is not one."""
    if (sw.ROOT / "runs").is_symlink():
        return []
    with suppress(OSError):
        return [entry.name for entry in os.scandir(sw.ROOT / "runs")
                if _RUN.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)]
    return []


def belongs_here(plan):
    """Only a readable, absolute tenant path can identify this office."""
    home = plan.get("tenant_home")
    with suppress(OSError, RuntimeError, ValueError):
        return isinstance(home, str) and Path(home).is_absolute() and Path(home).resolve() == Path(mcs_util.HOME).resolve()
    return False


def plans():
    """Yield only the plans known to belong to this office."""
    for run in _names():
        with suppress(OSError, RunRefused):
            plan = read_plan(run)
            if belongs_here(plan):
                yield plan


def drop_answers(run):
    """Remove the answers and what an interrupted write left. Only for a run with a report, by its holder."""
    place = folder(run)
    if read_report(run) is None:
        return
    with suppress(OSError):
        shutil.rmtree(place / "results")
    for left in place.glob(safe_io.ATOMIC_TMP_PREFIX + "*" + safe_io.STAGING_SUFFIX):
        with suppress(OSError):
            left.unlink()


def tidy(keep):
    """Remove this tenant's old runs, except ``keep`` and the newest result. The caller holds the operation lock.

    A recovery record may name a run or be unreadable, so while one is left nothing is removed. A run that is
    being carried out holds its lock."""
    if os.path.lexists(sw.ROOT / "restore.json"):
        return
    now, groups = time.time(), {True: [], False: []}
    for plan in plans():
        # An unrecognised folder or an unreadable plan proves no ownership. Neither counts against this
        # tenant's limit. A damaged report is not evidence that its answers can be discarded either.
        with suppress(OSError, RunRefused):
            run = plan["run"]
            place = folder(run)
            report = read_report(run)
            kind = report["kind"] if report else None
            path = place / REPORTS[kind] if kind else place
            groups[kind is not None].append((path.stat().st_mtime, run))
    kept = {keep, next((report["run"] for report in reports() if report["kind"] == "result"), None)}
    for published, days in ((True, KEEP_DAYS), (False, UNPUBLISHED_DAYS)):
        for index, (at, run) in enumerate(sorted(groups[published], reverse=True)):
            with suppress(OSError, sw.SwitchBusy, RunRefused):
                if run in kept or index < KEEP and at >= now - days * DAY:
                    if published and run != keep and (folder(run) / "results").is_dir():
                        with sw.guard(folder(run) / "lock"):
                            drop_answers(run)
                    continue
                with sw.guard(folder(run) / "lock"):
                    shutil.rmtree(folder(run))
