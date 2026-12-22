"""Judge what a comparison of several local models measured, and decide per task whether one is better.

Pure functions: dicts in, dicts out. ``compare_local_backends.py`` reads the measurements and publishes what
this returns. The judgement of an answer belongs to ``extract_bench_absolute``; nothing here re-scores one.
The precision and recall per field of the two older corpora come from ``extract_bench`` and are shown only.

The order never changes: the same conditions, then the quality criteria, then the total time on the same
input. A model that fails an earlier step is not ranked, however fast it is, and tokens per second never
decide. What is returned has a fixed set of items: no answer, no case id, no path. The codes have their
texts in ``llm_runs``.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: E402,F401

import extract_bench  # noqa: E402
import extract_bench_absolute as absolute  # noqa: E402
import extract_schema  # noqa: E402
import llm_candidates  # noqa: E402
import llm_runs  # noqa: E402
import llm_switch as sw  # noqa: E402
from stats_math import finite_number  # noqa: E402

# Changing any of these changes what a stored result says, so they are stored with it and part of its key.
RULES = {
    "version": 1,
    "equal_margin": 0.05,           # total times this close, relative to the current model's, count as equal
    "median_minimum": 3,            # fewer completed attempts give no median
    "p95_minimum": 20,              # with fewer, the nearest rank of p95 is simply the maximum
    "percentile": "nearest_rank"}
# What must be the same for two models. What the comparison is about (the model, its quantization, engine,
# settings and the answer format the server accepts) is kept with each model instead.
CONTROLS = ("condition", "order", "repeat", "phase", "template_sha256", "first_request_sha256",
            "max_tokens", "temperature", "seed")
_TOKEN = re.compile(r"[a-zA-Z0-9_.-]{1,64}")
_VERDICTS = {"critical": "critical_mistake", "incomplete": "incomplete", "below_threshold": "below_threshold"}
_WORST_FIRST = ("invalid", "failed", "review", "passed")
_DAMAGED = (ValueError, KeyError, TypeError, AttributeError, IndexError)


def missing(reason):
    return {"missing": reason}


def token(value):
    """A code, name or hash of our own; anything else could be text from elsewhere."""
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else None


def value_of(value):
    """A measured value or the reason it has none."""
    if finite_number(value) or type(value) is bool:
        return value
    if isinstance(value, dict) and set(value) == {"missing"}:
        return missing(token(value["missing"]) or "unreadable")
    return token(value) or missing("unreadable")


def picked(source, *names):
    source = source if isinstance(source, dict) else {}
    return {name: value_of(source[name]) if name in source else missing("not_recorded") for name in names}


def ratio(part, whole):
    return part / whole if whole else missing("no_cases")


def key_of(fingerprint, match):
    """Names the way of measuring and judging. Results with another key are never mixed or taken as current."""
    return hashlib.sha256(json.dumps([RULES, fingerprint, match], sort_keys=True).encode()).hexdigest()


# ---- one model ----

def _spread(values, unmeasured=0):
    ordered = extract_bench._duration_percentiles(values)
    return {"n": len(values), "unmeasured": unmeasured,
            "median": ordered["p50_s"] if len(values) >= RULES["median_minimum"] else missing("few_samples"),
            "p95": ordered["p95_s"] if len(values) >= RULES["p95_minimum"] else missing("few_samples")}


def _seconds(record):
    value = record["measure"]["seconds"]["total"]
    return value if finite_number(value) and value > 0 else None


def _times(records):
    """Of the completed attempts only: a quick failure must not look like a quick answer."""
    values = [_seconds(record) for record in records if record["status"] == "completed"]
    known = [value for value in values if value is not None]
    return _spread(known, len(values) - len(known))


def _rates(records, name):
    values = [record["measure"]["tokens_per_second"][name] for record in records if record["status"] == "completed"]
    known = [value for value in values if finite_number(value)]
    if not known:
        return value_of(values[0]) if values else missing("no_answer")
    return _spread(known, len(values) - len(known))["median"]


def _statuses(records):
    return {status: sum(record["status"] == status for record in records)
            for status in llm_runs.COUNTS if status != "not_run"}


def remaining_counts(total, accounted):
    """Subtract known outcomes only when the progress gives a usable count for every outcome."""
    names = [name for name in llm_runs.COUNTS if name != "not_run"]
    if not isinstance(total, dict) or any(type(total.get(name)) is not int or total[name] < 0 for name in names):
        return None
    remaining = {name: total[name] - sum(row[name] for row in accounted) for name in names}
    return remaining if min(remaining.values()) >= 0 else None


def _lost_statuses(records, lost, ended):
    """How the attempts without an answer ended, or None. ``ended``: how all attempts of the model did, by the
    progress. It holds numbers only, so they count when they explain exactly the lost ones."""
    if not lost or ended is None:
        return None
    left = remaining_counts(ended, [_statuses(records)])
    return left if left and sum(left.values()) == len(lost) else None


def _counts(owed, records, lost, among=None):
    """``lost``: attempts that ended and left no answer to judge. ``among``: their number by status, which is then
    part of the counts. Without it there is no failure rate: one of the other attempts alone would mislead."""
    counts = {"planned": len(owed), "attempted": len(records) + len(lost), "lost": len(lost)}
    counts.update((status, count + (among[status] if among else 0)) for status, count in _statuses(records).items())
    counts["not_run"] = counts["planned"] - counts["attempted"]
    if lost and among is None or not counts["attempted"]:
        return dict(counts, failure_rate=missing("no_answer" if lost else "not_attempted"))
    return dict(counts, failure_rate=(counts["attempted"] - counts["completed"]) / counts["attempted"])


def _field_counts(case, attempt):
    """The existing bench's counts for one attempt of an older corpus. A failure misses everything expected."""
    known = extract_schema.SCHEMA["schema"]["properties"]
    labels = {section: {name: value for name, value in case.get(section, {}).items() if name in known}
              for section in ("expect", "forbid")}
    return extract_bench._score_case(
        {**case, **labels}, attempt["output"] if attempt["status"] == "completed" else None)


