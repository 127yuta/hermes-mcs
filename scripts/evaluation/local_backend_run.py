"""Measure several local models one after another, and return to the model that ran before.

``compare_local_backends.py series`` calls ``run`` with the operation lock held and the attachment OCR
paused. The original model comes first, then the others in the order of the plan. Each finishes every
short and long case with all repetitions before the next is loaded, one request at a time. Only
``llm_transition`` stops and starts models; ``llm_runs`` keeps the plan, the state and the results.

Whatever a server does not report is written as ``{"missing": reason}`` and never derived from another
number. An answer is not judged here: the results carry it as ``extract_bench_absolute`` reads it.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: E402,F401

import clinical_chunking  # noqa: E402
import extract_bench  # noqa: E402
import extract_bench_absolute as absolute  # noqa: E402
import extract_llm  # noqa: E402
import extract_llm_call_context  # noqa: E402
import extract_llm_provider  # noqa: E402
import llm_candidates  # noqa: E402
import llm_runs  # noqa: E402
import llm_switch as sw  # noqa: E402
import llm_transition as moves  # noqa: E402
import local_llm  # noqa: E402

LIMIT_S = 6 * 3600                      # the whole comparison, the way back included
CHANGE_S = moves.RELEASE_WAIT_S + 2 * sw.START_WAIT_S       # the longest change to another model
RESTORE_S = CHANGE_S + moves.IDLE_WAIT_S
SAMPLE_S = 5
PRESSURE_HOLD_S = 10                    # critical memory pressure for this long ends the measurement
COVER_CHARS = 16                        # the shortest piece of a body that counts as sent
STARTING = ("starting", "verifying")    # phases of the recovery record: a start has begun, nothing is confirmed
FORMATS = {"json_schema": "schema", "json_object": "object"}
STRICTEST = ("schema", "object", "plain")
ENOUGH = {"native": ("schema",), "post_validated": ("schema", "object")}
# The server's two counts of the same tokens: in ``usage``, and the parts of it in ``timings``.
COUNTED = {"prompt_n": ("prompt_tokens", ("prompt_n", "cache_n")), "predicted_n": ("completion_tokens", ("predicted_n",))}


class Stopped(llm_runs.RunRefused):
    """No further request is sent. The way back is next."""


def missing(reason):
    return {"missing": reason}


def _sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def group_rss(pgid):
    """Resident bytes of a process group, None when it has ended. Shared pages count once per process."""
    result = sw.run("/bin/ps", "-axo", "pgid=,rss=")
    rows = [row.split() for row in result.stdout.splitlines()]
    if result.returncode:
        raise ValueError("ps failed")
    sizes = [int(row[1]) for row in rows if len(row) == 2 and row[0] == str(pgid)]
    return sum(sizes) * 1024 if sizes else None


# ---- resources ----

class Monitor:
    """Reads memory and disk space at intervals, from before the first start until after the last stop.

    It only raises a flag; the measuring thread decides. ``sample`` also runs around every case."""

    def __init__(self, cancelled, deadline):
        self.record, self.cancelled, self.deadline = None, cancelled, deadline
        self.owner = 0                          # the position of the last model whose start was begun
        self.before = {}                        # position -> swap in use just before its start
        self.flag, self.critical_since, self.began = None, None, time.monotonic()
        self.series, self.lock, self.ended = [], threading.Lock(), threading.Event()
        self.thread = threading.Thread(target=self._loop, name="llm-run-monitor", daemon=True)

    def _loop(self):
        while not self.ended.wait(SAMPLE_S):
            self.sample()

    def start(self, record):
        self.record = record
        self.sample()
        self.thread.start()

    def stop(self):
        self.ended.set()
        if self.thread.is_alive():
            self.thread.join()

    def _position(self):
        """Whose reading this is: a model owns it from its start until it is released, also when it never
        became ready. None is the original on the way back."""
        back = self.record["phase"] in STARTING and self.record["next"] == moves.ORIGIN
        return None if back else self.owner

    def sample(self):
        with self.lock:
            now = time.monotonic()
            row = {"position": self._position(), "at": round(now - self.began, 1),
                   "rss": None, "pressure": None, "swap": None, "disk": None}
            unread = (OSError, ValueError, subprocess.SubprocessError, sw.Refused)
            group = self.record["group"]
            row["running"] = group is not None      # until ps shows that it has ended
            with suppress(*unread):
                row["rss"] = group_rss(group["pgid"]) if group else None
                row["running"] = row["rss"] is not None
            with suppress(*unread):
                memory = moves.observe()
                row.update(pressure=memory["pressure"], swap=memory["swap"])
            with suppress(*unread):
                row["disk"] = shutil.disk_usage(sw.ROOT).free
            self.series.append(row)
            critical = row["pressure"] is not None and row["pressure"] >= moves.PRESSURE_CRITICAL
            self.critical_since = (self.critical_since or now) if critical else None
            if self.flag is None:
                self.flag = ("llm_run_cancelled" if self.cancelled() else
                             "llm_run_disk_low" if row["disk"] is not None and row["disk"] < sw.RESERVE else
                             "llm_run_memory_pressure" if critical and now - self.critical_since >= PRESSURE_HOLD_S else
                             "llm_run_deadline" if now >= self.deadline else None)
            return self.flag

    def check(self):
        if flag := self.sample():
            raise Stopped(flag)

    def report(self, position):
        rows = [row for row in self.series if row["position"] == position]

        def seen(name, choose):
            values = [row[name] for row in rows if row[name] is not None]
            unread = name != "rss" or any(row["running"] for row in rows)
            return choose(values) if values else missing("unreadable" if rows and unread else "not_running")

        def swap_growth():
            """From just before the start; the original, which was running already, from its first reading."""
            values = [self.before[position]] if position in self.before else []
            values += [row["swap"] for row in rows]
            known = [value for value in values if value is not None]
            if len(known) > 1 and values[0] is not None:
                return max(known) - values[0]
            return missing("not_running" if not values else "unreadable" if None in values else "not_observed")
        return {"interval_seconds": SAMPLE_S, "samples": len(rows),
                "process": {"scope": "process_group", "rss_peak_bytes": seen("rss", max),
                            "unread": sum(row["running"] and row["rss"] is None for row in rows)},
                "host": {"pressure_max": seen("pressure", max),
                         "swap_growth_bytes": swap_growth(),
                         "disk_free_min_bytes": seen("disk", min),
                         "unread": sum(row["swap"] is None for row in rows)},
                "series": [[row[name] for name in ("at", "rss", "pressure", "swap", "disk")] for row in rows],
                "series_columns": ["seconds", "rss_bytes", "pressure", "swap_bytes", "disk_free_bytes"]}


# ---- one request ----

def answer(call):
    """What one request showed, in one form for every way of starting a model. Both present ones answer as
    an OpenAI chat completion, Strata without some of the counters; nothing is streamed."""
    body, response = call["body"], {}
    if call["status"] == 200:
        with suppress(ValueError, UnicodeDecodeError, RecursionError):
            response = json.loads(call["raw"].decode())
    response = response if isinstance(response, dict) else {}
    choices = response.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    wanted = body.get("response_format") or {}
    return {"kind": "repair" if call["route"] == "extract.repair" else "first",
            "seconds": call["ended"] - call["started"], "status": call["status"], "error": call["error"],
            # Cut off by the caller's limit, or answered too late to be used. Says nothing about the model.
            "late": call["deadline"] is not None and call["ended"] >= call["deadline"],
            "rejection": local_llm._rejection_kind(call["status"], call["raw"] or b""),
            "text": message.get("content"), "finish_reason": choice.get("finish_reason"),
            "usage": local_llm._usage_dict(response.get("usage")) or {},
            "timings": local_llm._timings_dict(response.get("timings")) or {},
            "messages": body["messages"], "format": FORMATS.get(wanted.get("type"), "plain"),
            "max_tokens": body.get("max_tokens"), "temperature": body.get("temperature"), "seed": body.get("seed")}


def unenforced(call):
    """Whether a complete answer shows that the server did not hold the model to the requested format. An
    empty or cut answer shows nothing, and neither does JSON with the wrong content: that is for the judge."""
    if call["format"] == "plain" or local_llm.acceptance_error(call) is not None:
        return False
    try:
        return not isinstance(json.loads(call["text"], strict=False), dict)
    except RecursionError:
        return False
    except ValueError:
        return True


def total(calls, read):
    """The sum over all answered requests, or why there is none. One unknown part leaves the sum unknown."""
    values = [read(call) for call in calls]
    unknown = [value for value in values if isinstance(value, dict)]
    return missing("no_answer") if not values else unknown[0] if unknown else sum(values)


def _count(call, source, name, reason):
    return call[source].get(name, missing(reason))


def rate(tokens, milliseconds):
    if isinstance(tokens, dict) or isinstance(milliseconds, dict):
        return tokens if isinstance(tokens, dict) else milliseconds
    return tokens / milliseconds * 1000 if milliseconds else missing("zero_interval")


def _confirmed(call, name):
    """The tokens of one interval, if the server's other count of them is there and agrees."""
    counted, parts = COUNTED[name]
    values = [*(_count(call, "timings", part, "not_reported") for part in parts),
              _count(call, "usage", counted, "usage_absent")]
    if unknown := [value for value in values if isinstance(value, dict)]:
        return unknown[0]
    return call["timings"][name] if sum(values[:-1]) == values[-1] else missing("token_count_mismatch")


