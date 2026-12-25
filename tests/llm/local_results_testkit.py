"""Stored measurements of a comparison, made by hand for tests of what is concluded from them (#1328)."""
from dataclasses import replace
import copy
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/evaluation"))
import local_backend_results as results  # noqa: E402

absolute = results.absolute
MATCH = {"prompt_sha256": "p" * 64, "chunk_plan_version": 1}
_MED_KEYS = ("name", "dose", "route", "freq", "action", "status", "subject", "negated")


def small_suite():
    """The real rules with the 20 extraction and 5 summary cases: 75 attempts for each model."""
    suite = absolute.load_suite()
    rules = copy.deepcopy(suite.rules)
    rules["tasks"]["structured_output"]["min_cases"] = 25
    cases = {
        key: case for key, case in suite.cases.items()
        if key[0] == suite.new_corpus and not any(fact["kind"] == "request" for fact in case["judge"]["facts"])}
    # Ranking needs both lengths and all 75 attempts. Keep the ends and every event
    # in order, leaving the full-length input to the extraction benchmarks.
    for case in cases.values():
        if case["judge"]["length"] == "long":
            lines = case["body"].splitlines()
            events = case["judge"]["timeline"]
            case["body"] = "\n".join(
                line for i, line in enumerate(lines)
                if i in (0, len(lines) - 1) or any(event["quote"] in line for event in events))
    return replace(suite, rules=rules, cases=cases)


SUITE = small_suite()
ATTEMPTS = len(absolute.plan(SUITE))


def answer(case):
    """The correct answer, written from the facts of the case."""
    given = {"symptoms": []}
    for fact in case["judge"]["facts"]:
        if fact["kind"] == "summary":
            given["summary"] = fact["quote"]
            continue
        stated = {key: fact[key][0] if isinstance(fact[key], list) else fact[key]
                  for key in _MED_KEYS if fact.get(key) is not None}
        given.setdefault("meds", []).append({
            "status": "past" if stated.get("action") == "stop" else "current", "negated": False, **stated,
            "evidence": fact["quote"]})
    return given


def sha(letter):
    return letter * 64


class Model:
    """The files of one measured model. ``change(case_id, repetition, record)`` edits a stored attempt."""

    def __init__(self, letter, seconds=10.0, *, name=None, key=None, status="measured", change=None):
        self.listed = {"candidate": "c-" + letter * 20, "key": key or "m" + letter, "name": name or "架空 " + letter,
                       "model": "Imaginary", "quantization": "SQ-6", "revision": "", "slot": "inkling",
                       "launch": "strata-serve-v1"}
        self.row = {
            "candidate": self.listed, "identity": sha(letter), "weights_identity": sha(letter), "engine_build": "e1",
            "config_sha256": sha("0"), "speculative": {"draft_file": False}, "started_by_run": True, "status": status,
            "reasons": [], "context": {"declared": 16384, "observed": 16384},
            "structured_output": {"declared": "native", "observed": "schema"},
            "metrics": {"declared": ["server_timings"], "observed": [], "missing": ["server_timings"]},
            "seconds": {"start_to_ready": 5, "first_response": 2, "stop_to_release": {"missing": "not_observed"}},
            "resources": {"process": {"rss_peak_bytes": 1000}, "host": {
                "pressure_max": 1, "swap_growth_bytes": 0, "disk_free_min_bytes": 9}},
            "restore_seconds": {"total": 9, "start_to_ready": 5}}
        self.parts = {name: {"suite": SUITE.fingerprint, "match": MATCH, "attempts": []} for name in ("short", "long")}
        for order, item in enumerate(absolute.plan(SUITE)):
            case = SUITE.cases[item["corpus"], item["case_id"]]
            condition, output = case["judge"]["length"], answer(case)
            record = {"attempt": {
                "corpus": item["corpus"], "case_id": item["case_id"], "repetition": item["repetition"],
                "status": "completed", "status_reason": None, "input_sha256": item["input_sha256"],
                "calls": [{"kind": "first", "text": json.dumps(output, ensure_ascii=False), "finish_reason": "stop",
                           "transform": "none"}], "output": output},
                "measure": {
                    "condition": condition, "order": order, "repeat": item["repetition"],
                    "phase": "first" if item["repetition"] == 1 else "repeat", "template_sha256": sha("1"),
                    "first_request_sha256": item["input_sha256"], "format": "schema", "max_tokens": 4096,
                    "temperature": 0, "seed": "not_used", "cache": {"condition": "kept"},
                    "truncated": {"input": False, "output": False},
                    "seconds": {"total": seconds, "first_token": {"missing": "not_streamed"}},
                    "tokens_per_second": {"prompt": {"missing": "not_reported"}, "generation": 1000 / seconds}}}
            if change is not None:
                change(item["case_id"], item["repetition"], record)
            self.parts[condition]["attempts"].append(record)


def at(case_id, edit, repetition=1):
    """A change of one attempt only."""
    return lambda case, number, record: edit(record) if (case, number) == (case_id, repetition) else None


def answered(record, **changes):
    """Another first medicine in the answer, in the response as in the result."""
    output = copy.deepcopy(record["attempt"]["output"])
    output["meds"][0].update(changes)
    record["attempt"].update(output=output)
    record["attempt"]["calls"][0]["text"] = json.dumps(output, ensure_ascii=False)


def critical(record):
    answered(record, dose="99mg")


def undecided(record):
    answered(record, subject="unknown")


HERE = {"model": "Mac99,1", "chip": "Imaginary M9", "cores": 10, "memory_bytes": 16 * 1024 ** 3}
STATE = {"updated": 1_800_000_000, "outcome": "completed", "code": None, "restored": True, "machine": HERE}


def conclude(*models, kind="result", state=STATE, suite=SUITE, match=MATCH, run="run-1"):
    """The report on these models, the first of which is the current one."""
    judged = [results.judge(suite, match, position, model.listed, model.row, model.parts)
              for position, model in enumerate(models)]
    return results.report(kind, suite, match, {"run": run, "plan_id": "p-1"}, state, judged,
                          (models[0].row or {}).get("restore_seconds"))