def _fields(scores):
    """Precision and recall per field. A field without a case has none, which is not 0."""
    return {name: {"tp": row["tp"], "fp": row["fp"], "fn": row["fn"],
                   "precision": ratio(row["tp"], row["tp"] + row["fp"]),
                   "recall": ratio(row["tp"], row["tp"] + row["fn"])}
            for name, row in sorted(extract_bench._aggregate(scores).items()) if token(name)}


def _task(report, name):
    """The scorer's verdict on one task. Anything but an explicit pass is no pass."""
    row, verdict = report["tasks"][name], report["tasks"][name]["verdict"]
    counts = {key: row[key] for key in ("planned", "valid", "passed", "failed", "review", "invalid")}
    if report["critical"] or verdict == "critical":
        reason = "critical_mistake"
    elif verdict in _VERDICTS:
        reason = _VERDICTS[verdict]
    elif verdict == "pass" and row["eligible_for_recommendation"] is True and not row["review"]:
        reason = None
    else:
        reason = "review_pending"
    return dict(counts, state="eligible" if reason is None else
                "review" if reason == "review_pending" else "ineligible",
                reasons=[reason] if reason else [], difference=None)


def _identified(position, listed, row):
    """What the model was at the time: enough to name it after its registration is gone."""
    public = row.get("candidate") if isinstance(row.get("candidate"), dict) else listed
    names = {name: sw.model_label(public[name]) if isinstance(public.get(name), str) else ""
             for name in ("name", "model", "quantization", "revision")}
    identity = row.get("identity") if re.fullmatch(r"[0-9a-f]{64}", str(row.get("identity"))) else ""
    return {"position": position, **{name: token(public.get(name)) for name in ("candidate", "key", "slot", "launch")},
            **names, "identity": identity, "short": identity[:12],
            **picked(row, "weights_identity", "engine_build", "config_sha256", "started_by_run"),
            "draft_file": picked(row.get("speculative"), "draft_file")["draft_file"],
            "context": picked(row.get("context"), "declared", "observed"),
            "structured_output": picked(row.get("structured_output"), "declared", "observed")}


def _observed(row):
    resources = row.get("resources") if isinstance(row.get("resources"), dict) else {}
    metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
    return {"seconds": picked(row.get("seconds"), "start_to_ready", "first_response", "stop_to_release"),
            "process": picked(resources.get("process"), "rss_peak_bytes"),
            "host": picked(resources.get("host"), "pressure_max", "swap_growth_bytes", "disk_free_min_bytes"),
            "metrics_missing": [name for name in metrics.get("missing", ()) if token(name)]}