def covered(body, texts):
    """Whether every part of the body was in what was sent. A long body goes out in pieces."""
    at = 0
    while at < len(body):
        low, high = 0, len(body) - at
        while low < high:                       # the longest part from here that one request contains
            middle = (low + high + 1) // 2
            low, high = (middle, high) if any(body[at:at + middle] in text for text in texts) else (low, middle - 1)
        if low < min(COVER_CHARS, len(body) - at):
            return False
        at += low
    return True


def _single(values):
    found = {json.dumps(value) for value in values}
    if len(found) != 1:
        return missing("differs_between_requests" if found else "not_sent")
    value = json.loads(found.pop())
    return missing("not_reported") if value is None else value


def condition_of(case):
    """One rule for all corpora: long means that the body does not fit one piece."""
    return "long" if len(case["body"]) > extract_llm._CHUNK_SIZE else "short"


def planned_conditions(suite):
    """The same order for sending, accounting for lost answers and checking the stored results."""
    groups = {name: [] for name in llm_runs.CONDITIONS}
    for item in absolute.plan(suite):
        name = condition_of(suite.cases[item["corpus"], item["case_id"]])
        groups[name].append(dict(item, condition=name))
    return groups


def measured(given, calls, seconds, *, condition, order, repetition, phase, began):
    """The numbers of one attempt (contract item 7), each with a value or the reason it has none."""
    answered = [call for call in calls if call["status"] == 200]
    first = [call for call in calls if call["kind"] == "first"]

    def timing(name):
        return total(answered, lambda call: _count(call, "timings", name, "not_reported"))

    def tokens_per_second(tokens, spent):
        return rate(total(answered, lambda call: _confirmed(call, tokens)), timing(spent))
    sent = [message["content"] for call in first for message in call["messages"] if message["role"] == "user"]
    finishes = [call["finish_reason"] for call in answered]
    spent = {name: timing(name) for name in ("prompt_ms", "predicted_ms")}
    return {
        "condition": condition, "order": order, "repeat": repetition, "phase": phase,
        "started_seconds": round(began, 3), "requests": len(calls),
        "repairs": sum(call["kind"] == "repair" for call in calls),
        "template_sha256": _sha([message["content"] for message in first[0]["messages"]
                                 if message["role"] == "system"]) if first else missing("not_sent"),
        "first_request_sha256": _sha(first[0]["messages"]) if first else missing("not_sent"),
        "format": _single([call["format"] for call in calls if call["rejection"] != "http_rejection"]),
        "max_tokens": _single([call["max_tokens"] for call in calls]),
        "temperature": _single([call["temperature"] for call in calls]),
        # ``chat`` has no seed; at temperature 0 none is needed.
        "seed": _single(["not_used" if call["seed"] is None else call["seed"] for call in calls]),
        # Nothing clears the server's cache between attempts, and no attempt is called cold.
        "cache": {"condition": "kept", "reused_tokens": timing("cache_n"), "evaluated_tokens": timing("prompt_n")},
        "truncated": {"input": not covered(given["body"], sent) if sent else missing("not_sent"),
                      "output": "length" in finishes if answered else missing("no_answer")},
        "finish_reason": "length" if "length" in finishes else _single(finishes) if finishes else missing("no_answer"),
        "prompt_tokens": total(answered, lambda call: _count(call, "usage", "prompt_tokens", "usage_absent")),
        "completion_tokens": total(answered, lambda call: _count(call, "usage", "completion_tokens", "usage_absent")),
        "seconds": {"total": seconds, "first_token": missing("not_streamed"),
                    "prompt": spent["prompt_ms"] if isinstance(spent["prompt_ms"], dict) else spent["prompt_ms"] / 1000,
                    "generation": spent["predicted_ms"] if isinstance(spent["predicted_ms"], dict)
                    else spent["predicted_ms"] / 1000},
        "tokens_per_second": {"prompt": tokens_per_second("prompt_n", "prompt_ms"),
                              "generation": tokens_per_second("predicted_n", "predicted_ms")}}


