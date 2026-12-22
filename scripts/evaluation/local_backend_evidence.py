"""Watch the changes of model during one comparison, and write what may leave this Mac as evidence.

``watch RUN`` runs in a second terminal beside ``compare_local_backends.py series``. It only reads: the
phase in the recovery record and the process list, once a second. The comparison itself trusts its own
checks, so this counts the loaded models independently. ``export RUN`` prints the published report of that
run and these times as JSON. Names a person chose, paths and answers are left out by naming what goes in.
"""
from __future__ import annotations

import argparse
from contextlib import suppress
import getpass
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
import _mcs_path  # noqa: E402,F401

import llm_runs  # noqa: E402
import llm_switch as sw  # noqa: E402
import safe_io  # noqa: E402

INTERVAL_S = 1
FILE = "transitions.json"
STEADY = ("reserved", "measuring", None)        # one confirmed model is loaded; None: the record is gone
LOADING = ("starting", "verifying")
SHOWN = ("position", "short", "engine_build", "draft_file", "started_by_run", "context", "structured_output",
         "status", "status_reasons", "reasons", "controls", "counts", "times", "speed", "seconds", "process",
         "host", "metrics_missing", "json", "critical", "tasks")


def missing(reason):
    return {"missing": reason}


# ---- watching ----

def _record(run):
    """The recovery record while it belongs to this run, or None."""
    try:
        record = json.loads((sw.ROOT / "restore.json").read_bytes())
    except FileNotFoundError:
        return None
    return record if record.get("run") == run else None


def servers(record):
    """How many process groups run one of this comparison's servers, or None when that cannot be read.

    An engine that a script starts shows another program name, so the arguments count as well. Any other server
    of the same program counts too, whatever it loaded: it is a second model in memory."""
    commands = [row["item"]["argv"] for row in (record["origin"]["entity"], *record["entities"])]
    try:
        result = sw.run("/usr/bin/env", "LC_ALL=en_US.UTF-8", "/bin/ps", "-axww", "-o", "pid=,pgid=,etime=,args=")
    except (OSError, subprocess.SubprocessError):
        return None
    rows = [row for row in (line.split(None, 3) for line in result.stdout.splitlines()) if len(row) == 4]
    if result.returncode or not rows:
        return None
    return len({group for _pid, group, _elapsed, args in rows for program, *rest in commands
                if f" {program} " in f" {args} " or rest and " ".join(rest) in args})


class Watch:
    """The readings of one run. Only changes are kept, and a second watch of the same run continues them."""

    def __init__(self, run):
        llm_runs.read_plan(run)
        self.run, self.path = run, llm_runs.folder(run) / FILE
        self.data = stored(run) or {"version": llm_runs.VERSION, "run": run, "interval": INTERVAL_S, "samples": 0,
                                    "unread": 0, "longest_gap": 0, "until": None, "started": None, "rows": []}

    def save(self):
        safe_io.atomic_write(str(self.path), lambda stream: json.dump(self.data, stream), 0o600, makedirs=False)

    def sample(self):
        """Take one reading. True once the run needs no more of them; a finished watch stays as it is."""
        data, record, now = self.data, _record(self.run), time.time()
        rows = data["rows"]
        if record is None and (not rows or rows[-1]["phase"] is None):
            return bool(rows) or llm_runs.read_state(self.run)["phase"] == "finished"
        count = None if record is None else servers(record)
        data["samples"] += 1
        data["unread"] += record is not None and count is None
        if data["until"] is not None:
            gap = now - data["until"]
            if gap < 0:
                data["clock_changed"] = True
            data["longest_gap"] = max(data["longest_gap"], gap)
        data["until"] = now
        data["started"] = record["started"] if record else data["started"]
        row = {"phase": record and record["phase"], "current": record and record["current"], "servers": count}
        if not rows or row != {name: rows[-1][name] for name in row}:
            rows.append(dict(row, at=now))
            self.save()
        return record is None

    def follow(self):
        try:
            while not self.sample():
                time.sleep(INTERVAL_S)
        except BaseException:                   # stopped by hand: the end of a run saves itself
            if self.data["rows"]:
                self.save()
            raise


def stored(run):
    try:
        data = json.loads((llm_runs.folder(run) / FILE).read_bytes())
    except FileNotFoundError:
        return None
    if data["version"] != llm_runs.VERSION or data["run"] != run:
        raise ValueError(FILE)
    return data