def judge(suite, match, position, listed, row, parts, lost=(), ended=None):
    """One model's own part of the result, and what a comparison with another needs of each attempt.

    ``listed`` is its entry in the plan, ``row`` its ``candidate.json`` or None, ``parts`` its stored
    conditions, ``lost`` the attempts (corpus, case, repetition) whose answers were never stored and
    ``ended`` the number of its attempts by status, as the progress has it. The answers are not kept, so
    the caller can go through the models one at a time."""
    recorded, problems, records, rows, scores = row or {}, [], {}, [], {}
    owed = {(item["corpus"], item["case_id"], item["repetition"]): item for item in absolute.plan(suite)}
    calls = conforming = 0
    for part in filter(None, parts.values()):
        if part.get("suite") != suite.fingerprint or part.get("match") != match:
            problems.append("scoring_differs")
            continue
        try:
            for stored in part["attempts"]:
                attempt, measure = stored["attempt"], stored["measure"]
                key = attempt["corpus"], attempt["case_id"], attempt["repetition"]
                if key in records or key not in owed:
                    raise ValueError("attempt")
                judged = absolute.judge_attempt(suite, attempt)
                rows.append(judged)
                calls += len(judged["structure"])
                conforming += sum(not codes for codes in judged["structure"])
                record = {"status": attempt["status"], "tasks": judged["tasks"],
                          "input_sha256": attempt["input_sha256"], "measure": {
                              name: measure[name] for name in (*CONTROLS, "format", "cache", "truncated", "seconds",
                                                               "tokens_per_second")}}
                # Read once here: a record without one of these parts is damaged.
                _seconds(record), _controls(record), _rates([record], "prompt"), _rates([record], "generation")
                records[key] = record
                if key[0] != suite.new_corpus:
                    scores.setdefault(key[0], []).append(_field_counts(suite.cases[key[:2]], attempt))
        except _DAMAGED:
            problems.append("record_invalid")
    report = None if problems else absolute.summarize(suite, rows)
    status = token(recorded.get("status")) or "unrecorded"
    if status != "measured":
        problems.append("declaration_unmet" if status == "failed" else "not_measured")
    public = _identified(position, listed, recorded)
    if not public["identity"]:
        problems.append("identity_missing")
    found = list(records.values())

    def of(**wanted):
        return [record for record in found if all(record["measure"][name] == value for name, value in wanted.items())]
    among = _lost_statuses(found, lost, ended)

    def counted(corpus):
        """The progress does not tell the corpora apart: its numbers fit one only when that lost all of them."""
        own = [key for key in lost if key[0] == corpus]
        return _counts([key for key in owed if key[0] == corpus],
                       [record for key, record in records.items() if key[0] == corpus],
                       own, among if len(own) == len(lost) else None)
    formats = {token(record["measure"]["format"]) for record in found} - {None}
    public.update(
        status=status, status_reasons=[reason for reason in recorded.get("reasons", ()) if token(reason)],
        formats=sorted(formats), counts=_counts(owed, found, lost, among),
        corpora={corpus: dict(counted(corpus), fields=_fields(scores.get(corpus, [])))
                 for corpus in dict.fromkeys(key[0] for key in owed)},
        times={"all": _times(found),
               **{name: dict(_times(of(condition=name)), first=_times(of(condition=name, phase="first")),
                             repeat=_times(of(condition=name, phase="repeat"))) for name in llm_runs.CONDITIONS}},
        speed={name: _rates(found, name) for name in ("prompt", "generation")},
        json={"calls": calls, "conforming": conforming, "rate": ratio(conforming, calls)},
        critical=len(report["critical"]) if report else missing("not_judged"),
        # The scorer takes a lost attempt for one that was not run; ``counts`` tells them apart.
        codes={code: count for code, count in report["counts"]["codes"].items()
               if token(code) and code != "not_run"} if report else {},
        reasons=list(dict.fromkeys(problems)), controls=[],
        tasks={name: _task(report, name) if report else {"state": "ineligible", "reasons": [], "difference": None}
               for name in absolute.TASKS},
        **_observed(recorded))
    for task in public["tasks"].values():
        if problems:
            task.update(state="ineligible", reasons=[*public["reasons"], *task["reasons"]])
    return {"public": public, "records": records, "judged": report is not None}


def _same_count(value, expected):
    return type(value) is int and value == expected


