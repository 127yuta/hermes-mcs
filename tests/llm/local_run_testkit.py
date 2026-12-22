"""A comparison of several models on the fake Mac, with an engine that answers from memory (#1327)."""
import copy
from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import llm_candidates as lc
import llm_runs
import llm_switch as sw
import llm_transition as moves
import local_llm

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/evaluation"))
import extract_bench  # noqa: E402
import extract_bench_absolute as absolute  # noqa: E402
import extract_llm_engine  # noqa: E402
import extract_llm_provider  # noqa: E402
import extract_schema  # noqa: E402
import local_backend_run as runner  # noqa: E402

SHORT, LONG = "lm-dose", "lm-long-head"
CORPUS = absolute.CASES.name
_EMPTY = {"object": {}, "array": [], "string": "合成の記録です", "number": 0, "integer": 0, "boolean": False}


def _blank(schema):
    """The smallest answer that has every required field."""
    if None in schema.get("enum", ()):
        return None
    if schema.get("enum"):
        return schema["enum"][0]
    kinds = schema.get("type")
    kind = kinds if isinstance(kinds, str) else "null" if "null" in kinds else kinds[0]
    if kind == "object":
        return {name: _blank(schema["properties"][name]) for name in schema.get("required", ())}
    return _EMPTY.get(kind)


class Engine:
    """Answers the generation requests of whatever model the fake Mac has loaded."""

    def __init__(self, mac, patch):
        self.mac, self.sent, self.running, self.most = mac, [], 0, 0
        self.answer = json.dumps(_blank(extract_schema.SCHEMA["schema"]), ensure_ascii=False)
        self.formats, self.contexts, self.silent = {}, {}, set()     # by model name
        self.usage, self.timings = {}, {}                            # name -> function(prompt, cached) -> dict
        self.seconds, self.before = 2, lambda count: None
        self.monitor = None
        clock = sw.time
        for module in (local_llm, extract_llm_engine, extract_llm_provider, extract_bench, runner, llm_runs):
            patch.setattr(module, "time", clock)
        patch.setattr(local_llm.bounded_http, "bounded_http_request", self.request)
        probe = mac.probe

        def slots(path):
            data = probe(path)
            for slot in data if path == "/slots" else ():
                slot["n_ctx"] = self.contexts.get(self.model, 16384)
            return data
        patch.setattr(sw, "probe", slots)
        patch.setattr(extract_llm_provider, "_FMT_CACHE", {})
        for name, value in (("_FMT_MODE", None), ("_FMT_TS", 0.0), ("_FMT_TARGET", None)):
            patch.setattr(extract_llm_provider, name, value)
        patch.setenv("MCS_SYNTHETIC_EVALUATION", "1")
        start = runner.Monitor.start

        def started(monitor, record):
            self.monitor = monitor
            start(monitor, record)
        patch.setattr(runner.Monitor, "start", started)

    @property
    def model(self):
        process = self.mac.listener()
        return process and process.model

    def request(self, endpoint, method, body, timeout, api_key=None, deadline=None):
        assert endpoint.startswith("http://127.0.0.1:8080/") and api_key is None
        if method == "GET":
            return 200, {}, json.dumps([dict(slot, id=index) for index, slot in enumerate(sw.probe("/slots") * 3)]).encode()
        assert body["model"] == self.model, "a request for a model that is not loaded"
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            self.sent.append(SimpleNamespace(model=self.model, loaded=self.mac.loaded, body=body))
            self.before(len(self.sent))
            self.mac.now += self.seconds
            if self.model in self.silent:
                raise TimeoutError
            return self.respond(body)
        finally:
            self.running -= 1

    def respond(self, body):
        wanted = (body.get("response_format") or {}).get("type")
        accepted = self.formats.get(self.model, ("json_schema", "json_object"))
        if wanted and wanted not in accepted:
            return 400, {}, b'{"error": {"message": "response_format is not supported"}}'
        text = body["messages"][-1]["content"]
        if text == 'Reply with {"ok": true}':
            text = '{"probe": "schema"}' if wanted == "json_schema" else '{"ok": true}'
        else:
            text = self.answer
        count = len(self.sent)
        usage = self.usage.get(self.model, lambda _count: {"prompt_tokens": 100, "completion_tokens": 40})(count)
        timings = self.timings.get(self.model, lambda _count: {
            "prompt_n": 30, "cache_n": 70, "prompt_ms": 500, "predicted_n": 40, "predicted_ms": 1000})(count)
        return 200, {}, json.dumps({
            "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            **({"usage": usage} if usage else {}), **({"timings": timings} if timings else {})}).encode()


def small_suite(*names):
    """The real rules with a few of the real synthetic cases: three repetitions of each."""
    suite = absolute.load_suite()
    return replace(suite, cases={key: case for key, case in suite.cases.items() if key[1] in (names or (SHORT, LONG))})


def judgeable(suite):
    """A small suite whose few cases are enough for a verdict; every other rule stays the real one."""
    rules = copy.deepcopy(suite.rules)
    for gate in rules["tasks"].values():
        gate["min_cases"] = 1
    return replace(suite, rules=rules)


def planned(mac, original, *targets):
    """The original runs, and the screen has made a plan."""
    mac.run_original(original.lower())
    found = {item.key: item.opaque for item in lc.inventory(baseline=False).candidates}
    selection = [found["qwen" if key == "Q" else key] for key in targets]
    return llm_runs.create(lc.plan(selection, memory=moves.observe()), selection)


def results(run, count):
    """The stored results by position, and every attempt of each."""
    rows = [llm_runs.read_result(run, position, "candidate") for position in range(count)]
    attempts = [[row for name in llm_runs.CONDITIONS
                 for row in (llm_runs.read_result(run, position, name) or {"attempts": []})["attempts"]]
                for position in range(count)]
    return rows, attempts
