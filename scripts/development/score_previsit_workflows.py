"""#585 E2 の無記名観測票を作り、同条件で実施した3版の結果だけを比較する。"""
import argparse
from collections import Counter
from hashlib import sha256
from itertools import combinations
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = ("main", "pr", "candidate")
CONDITIONS = {"device": ("phone", "tablet", "desktop"), "network": ("normal", "slow", "partial", "offline"),
              "role": ("assigned", "cover"), "experience": ("new", "experienced"),
              "familiarity": ("first", "continuing"), "mode": ("human", "automated"), "order": ("AB", "BA")}
STATES = ("correct", "wrong", "missed", "timeout", "interrupted", "abandoned", "not_run", "unavailable")
REASONS = ("pending", "absent", "network", "permission", "interruption", "timeout", "withdrawn", "other")
COUNTS = ("round_trips", "taps", "scrolls", "misclicks", "hesitations", "source_actions", "return_failures",
          "reentries", "wrong_patient", "lost_edits", "omissions", "inference_calls", "external_sends")
MEASURES = ("elapsed_ms", "wait_ms", "reading_ms", *COUNTS)


def _check(valid):
    if not valid:
        raise ValueError("invalid observation")


def _unique(pairs):
    obj = dict(pairs)
    _check(len(obj) == len(pairs))
    return obj


def _plan(config):
    _check(isinstance(config, dict) and config.keys() == {*CONDITIONS, *VERSIONS, "versions", "participants", "guided"})
    _check(all(config[k] in options for k, options in CONDITIONS.items()) and type(config["guided"]) is bool)
    _check(type(config["participants"]) is int and config["participants"] > 0)
    _check(isinstance(config["versions"], str) and sorted(config["versions"].split(",")) == sorted(VERSIONS))
    refs = [config[k] for k in VERSIONS]
    _check(all(isinstance(ref, str) and re.fullmatch("[0-9a-f]{7,40}", ref) for ref in refs))
    _check(not any(a.startswith(b) or b.startswith(a) for a, b in combinations(refs, 2)))
    raw = (ROOT / "evaluation/previsit_workflows.json").read_bytes()
    spec = json.loads(raw, object_pairs_hook=_unique)
    _check(spec["synthetic"] is True and sha256((ROOT / "evaluation/previsit_handoff.json").read_bytes()).hexdigest()
           == spec["e1"]["sha256"])
    # Detect accidental changes to the selected versions or cohort while recording results.
    return spec, sha256(raw + json.dumps(config, sort_keys=True).encode()).hexdigest()


def _sessions(config, spec):
    for i in range(config["participants"]):
        versions = config["versions"].split(",")
        if i % 2:
            versions.reverse()
        for index, version in enumerate(versions):
            order = config["order"][::-1] if (i + index) % 2 else config["order"]
            for case in order:
                scenario = spec["cases"][case]
                yield {"person": str(i + 1), "version": version, "case": case, "order": order}, scenario


def _blanks(config, spec):
    for labels, scenario in _sessions(config, spec):
        rows = []
        for task in [*scenario["order"], "resume"]:
            faults = scenario["key"].get(task, {}).get("faults", ())
            rows.append(dict(task=task, status="not_run", reason="pending", evidence=None, critical=None,
                             faults=dict.fromkeys(faults, "not_run"), **dict.fromkeys(MEASURES)))
        yield dict(labels, rows=rows)


def template(config):
    spec, digest = _plan(config)
    return dict(config=config, plan_sha256=digest, sessions=list(_blanks(config, spec)))


def _validate(row, blank, codes):
    _check(isinstance(row, dict) and row.keys() == blank.keys() and row["task"] == blank["task"])
    status, reason, errors = row["status"], row["reason"], row["critical"]
    _check(status in STATES and (reason is None if status in ("correct", "wrong", "missed") else reason in REASONS))
    _check(reason != "pending" or status == "not_run")
    _check(row["evidence"] is None or type(row["evidence"]) is bool)
    _check(status != "correct" or row["evidence"] is True)
    _check(errors is None or isinstance(errors, list) and all(isinstance(c, str) and c in codes for c in errors)
           and len(set(errors)) == len(errors))
    _check(isinstance(row["faults"], dict) and row["faults"].keys() == blank["faults"].keys()
           and all(s in STATES for s in row["faults"].values()))
    _check(all(row[k] is None or type(row[k]) is int and row[k] >= 0 for k in MEASURES))
    if status in ("not_run", "unavailable"):
        _check(all(row[k] is None for k in MEASURES) and row["evidence"] is None and errors is None)


def _blocked(row):
    return bool(row["critical"] or row["wrong_patient"] or row["lost_edits"] or row["omissions"]
                or row["inference_calls"] or row["external_sends"])


def _time(row):
    if row["status"] == "correct" and row["critical"] == [] and not _blocked(row):
        return row["elapsed_ms"]


def _operations(rows, key):
    values = [row[key] for row in rows if row[key] is not None]
    return dict(total=sum(values) if values else None, missing=len(rows) - len(values))