def _matches_schedule(row, parts, schedule):
    """A capability failure may end the series early, but may not skip or reorder attempts."""
    order = 0
    for name, planned in schedule.items():
        part, summary = parts[name], row["conditions"][name]
        attempts = part["attempts"] if part is not None else []
        if (not _same_count(summary["planned"], len(planned)) or not _same_count(summary["attempted"], len(attempts))
                or len(attempts) > len(planned)):
            return False
        if part is not None and (part["condition"] != name or not _same_count(part["planned"], len(planned))):
            return False
        for item, stored in zip(planned, attempts, strict=False):
            attempt, measure = stored["attempt"], stored["measure"]
            if (any(attempt[key] != item[key] for key in ("corpus", "case_id", "repetition"))
                    or measure["condition"] != name or not _same_count(measure["order"], order)
                    or not _same_count(measure["repeat"], item["repetition"])
                    or measure["phase"] != ("first" if item["repetition"] == 1 else "repeat")):
                return False
            order += 1
        if len(attempts) < len(planned) and order != row["planned"] - row["counts"]["not_run"]:
            return False
    return True


def complete(listed, row, parts, model, schedule):
    """A finished run must account for every file the candidate recorded, including early capability failures."""
    public = model["public"]
    if (not row or not model["judged"] or not public["identity"] or public["status"] not in ("measured", "failed")
            or public["candidate"] != listed["candidate"] or public["key"] != listed["key"]
            or llm_candidates.candidate_id(public["key"], public["slot"], public["identity"]) != listed["candidate"]):
        return False
    counts = public["counts"]
    return (_same_count(row["planned"], counts["planned"])
            and (not counts["not_run"] or public["status"] == "failed") and not counts["lost"]
            and all(_same_count(row["counts"][key], counts[key]) for key in llm_runs.COUNTS)
            and _matches_schedule(row, parts, schedule))


# ---- models against the current one ----

def _controls(record):
    measure = record["measure"]
    return {"input_sha256": record["input_sha256"], "cache": measure["cache"].get("condition"),
            "input_cut": measure["truncated"].get("input"),
            "format": "known" if token(measure["format"]) else None,        # which one it is may differ
            **{name: measure[name] for name in CONTROLS}}


def _unmatched(base, other):
    """Why the two are not comparable, with the conditions concerned. Attempts that failed have no time to
    compare; the scorer has already counted them."""
    if base["records"].keys() != other["records"].keys():
        return ["attempts_unpaired"], []
    lacking, differing = set(), set()
    for key, left in base["records"].items():
        right = other["records"][key]
        if left["status"] != "completed" or right["status"] != "completed":
            continue
        left, right = _controls(left), _controls(right)
        for name in left:
            pair = left[name], right[name]
            if any(value is None or isinstance(value, dict) for value in pair):
                lacking.add(name)
            elif pair[0] != pair[1] or name == "input_cut" and pair[0]:
                differing.add(name)
    return ([reason for reason, names in (("condition_missing", lacking), ("condition_differs", differing)) if names],
            sorted(lacking | differing))


def _completed(model, task):
    return {key for key, record in model["records"].items() if task in record["tasks"] and record["status"] == "completed"}


def _total(model, keys):
    """The time for exactly these attempts, or None when one of them has none."""
    values = [_seconds(model["records"][key]) for key in sorted(keys)]
    return sum(values) if values and None not in values else None


def _difference(base, other, task):
    """The candidate minus the current model: below 0 is faster. Only where the current one meets the criteria."""
    keys = _completed(base, task) & _completed(other, task)
    before, after = _total(base, keys), _total(other, keys)
    known = before is not None and after is not None
    moved = [_WORST_FIRST.index(other["records"][key]["tasks"][task]) - _WORST_FIRST.index(record["tasks"][task])
             for key, record in base["records"].items() if task in record["tasks"]]
    return {"attempts": len(keys), "seconds": after - before if known else missing("time_missing"),
            "ratio": after / before - 1 if known else missing("time_missing"),
            "worse": sum(step < 0 for step in moved), "better": sum(step > 0 for step in moved)}


def _decided(reason, positions=(), **more):
    return {"decision": llm_runs.DECISION_FOR[reason], "reason": reason, "positions": list(positions),
            "attempts": 0, "ranking": [], **more}