# ---- evidence ----

def transitions(rows, restored, *, clock_changed=False):
    """Each change of model between two steady phases, in seconds from the moment its stop was seen."""
    found, before, during = [], None, []
    for row in rows:
        if row["phase"] not in STEADY:
            during.append(row)
            continue
        if during and before:
            began = during[0]["at"]

            def seconds(step, began=began):
                return missing("clock_changed") if clock_changed else round(step["at"] - began, 1)

            def first(wanted, steps=(*during, row)):
                return next((seconds(step) for step in steps if wanted(step)), missing("not_observed"))
            back = row["phase"] is None
            counts = [step["servers"] for step in (before, *during, row) if step["servers"] is not None]
            found.append({
                "from": before["current"] + 1,
                "to": row["current"] + 1 if not back else 0 if restored else missing("not_confirmed"),
                "phases": list(dict.fromkeys(step["phase"] for step in during)),
                "seconds": {"processes_gone": first(lambda step: step["servers"] == 0),
                            "released": first(lambda step: step["phase"] in LOADING),
                            "ready": seconds(row)},
                "most_servers": max(counts, default=missing("unreadable"))})
        before, during = row, []
    return found


def watched(data, models=()):
    """How complete the watch was, and whether it proves that one model at most was loaded: True, False or None.

    A gap longer than a release would need, a failed reading or a model that was not seen while it answered
    leaves that open."""
    rows = data["rows"]
    counts = [row["servers"] for row in rows if row["servers"] is not None]
    whole = rows[0]["phase"] in ("reserved", "measuring") and rows[0]["current"] == -1 and rows[-1]["phase"] is None
    steady = [row for row in rows if row["phase"] in ("reserved", "measuring")]
    observed = {row["current"] + 1 for row in steady if row["servers"]}
    needed = {model["position"] for model in models if model["status"] in ("measured", "failed")}
    seen = needed <= observed and all(row["servers"] for row in steady)
    most = max(counts, default=0)
    changed = data.get("clock_changed", False)
    return {**{name: data[name] for name in ("interval", "samples", "unread", "longest_gap")},
            "whole_run": whole, "most_servers": most,
            "held_seconds": missing("clock_changed") if changed else
            missing("not_finished") if rows[-1]["phase"] else round(rows[-1]["at"] - data["started"], 1),
            "one_at_a_time": False if most > 1 else
            True if whole and seen and not changed and not data["unread"] and data["longest_gap"] <= 5 * INTERVAL_S else None}


def _named(text):
    """A model name or quantization, unless it names this Mac or its user."""
    private = {getpass.getuser(), Path.home().name, socket.gethostname(), socket.gethostname().split(".")[0], "@", "/", "\\"}
    return missing("withheld") if any(word and word.lower() in text.lower() for word in private) else text


def evidence(run):
    """The published report and the times of the changes, without anything that names a person, a Mac or a file."""
    report = llm_runs.read_report(run)
    if report is None:
        raise sw.Refused("この比較の結果はまだ保存されていません")
    data = stored(run)
    return {
        "version": llm_runs.VERSION,
        **{name: report[name] for name in ("kind", "outcome", "code", "restored", "machine", "restore_seconds", "rules")},
        "scoring": {name: report["scoring"][name] for name in ("key", "rules_version", "scorer_version")},
        "models": [{**{name: model[name] for name in SHOWN},
                    **{name: _named(model[name]) for name in ("model", "quantization")}} for model in report["models"]],
        "decisions": report["decisions"],
        "watch": watched(data, report["models"]) if data else missing("not_watched"),
        "transitions": transitions(data["rows"], report["restored"], clock_changed=data.get("clock_changed", False))
        if data else missing("not_watched")}


def main():
    parser = argparse.ArgumentParser(description="モデルの比較の切替を見張り、匿名の証跡を書き出す")
    parser.add_argument("action", choices=("watch", "export"))
    parser.add_argument("run", help="series が最初に表示した実行名")
    args = parser.parse_args()
    try:
        if args.action == "watch":
            with suppress(KeyboardInterrupt):
                Watch(args.run).follow()
            return
        print(json.dumps(evidence(args.run), ensure_ascii=False, indent=2, allow_nan=False))
    except sw.Refused as refusal:
        sys.exit(str(refusal))
    except Exception as error:                  # its text could quote a path
        sys.exit(type(error).__name__)


if __name__ == "__main__":
    main()