def _timing(values):
    times = sorted(t for t in values if t is not None)
    return dict(n=len(times), excluded=len(values) - len(times), median=median(times) if times else None,
                range=[times[0], times[-1]] if times else None,
                p90=times[math.ceil(.9 * len(times)) - 1] if times else None)


def _assessment(rows):
    # Faults are independent reruns, not part of the normal trial's elapsed time.
    incomplete = stop = False
    for row in rows:
        states = (row["status"], *row["faults"].values())
        if row["critical"] is None or row["evidence"] is None or any(row[k] is None for k in MEASURES):
            incomplete = True
        if any(s in ("not_run", "unavailable") for s in states):
            incomplete = True
        if _blocked(row) or row["return_failures"] or any(s not in ("correct", "not_run", "unavailable") for s in states):
            stop = True
    return dict(incomplete=incomplete, stop_for_retest=stop, acceptance_blocked=incomplete or stop)


def _summary(rows):
    measured = {r["person"] for r in rows if r["status"] not in ("not_run", "unavailable")}
    return dict(attempts=len(rows), measured_participants=len(measured), correct=sum(r["status"] == "correct" for r in rows),
                states=Counter(r["status"] for r in rows), reasons=Counter(r["reason"] for r in rows if r["reason"]),
                critical=Counter(c for r in rows for c in r["critical"] or []),
                unchecked=sum(r["critical"] is None for r in rows), **_assessment(rows),
                faults={f: Counter(r["faults"][f] for r in rows) for f in rows[0]["faults"]},
                operations={k: _operations(rows, k) for k in COUNTS},
                wait_ms=_timing([row["wait_ms"] for row in rows]),
                reading_ms=_timing([row["reading_ms"] for row in rows]),
                success_ms=_timing([_time(row) for row in rows]))


def _compare(old, new):
    # Same participant and case, independently of presentation order. Never drop an unmatched failure.
    deltas = []
    for a, b in zip(old, new, strict=True):
        x, y = _time(a), _time(b)
        trips = None
        if x is not None and y is not None and a["round_trips"] is not None and b["round_trips"] is not None:
            trips = b["round_trips"] - a["round_trips"]
        deltas.append(dict(person=a["person"], case=a["case"], delta_ms=None if x is None or y is None else y - x,
                           delta_round_trips=trips))
    reduction = None
    if all(d["delta_ms"] is not None for d in deltas):
        base = median(map(_time, old))
        if base:
            reduction = (base - median(map(_time, new))) / base
    return dict(pairs=deltas, reduction_fraction=reduction)


def score(sheet):
    _check(isinstance(sheet, dict) and sheet.keys() == {"config", "plan_sha256", "sessions"})
    config, sessions = sheet["config"], sheet["sessions"]
    spec, digest = _plan(config)
    _check(sheet["plan_sha256"] == digest and isinstance(sessions, list)
           and len(sessions) == 6 * config["participants"])
    tasks = {task["id"]: task for task in spec["tasks"]}
    tasks["resume"] = {"critical": [], "retest": []}
    results = {k: {v: [] for v in VERSIONS} for k in tasks}
    common = spec["conditions"]
    for session, plan in zip(sessions, _blanks(config, spec), strict=True):
        _check(isinstance(session, dict) and session.keys() == plan.keys() and isinstance(session["rows"], list))
        labels = {k: session[k] for k in session if k != "rows"}
        _check(dict(labels, rows=plan["rows"]) == plan)
        for row, blank in zip(session["rows"], plan["rows"], strict=True):
            task = blank["task"]
            codes = {f"{group}_{n + 1}" for group, info in (("common", common), ("task", tasks[task]))
                     for n in range(len(info["critical"]))}
            _validate(row, blank, codes)
            results[task][labels["version"]].append(dict(row, person=labels["person"], case=labels["case"]))
    report = {}
    for task, versions in results.items():
        for rows in versions.values():
            rows.sort(key=lambda r: (r["person"], r["case"]))
        report[task] = dict(retest=tasks[task]["retest"] + common["retest"],
                            versions={v: _summary(rows) for v, rows in versions.items()},
                            comparisons={f"{a}_to_{b}": _compare(versions[a], versions[b])
                                         for a, b in combinations(VERSIONS, 2)})
    checks = {v: _assessment(row for group in results.values() for row in group[v]) for v in VERSIONS}
    return dict(config=config, plan_sha256=digest, versions=checks, tasks=report, trials=sessions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("template")
    for key in VERSIONS:
        create.add_argument("--" + key, required=True)
    for key, choices in CONDITIONS.items():
        create.add_argument("--" + key, choices=choices, required=True)
    create.add_argument("--participants", type=int, required=True)
    create.add_argument("--versions", required=True)
    create.add_argument("--guided", action="store_true")
    commands.add_parser("score")
    config = vars(parser.parse_args())
    command = config.pop("command")
    try:
        output = template(config) if command == "template" else score(json.load(sys.stdin, object_pairs_hook=_unique))
    except (ValueError, RecursionError):
        parser.error("観測票の形式、版、条件、課題順または記入値を確認してください。")
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