@contextmanager
def observed():
    """The generation requests sent in this block, in one form."""
    calls = []
    token = local_llm.call_observer.set(lambda call: calls.append(answer(call)))
    try:
        yield calls
    finally:
        local_llm.call_observer.reset(token)


# ---- the run ----

def match():
    """What the older comparison of two requires to be equal (``MATCH``), beyond the cases themselves, and
    the length an answer may have. It is stored with every condition, so that a later version does not judge it as its own."""
    return {"prompt_sha256": hashlib.sha256((extract_llm._PROMPT_HEAD + extract_llm._CTX_HEAD).encode()).hexdigest(),
            "generations": {"llm_extract": extract_llm.EXTRACT_VERSION,
                            "patient_context": extract_llm.PATIENT_CONTEXT_VERSION},
            "chunk_plan_version": clinical_chunking.PLAN_VERSION, "requested_chunk_size": extract_llm._CHUNK_SIZE,
            "max_tokens": extract_llm.MAX_TOKENS, "patient_state_mode": "off"}


class Series:
    def __init__(self, run, order, suite):
        self.run, self.order, self.suite = run, order, suite
        self.owed = planned_conditions(suite)
        planned = sum(map(len, self.owed.values()))
        self.began = time.monotonic()
        self.deadline = self.began + LIMIT_S - RESTORE_S
        self.record = None
        self.monitor = Monitor(lambda: llm_runs.cancelled(run), self.deadline)
        self.state = llm_runs.read_state(run)
        self.state.update(candidates=len(order), planned=planned * len(order), machine=llm_runs.machine())
        self.rows = [{
            "candidate": item.public(), "identity": item.identity, "weights_identity": item.weights_identity,
            "engine_build": item.engine_build, "config_sha256": item.config_sha256,
            "quantization": item.quantization or missing("not_declared"),
            "speculative": {"draft_file": any(role == "draft" for role, _path, _value in item.files)},
            "started_by_run": bool(index), "status": "not_started", "reasons": [], "planned": planned,
            "conditions": {name: {"planned": len(rows), "attempted": 0} for name, rows in self.owed.items()},
            "counts": dict.fromkeys(llm_runs.COUNTS, 0) | {"not_run": planned},
            "context": {"declared": item.context or missing("not_declared"), "observed": missing("not_started")},
            "structured_output": {"declared": item.structured_output or missing("not_declared"),
                                  "observed": missing("not_started")},
            "metrics": {"declared": list(item.metrics), "observed": []},
            "seconds": {"start_to_ready": missing("already_running" if not index else "not_started"),
                        "first_response": missing("already_running" if not index else "not_started"),
                        "stop_to_release": missing("not_stopped")},
        } for index, item in enumerate(order)]

    def save(self, **values):
        self.state.update(values)
        self.state["counts"] = {name: sum(row["counts"][name] for row in self.rows)
                                for name in llm_runs.COUNTS}
        try:
            llm_runs.write_state(self.run, self.state)
        except OSError:
            raise Stopped("llm_run_write_failed") from None

    def measure_all(self):
        """Every model in turn. Leaves early by an exception, with what is left counted as not run."""
        for position in range(len(self.order)):
            self.monitor.check()
            if position:
                if time.monotonic() + CHANGE_S > self.deadline:
                    raise Stopped("llm_run_deadline")
                self.save(phase="switching", position=position, condition=None, condition_done=0,
                          condition_planned=0, waiting="release_and_start")
                self.change(position)
                self.monitor.check()                # a start takes minutes
            self.measure(position)
        self.monitor.check()                        # a request to stop counts until the last case is stored

    def change(self, position):
        leaving, row = self.rows[position - 1]["seconds"], self.rows[position]

        def released(seconds):
            leaving["stop_to_release"] = seconds
            flag = self.monitor.sample()            # the last reading of the model that left
            if flag is None:                        # loading may add swap before the next reading
                self.monitor.before[position] = self.monitor.series[-1]["swap"]
                self.monitor.owner = position
            return flag
        try:
            seen = moves.advance(self.record, position - 1, stop=released)
        finally:
            phase = self.record["phase"]            # still "measuring" when it was refused before the stop
            if phase in ("stopping", "releasing") and isinstance(leaving["stop_to_release"], dict):
                leaving["stop_to_release"] = missing("not_observed")
            if phase not in (*STARTING, "measuring"):
                self.monitor.owner = position - 1   # released, and nothing was started after it
                self.monitor.before.pop(position, None)
            elif self.monitor.owner == position:    # it was started, whether or not it got ready
                self.begun(row)
                row["seconds"].update(start_to_ready=missing("not_ready"), first_response=missing("not_sent"),
                                      stop_to_release=missing("not_observed"))
        if seen is None:
            raise Stopped(self.monitor.flag)
        row["seconds"]["start_to_ready"] = seen["start_seconds"]
        row["notes"] = seen["notes"]

    def begun(self, row):
        row["status"] = "stopped"                   # until all of it is measured
        row["context"]["observed"] = row["structured_output"]["observed"] = missing("not_observed")

    def measure(self, position):
        row, entity = self.rows[position], moves.loaded(self.record)
        self.begun(row)
        self.save(phase="measuring", position=position, waiting="response")
        # The shared lock keeps every switch out; it is released before the next change of model.
        with sw.guard(sw.ROOT / "lock", False), sw.guard(sw.ROOT / "benchmark"):
            token = sw.evaluation_owner.set(entity)
            try:
                target = extract_llm._resolved_llm()
                if not sw.manages(target[0]) or target[1] != entity.model:
                    raise moves.TransitionRefused(moves.UNMANAGED)
                self.first_response(position, target)
                self.declared(position)
                for condition in llm_runs.CONDITIONS:
                    if not row["reasons"]:
                        self.condition(position, condition, target)
                if not row["reasons"]:
                    row["status"] = "measured"
            finally:
                sw.evaluation_owner.reset(token)

    def first_response(self, position, target):
        """The check of the answer format doubles as the first request after a start. Its result then holds
        for the whole model, so that no later attempt contains such a check."""
        row, key, problem = self.rows[position], tuple(target), {}
        # Another candidate may answer with the same model name.
        extract_llm_provider._store_format_cache(key, None, 0)
        moves.still_loaded(self.record)
        with observed() as calls:
            found = extract_llm_provider._probe_format(deadline=self.deadline, error_out=problem,
                                                       timeout=local_llm.TIMEOUT)
        answers = [call for call in calls if call["status"] == 200]     # a refused format generated nothing
        if position and calls:
            row["seconds"]["first_response"] = answers[0]["seconds"] if answers else missing(
                "no_answer" if all(call["status"] is None for call in calls) else
                "format_refused" if any(call["rejection"] == "http_rejection" for call in calls) else "http_error")
        self.monitor.check()
        if found is None or all(call["status"] is None for call in calls):
            raise Stopped("llm_run_no_response")
        extract_llm_provider._store_format_cache(key, found, math.inf)
        self.format_seen(position, [found])
        self.metrics_seen(row, calls)

    def metrics_seen(self, row, calls):
        if any(call["timings"] for call in calls) and "server_timings" not in row["metrics"]["observed"]:
            row["metrics"]["observed"].append("server_timings")

    def below(self, row, reason):
        """The model lacks what its registration promises: it fails, whatever else happens to the run."""
        row["status"] = "failed"
        if reason not in row["reasons"]:
            row["reasons"].append(reason)

    def format_seen(self, position, formats):
        """The least strict format in use counts. A server may accept the small schema of the first check and
        still refuse the real one, or accept it and not enforce it."""
        row, declared = self.rows[position], self.order[position].structured_output
        seen = row["structured_output"]
        before = [] if isinstance(seen["observed"], dict) else [seen["observed"]]
        if known := [*before, *formats]:
            seen["observed"] = max(known, key=STRICTEST.index)
            if declared and seen["observed"] not in ENOUGH[declared]:
                self.below(row, "structured_output_below_declared")

    def declared(self, position):
        """Compare the context length the registration promises with that of the loaded model."""
        row, item = self.rows[position], self.order[position]
        row["context"]["observed"] = min(slot["n_ctx"] for slot in sw.probe("/slots"))
        if item.context is not None and row["context"]["observed"] < item.context:
            self.below(row, "context_below_declared")

    def condition(self, position, condition, target):
        row, owed, results = self.rows[position], self.owed[condition], []
        self.save(condition=condition, condition_done=0, condition_planned=len(owed))
        try:
            for item in owed:
                self.monitor.check()
                results.append(self.attempt(position, item, target))
                row["conditions"][condition]["attempted"] += 1
                row["counts"]["not_run"] -= 1
                status = results[-1]["attempt"]["status"]
                row["counts"][status] += 1
                self.save(condition_done=len(results), done=self.state["done"] + 1)
                if ended := results[-1].pop("ended"):
                    self.monitor.check()            # a request cut off by the time limit is not a silent model
                    raise Stopped(ended)
                if row["reasons"]:                  # this case showed it; the others are not sent
                    break
            moves.still_loaded(self.record)
        finally:
            if results:                             # the answers leave memory with this list
                self.store(position, condition, {
                    "condition": condition, "planned": len(owed), "suite": self.suite.fingerprint,
                    "match": match(), "attempts": results})

    def store(self, position, name, data):
        try:
            llm_runs.write_result(self.run, position, name, data)
        except OSError:
            raise Stopped("llm_run_write_failed") from None

    def attempt(self, position, item, target):
        row, case = self.rows[position], self.suite.cases[item["corpus"], item["case_id"]]
        given = {name: case.get(name) for name in ("body", "context", "posted_at")}
        extract_llm_call_context._CALL_NOTES.defer_reason = None
        began, order = time.monotonic() - self.began, row["planned"] - row["counts"]["not_run"]
        with observed() as calls:
            output, meta, seconds = extract_bench.run_case(
                target, given["body"], context=given["context"], posted_at=given["posted_at"], deadline=self.deadline)
        self.metrics_seen(row, calls)
        # Only ``native`` promises that the server enforces the format, so there one such answer disproves it.
        # Anywhere else it is a mistake of the model, which the judge finds in the stored answer.
        native = self.order[position].structured_output == "native"
        self.format_seen(position, ["plain" if native and unenforced(call) else call["format"]
                                    for call in calls if call["status"] == 200])
        held = extract_llm_call_context._CALL_NOTES.defer_reason
        deferred = (held or "deferred") if output is extract_llm._DEFERRED else None
        # 503: the model is not there. The extraction keeps the first answer when this happens to a repair.
        unanswered = any((call["error"] or call["status"] == 503) and not call["late"] for call in calls)
        unfit = any(call["rejection"] == "context_overflow" for call in calls)
        # The time limit cut a request off, or held back a later piece or a repair. The model did not fail.
        limited = not unanswered and (held == "deadline" or any(call["late"] for call in calls)
                                      or output is not None and self.repair_withheld(meta, calls))
        ended = "llm_run_deadline" if limited else "llm_run_no_response" if deferred or unanswered else None
        if limited and not unfit or deferred and not calls:     # not all of it was sent: this attempt was not run
            self.monitor.check()
            raise Stopped(ended)
        output = None if deferred else output
        if unfit:
            # Smaller pieces may have gone through afterwards; this condition itself does not fit the model.
            status, reason = "unsupported", "context_too_short"
        elif output is None:
            status = "failed"
            reason = deferred or meta.get("failure_reason") or "no_result"
        elif unanswered:                                # what the first answers gave is kept beside it
            status, reason = "failed", "repair_unanswered"
        else:
            status, reason = "completed", None
        measure = measured(given, calls, seconds, condition=item["condition"], order=order,
                           repetition=item["repetition"], began=began,
                           phase="first" if item["repetition"] == 1 else "repeat")
        if status == "completed" and measure["truncated"]["input"] is True:
            status, reason = "truncated", "input_cut"
        return {
            "attempt": {
                "corpus": item["corpus"], "case_id": item["case_id"], "repetition": item["repetition"],
                "status": status, "status_reason": reason, "input_sha256": absolute.input_sha256(**given),
                "calls": [{"kind": call["kind"], "text": call["text"], "finish_reason": call["finish_reason"],
                           "transform": "none"} for call in calls
                          if isinstance(call["text"], str) and call["finish_reason"] in ("stop", "length")],
                "output": output},
            "measure": measure,
            "ended": ended}                         # why nothing may follow

    def repair_withheld(self, meta, calls):
        """Whether an accepted piece went without its repair for want of time. The piece after it resets the
        reason that the extraction keeps, so this counts: every piece starts with a first request."""
        needed = meta.get("first_pass_evaluated_chunks", 0) - meta.get("first_pass_accepted_chunks", 0)
        kinds = [call["kind"] for call in calls]
        sent = sum(kind == "repair" != before for before, kind in zip(kinds, kinds[1:], strict=False))
        # A repair waits for the time that the pieces after it need, and only then for want of time.
        reserve = extract_llm._MIN_REPAIR_S + extract_llm._MIN_CALL_S * (meta.get("completeness_chunks", 1) - 1)
        return needed > sent and self.deadline - time.monotonic() < reserve

    def go_back(self):
        """Restore the original model, whatever else could not be written."""
        with suppress(Stopped):
            self.save(phase="restoring", waiting="restore")
        began = time.monotonic()
        # In any other phase nothing was started, and the model that ran last was stopped before this.
        last = self.monitor.owner if self.record["phase"] in (*STARTING, "measuring") else 0
        seen = moves.restore(self.record)
        self.monitor.sample()
        if last:
            self.rows[last]["seconds"]["stop_to_release"] = seen.get("release_seconds", missing("not_observed"))
        return {"total": time.monotonic() - began,
                "start_to_ready": seen.get("start_seconds", missing("not_restarted"))}

    def finish(self, restored):
        """The candidates' own records come last: the stop of the last one belongs to them."""
        for position, row in enumerate(self.rows):
            resources = self.monitor.report(position)
            if not isinstance(resources["process"]["rss_peak_bytes"], dict):
                row["metrics"]["observed"].append("process_rss")
            row["metrics"]["missing"] = sorted(set(row["metrics"]["declared"]) - set(row["metrics"]["observed"]))
            self.store(position, "candidate", dict(row, resources=resources, restore_seconds=restored))