def _decide(task, models):
    rows = [model["public"]["tasks"][task] for model in models]
    positions = {state: [index for index, row in enumerate(rows) if index and row["state"] == state]
                 for state in ("eligible", "review", "unranked")}
    waiting = {"pending": positions["review"]}
    if rows[0]["state"] != "eligible":
        if rows[0]["state"] in ("review", "unranked"):
            return _decided("baseline_review_pending" if rows[0]["state"] == "review" else
                            "baseline_time_missing", **waiting)
        if any(positions.values()):
            return _decided("baseline_not_eligible", **waiting)
        return _decided("no_eligible_model", **waiting)
    chosen = [0, *positions["eligible"]]
    if len(chosen) == 1:
        if positions["review"]:
            return _decided("candidate_review_pending", **waiting)
        if positions["unranked"]:
            return _decided("candidate_unranked", **waiting)
        return _decided("no_eligible_candidate", **waiting)
    common = set.intersection(*(_completed(models[index], task) for index in chosen))
    if not common:
        return _decided("candidate_unranked", **waiting)
    totals = {index: _total(models[index], common) for index in chosen}
    base, margin = totals[0], RULES["equal_margin"]
    others = [totals[index] for index in chosen[1:]]
    best = min(others)
    ranking = [{"position": index, "seconds": totals[index]} for index in sorted(chosen, key=lambda index: (totals[index], index))]
    more = dict(waiting, attempts=len(common), ranking=ranking)
    faster = [row["position"] for row in ranking if row["position"] and row["seconds"] < base * (1 - margin)
              and row["seconds"] <= best * (1 + margin)]
    if faster:
        return _decided("faster_with_quality", faster, **more)
    equal = [row["position"] for row in ranking if row["position"] and row["seconds"] <= base * (1 + margin)]
    if equal:
        return _decided("within_margin", equal, **more)
    return _decided("current_fastest", **more)


def _rank(models):
    """Settle what each model may be compared for, then the decision for every task."""
    base, seen = models[0], {models[0]["public"]["identity"]}
    for model in models[1:]:
        public = model["public"]
        # Damaged or differently scored records are refused already; their conditions would tell nothing more.
        reasons, public["controls"] = _unmatched(base, model) if base["judged"] and model["judged"] else ([], [])
        if public["identity"] and public["identity"] in seen:
            reasons.append("identity_duplicated")
        seen.add(public["identity"])
        public["reasons"] += reasons
        for name, task in public["tasks"].items():
            fit = base["public"]["tasks"][name]["state"] == "eligible"
            # Against a current model that fails, only the candidate's own quality can be told.
            if fit and not public["reasons"]:
                task["difference"] = _difference(base, model, name)
            if fit and reasons:
                task["reasons"] += reasons
                task["state"] = "unranked" if task["state"] == "eligible" else task["state"]
    for name in absolute.TASKS:
        for model in models:
            task = model["public"]["tasks"][name]
            if task["state"] == "eligible" and _total(model, _completed(model, name)) is None:
                task.update(state="unranked", reasons=[*task["reasons"], "time_missing"])
    return {name: _decide(name, models) for name in absolute.TASKS}


# ---- what is published ----

def report(kind, suite, match, plan, state, models, restored):
    """``result``: everything was measured and the original model is back. ``diagnosis``: a run that ended
    early, with the numbers there are and no comparison at all."""
    decisions = _rank(models) if kind == "result" else None
    prints = suite.fingerprint
    return {
        "kind": kind, "run": plan["run"], "plan_id": plan["plan_id"], "recorded": state["updated"],
        "outcome": state["outcome"], "code": token(state["code"]), "restored": state["restored"] is True,
        "machine": state.get("machine"),            # where it was measured, not where it is published
        "rules": RULES, "scoring": {
            "key": key_of(prints, match), "rules_version": prints["rules_version"],
            "scorer_version": prints["scorer_version"],
            "corpora": {name: value for name, value in prints["corpora"].items() if token(name) and token(value)}},
        "restore_seconds": picked(restored, "total", "start_to_ready"),
        "models": [model["public"] for model in models], "decisions": decisions}


def history(result):
    """The part of a result that the monitoring history keeps for longer than the result itself."""
    return {"version": llm_runs.VERSION, "run": result["run"], "recorded": result["recorded"],
            "scoring": result["scoring"]["key"][:12], "machine": result.get("machine"),
            "models": [{**{name: model[name] for name in ("position", "key", "name", "quantization", "short", "status", "critical")},
                        "failure_rate": model["counts"]["failure_rate"], "median": model["times"]["all"]["median"],
                        "p95": model["times"]["all"]["p95"],
                        "tasks": {name: task["state"] for name, task in model["tasks"].items()}}
                       for model in result["models"]],
            "decisions": {name: {key: row[key] for key in ("decision", "reason", "positions")}
                          for name, row in result["decisions"].items()}}