def _checked_plan(run):
    """The plan as it was confirmed. Everything here comes before the first stop."""
    settings = sw.read_profile()
    if settings.get("web_switch") is not True or settings.get("web_benchmark") is not True:
        raise llm_runs.RunRefused("llm_run_disabled")
    kept = llm_runs.read_plan(run)
    plan = llm_candidates.confirm(kept["plan_id"], kept["selection"], memory=moves.observe())
    # Leaving out what equals another candidate loses nothing. Any other gap would show only after hours.
    if rows := [row for row in plan.excluded if row["reason"] != "same_entity"]:
        refusal = llm_runs.RunRefused("llm_run_not_ready")
        refusal.excluded = rows
        raise refusal
    for item in plan.order[1:]:
        if item.launch == llm_candidates.LAUNCH_STRATA:
            command = llm_candidates.launch_spec(item)["argv"]
            try:
                failed = sw.run(*command, "--plan", "--output", "json").returncode
            except (OSError, subprocess.SubprocessError):
                failed = True
            if failed:
                raise llm_runs.RunRefused("llm_run_plan_failed")
    return plan


def run(name, *, suite=None):
    """Carry out one planned run. Raises after the original model is back when not all of it was measured."""
    with llm_runs.held(name):
        state = llm_runs.read_state(name)
        if state["phase"] != "planned":
            raise llm_runs.RunRefused("llm_run_finished")
        os.environ["MCS_SYNTHETIC_EVALUATION"] = "1"
        try:
            if llm_runs.cancelled(name):
                raise Stopped("llm_run_cancelled")
            suite = suite or absolute.load_suite()
            extract_bench.require_synthetic(list(suite.cases.values()))
            series = Series(name, _checked_plan(name).order, suite)
            series.save(phase="preparing", code=None)
            series.record = moves.reserve(name, series.order[0], series.order[1:])
        except BaseException as error:
            _not_started(name, state, error)
            raise
        _carry_out(series)


def _not_started(name, state, error):
    """Nothing was stopped. The plan stays usable, except after a request to stop."""
    code = getattr(error, "code", None) or "llm_run_failed"
    if isinstance(error, sw.Refused):
        error.untouched = True
    state.update(code=code)
    if code == "llm_run_cancelled":
        state.update(phase="finished", outcome="stopped", restored=True)
    with suppress(OSError):
        llm_runs.write_state(name, state)


def _carry_out(series):
    failure = None
    try:
        try:
            series.monitor.start(series.record)
            series.measure_all()
        except BaseException as error:              # also an interrupt: the way back comes first
            failure = error
        restored = series.go_back()
    except BaseException as error:                  # the recovery record is left, and with it the hold on requests
        with suppress(Stopped):
            series.save(phase="finished", outcome="unrestored", waiting=None, restored=False,
                        code=getattr(error, "code", None) or "llm_run_failed")
        raise
    finally:
        series.monitor.stop()
    try:
        series.finish(restored)
    except Stopped as error:
        failure = failure or error
    try:
        series.save(phase="finished", outcome="stopped" if failure else "completed", waiting=None, restored=True,
                    code=failure and (getattr(failure, "code", None) or "llm_run_failed"))
    except Stopped as error:
        failure = failure or error
    if failure is not None:
        failure.untouched = False
        raise failure
