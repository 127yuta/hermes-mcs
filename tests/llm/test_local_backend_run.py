"""Several models measured one after another, on a fake Mac with a virtual clock (#1327). Synthetic only."""
import contextvars
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

import extract_llm
import extract_quality
import llm_operation
import llm_runs
import llm_switch as sw
import llm_transition as moves
import local_run_testkit as kit
from fake_launchd import FakeMac
from local_run_testkit import Engine, planned, results, runner, small_suite

REPO = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("compare_series", REPO / "scripts/evaluation/compare_local_backends.py")
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)
CONTRACT = {"order", "repeat", "phase", "template_sha256", "max_tokens", "temperature", "seed", "cache", "truncated",
            "finish_reason", "prompt_tokens", "completion_tokens", "seconds"}


@pytest.fixture
def mac(tmp_path, monkeypatch):
    return FakeMac(tmp_path / "mac", monkeypatch)


@pytest.fixture
def engine(mac, monkeypatch):
    return Engine(mac, monkeypatch)


def at(engine, number, action):
    """Do something while the request with this number is being answered."""
    engine.before = lambda count: action() if count == number else None


def stopped(run, *cases):
    with pytest.raises(sw.Refused) as caught:
        runner.run(run, suite=small_suite(*cases))
    return caught.value.code


def needs_repair(answer):
    """The same answer with a quote that is not in the body, which the extraction asks to correct."""
    return json.dumps(dict(json.loads(answer), symptoms=[{
        "text": "合成", "negated": False, "status": "new", "subject": "patient", "severity": None,
        "evidence": "本文に無い合成の引用"}]), ensure_ascii=False)


def back(mac, run, original="Q"):
    """The original is loaded, ordinary requests pass again, and never were two models loaded."""
    assert mac.loaded == original and mac.record() is None
    model = {"Q": "Q", "a": "Model-A"}[original]
    with sw.wire(sw.ENDPOINT, {"model": model}) as body:
        assert body["model"] == model
    mac.assert_one_at_a_time()
    assert not llm_runs.alive(run) and not sw.evaluation_owner.get()
    return llm_runs.status(run)


# ---- a whole run ----

@pytest.mark.parametrize("original, targets", [("Q", ["a", "b"]), ("a", ["Q", "b", "c"]), ("a", ["a2", "c"])])
def test_every_model_finishes_all_its_cases_alone_and_in_order(mac, engine, original, targets):
    run = planned(mac, original, *targets)
    runner.run(run, suite=small_suite())
    order = [original, *targets]
    assert mac.starts() == [*targets, original] and engine.most == 1
    loaded = [request.loaded for request in engine.sent]
    assert loaded == sorted(loaded, key=order.index) and set(loaded) == set(order)
    state = back(mac, run, original)
    count = 6 * len(order)
    assert (state["phase"], state["outcome"], state["restored"], state["done"], state["planned"]) == \
        ("finished", "completed", True, count, count)
    assert state["counts"] == dict.fromkeys(llm_runs.COUNTS, 0) | {"completed": count}
    rows, attempts = results(run, len(order))
    assert [row["candidate"]["key"] for row in rows] == ["qwen" if key == "Q" else key for key in order]
    assert len({row["identity"] for row in rows}) == len(order)
    expected = [(case, repetition, order) for order, (case, repetition) in enumerate(
        [(case, repetition) for case in (kit.SHORT, kit.LONG) for repetition in (1, 2, 3)])]
    for rows in attempts:
        assert [(row["attempt"]["case_id"], row["attempt"]["repetition"], row["measure"]["order"])
                for row in rows] == expected


def test_results_can_be_judged_and_carry_every_item_of_the_contract(mac, engine):
    run = planned(mac, "Q", "a")
    suite = small_suite()
    runner.run(run, suite=suite)
    rows, attempts = results(run, 2)
    report = kit.absolute.summarize(suite, [kit.absolute.judge_attempt(suite, row["attempt"]) for row in attempts[1]])
    assert report["counts"]["attempts_given"] == report["counts"]["attempts_planned"] == 6
    assert not {"raw_missing", "input_truncated", "not_run"} & set(report["counts"]["codes"])
    for attempt in attempts[0] + attempts[1]:
        assert CONTRACT <= set(attempt["measure"]) and attempt["attempt"]["input_sha256"]
        for value in attempt["measure"].values():
            assert value is not None and value != {} and (not isinstance(value, dict) or None not in value.values())
    for row in rows:
        for name in ("identity", "quantization", "context", "speculative", "structured_output", "metrics", "resources"):
            assert row[name] not in (None, "", {})
    # The same input was sent to both, and nothing but what a model may see.
    left, right = [[row["measure"]["first_request_sha256"] for row in rows] for rows in attempts]
    assert left == right
    assert len({row["measure"]["template_sha256"] for rows in attempts for row in rows}) == 1


def test_a_model_that_was_running_has_no_start_and_no_first_response(mac, engine):
    at(engine, 6, lambda: setattr(engine, "seconds", 9))        # after Model-A's first request
    run = planned(mac, "Q", "a")
    runner.run(run, suite=small_suite(kit.SHORT))
    rows, attempts = results(run, 2)
    running = {"missing": "already_running"}
    assert rows[0]["seconds"]["start_to_ready"] == rows[0]["seconds"]["first_response"] == running
    assert rows[1]["seconds"]["start_to_ready"] == mac.start_delay
    assert rows[1]["seconds"]["first_response"] == 2 and attempts[1][0]["measure"]["seconds"]["total"] == 9
    assert rows[0]["seconds"]["stop_to_release"] >= mac.exit_delay
    assert [row["measure"]["phase"] for row in attempts[1]] == ["first", "repeat", "repeat"]


def test_measurements_are_not_held_back_and_other_requests_are(mac, engine):
    seen = []

    def other():
        def ask():
            with pytest.raises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, {"model": "Q"}):
                pytest.fail("an ordinary request must wait")
            seen.append(llm_operation.update_refusal())
        contextvars.Context().run(ask)              # another process has no evaluation owner
    at(engine, 7, other)
    run = planned(mac, "Q", "a")
    with llm_operation.operation(mac.root):
        runner.run(run, suite=small_suite(kit.SHORT))
    assert seen == ["llm_operation_busy"] and back(mac, run)["counts"]["completed"] == 6


def test_the_next_model_waits_for_a_slow_release(mac, engine):
    mac.exit_delay = 200
    run = planned(mac, "Q", "a", "b")
    runner.run(run, suite=small_suite(kit.SHORT))
    back(mac, run)
    assert all(row["seconds"]["stop_to_release"] >= 200 for row in results(run, 3)[0])


# ---- numbers ----

def test_counters_are_read_only_where_the_server_gives_them(mac, engine):
    engine.usage["Model-A"] = engine.timings["Model-A"] = lambda _count: None
    engine.timings["Imaginary-B"] = lambda _count: {"prompt_n": 30, "cache_n": 70, "prompt_ms": 0,
                                                    "predicted_n": 40, "predicted_ms": 0}
    engine.timings["Imaginary-C"] = lambda _count: {"prompt_n": 30, "cache_n": 70, "prompt_ms": 500,
                                                    "predicted_n": 39, "predicted_ms": 1000}
    run = planned(mac, "Q", "a", "b", "c")
    runner.run(run, suite=small_suite(kit.SHORT))
    known, absent, zero, other = [rows[0]["measure"] for rows in results(run, 4)[1]]
    assert known["tokens_per_second"] == {"prompt": 60, "generation": 40}
    assert known["cache"] == {"condition": "kept", "reused_tokens": 70, "evaluated_tokens": 30}
    assert (known["prompt_tokens"], known["completion_tokens"]) == (100, 40)
    assert absent["prompt_tokens"] == absent["completion_tokens"] == {"missing": "usage_absent"}
    assert absent["seconds"]["generation"] == absent["tokens_per_second"]["generation"] == {"missing": "not_reported"}
    assert zero["seconds"]["prompt"] == 0
    assert set(map(json.dumps, zero["tokens_per_second"].values())) == {'{"missing": "zero_interval"}'}
    assert other["tokens_per_second"]["generation"] == {"missing": "token_count_mismatch"}
    for measure in (known, absent, zero, other):    # the whole time is the main measure, for every tokenizer
        assert measure["seconds"]["total"] == 2
        assert measure["seconds"]["first_token"] == {"missing": "not_streamed"}


@pytest.mark.parametrize("usage, timings, prompt, generation", [
    ({}, {}, "usage_absent", "usage_absent"),
    ({"prompt_tokens": 100}, {}, 60, "usage_absent"),
    ({"completion_tokens": 40}, {}, "usage_absent", 40),
    ({"prompt_tokens": 100, "completion_tokens": 40}, {"cache_n": None}, "not_reported", 40),
    ({"prompt_tokens": 99, "completion_tokens": 40}, {}, "token_count_mismatch", 40),
])
def test_a_speed_needs_both_counts_of_its_own_tokens(mac, engine, usage, timings, prompt, generation):
    engine.usage["Model-A"] = lambda _count: usage
    engine.timings["Model-A"] = lambda _count: {
        "prompt_n": 30, "cache_n": 70, "prompt_ms": 500, "predicted_n": 40, "predicted_ms": 1000} | timings
    run = planned(mac, "Q", "a")
    runner.run(run, suite=small_suite(kit.SHORT))
    measure = results(run, 2)[1][1][0]["measure"]
    assert measure["tokens_per_second"] == {
        name: {"missing": value} if isinstance(value, str) else value
        for name, value in (("prompt", prompt), ("generation", generation))}
    assert measure["seconds"]["generation"] == 1    # the interval itself was reported


def test_a_speed_over_several_answers_needs_both_counts_in_each():
    answers = [{"usage": {"completion_tokens": 40}, "timings": {"predicted_n": 40}},
               {"usage": {}, "timings": {"predicted_n": 40}}]

    def read(call):
        return runner._confirmed(call, "predicted_n")
    assert runner.total(answers[:1], read) == 40
    assert runner.total(answers, read) == {"missing": "usage_absent"}


def test_a_sum_with_one_unknown_part_is_unknown():
    calls = [{"usage": {"prompt_tokens": 3}}, {"usage": {}}]

    def read(call):
        return runner._count(call, "usage", "prompt_tokens", "usage_absent")
    assert runner.total(calls[:1], read) == 3
    assert runner.total(calls, read) == {"missing": "usage_absent"}
    assert runner.total([], read) == {"missing": "no_answer"}


def test_a_cut_body_is_noticed():
    body = "".join(chr(0x3041 + index) for index in range(50))
    assert runner.covered(body, ["前置き" + body + "後置き"])
    assert runner.covered(body, ["前置き" + body[:20], body[20:]])
    for texts in ([body[:45]], [body[5:]], [body[:20], body[25:]], []):
        assert not runner.covered(body, texts)


def test_an_attempt_whose_body_was_cut_does_not_count_as_completed(mac, engine, monkeypatch):
    monkeypatch.setattr(runner, "covered", lambda _body, _texts: False)
    run = planned(mac, "Q", "a")
    runner.run(run, suite=small_suite(kit.SHORT))
    assert back(mac, run)["counts"]["truncated"] == 6
    assert results(run, 1)[1][0][0]["attempt"]["status"] == "truncated"


def test_a_peak_between_two_cases_is_kept_with_its_model(mac, engine):
    mac.rss = {"Q": 7000, "Model-A": 2000}

    def peak():
        mac.rss["Model-A"], mac.swap = 9000, 100 * 1024**2
        engine.monitor.sample()                     # what the monitoring thread does every few seconds
        mac.rss["Model-A"], mac.swap = 2000, 0
    at(engine, 7, peak)
    run = planned(mac, "Q", "a", "b")
    runner.run(run, suite=small_suite(kit.SHORT))
    found = [row["resources"] for row in results(run, 3)[0]]
    assert [row["process"]["rss_peak_bytes"] for row in found] == [7000 * 1024, 9000 * 1024, 1000 * 1024]
    assert [row["host"]["swap_growth_bytes"] for row in found] == [0, 100 * 1024**2, 0]
    assert all(len(line) == len(row["series_columns"]) for row in found for line in row["series"])


def test_swap_that_grows_while_a_model_loads_belongs_to_it(mac, engine):
    """It is flat again before the first reading of the model that caused it."""
    mac.on_sleep = lambda: setattr(mac, "swap", 2 * 1024**3) if mac.loaded == "a" else None
    run = planned(mac, "Q", "a", "b")
    runner.run(run, suite=small_suite(kit.SHORT))
    found = [row["resources"] for row in results(run, 3)[0]]
    assert {line[found[1]["series_columns"].index("swap_bytes")] for line in found[1]["series"]} == {2 * 1024**3}
    assert [row["host"]["swap_growth_bytes"] for row in found] == [0, 2 * 1024**3, 0]


@pytest.mark.parametrize("before, readings, growth", [
    ({1: 5}, [9], 4), ({1: 5}, [3, 4], 0), ({}, [5, 9], 4),
    ({}, [9], {"missing": "not_observed"}), ({1: 5}, [], {"missing": "not_observed"}),
    ({1: None}, [5, 9], {"missing": "unreadable"}), ({1: 5}, [None], {"missing": "unreadable"}),
    ({}, [], {"missing": "not_running"})])
def test_swap_growth_needs_a_reading_to_compare_with(mac, before, readings, growth):
    monitor = runner.Monitor(lambda: False, mac.now + 100)
    monitor.before = before
    monitor.series = [{"position": 1, "at": 0, "rss": None, "pressure": 1, "swap": swap, "disk": 1, "running": False}
                      for swap in readings]
    assert monitor.report(1)["host"]["swap_growth_bytes"] == growth


def test_unreadable_memory_is_missing_and_not_zero(mac, engine):
    run = planned(mac, "Q", "a")
    mac.unreadable.add("rss")
    runner.run(run, suite=small_suite(kit.SHORT))
    row = results(run, 2)[0][1]
    assert row["resources"]["process"]["rss_peak_bytes"] == {"missing": "unreadable"}
    assert row["resources"]["process"]["unread"] > 0 and "process_rss" not in row["metrics"]["observed"]


def test_the_monitoring_thread_reads_by_itself_and_ends(mac, engine, monkeypatch):
    monkeypatch.setattr(runner, "SAMPLE_S", 0.01)
    monitor = runner.Monitor(lambda: False, mac.now + 100)
    monitor.sample = lambda: monitor.series.append(1) or len(monitor.series) >= 3 and monitor.ended.set()
    monitor.start({})
    monitor.thread.join(10)
    assert not monitor.thread.is_alive() and len(monitor.series) >= 3
    monitor.stop()


# ---- what a registration declares ----

@pytest.mark.parametrize("declared, accepted, context, reasons, missing", [
    ({"structured_output": "native", "metrics": ["server_timings"]}, ("json_schema",), 16384, [], []),
    ({"structured_output": "native"}, ("json_object",), 16384, ["structured_output_below_declared"], []),
    ({"structured_output": "post_validated"}, ("json_object",), 16384, [], []),
    ({"structured_output": "post_validated"}, (), 16384, ["structured_output_below_declared"], []),
    ({"context": 32768}, ("json_schema",), 20000, ["context_below_declared"], []),
    ({"metrics": ["server_timings", "process_rss"]}, ("json_schema",), 16384, [], ["server_timings"]),
])
def test_a_required_ability_fails_the_model_and_an_optional_number_does_not(
        mac, engine, declared, accepted, context, reasons, missing):
    mac.rows[0].update(declared)
    mac.save()
    engine.formats["Imaginary-B"], engine.contexts["Imaginary-B"] = accepted, context
    if missing:
        engine.timings["Imaginary-B"] = lambda _count: None
    run = planned(mac, "Q", "b", "c")
    runner.run(run, suite=small_suite(kit.SHORT))
    rows, attempts = results(run, 3)
    assert rows[1]["reasons"] == reasons and rows[1]["status"] == ("failed" if reasons else "measured")
    assert rows[1]["metrics"]["missing"] == missing
    assert rows[1]["context"]["observed"] == context
    # It did answer when it refused every format.
    assert rows[1]["seconds"]["first_response"] == (2 if accepted else {"missing": "format_refused"})
    assert len(attempts[1]) == rows[1]["counts"]["completed"] == (0 if reasons else 3)
    assert rows[2]["status"] == "measured" and back(mac, run)["outcome"] == "completed"
    # Nothing was asked of a model before its turn.
    loaded = [request.loaded for request in engine.sent]
    assert loaded == sorted(loaded, key=["Q", "b", "c"].index)


@pytest.mark.parametrize("declared, reasons", [
    ("native", ["structured_output_below_declared"]), ("post_validated", []), (None, [])])
def test_a_model_that_refuses_only_the_real_schema_shows_what_it_really_accepts(mac, engine, declared, reasons):
    """The small schema of the first check passes. Only the cases show that the extraction schema does not."""
    respond = engine.respond

    def refuse(body):
        wanted = body.get("response_format") or {}
        if (engine.model == "Imaginary-B" and wanted.get("type") == "json_schema"
                and wanted["json_schema"]["name"] != "mcs_format_probe"):
            return 400, {}, b'{"error": {"message": "failed to parse grammar"}}'
        return respond(body)
    engine.respond = refuse
    if declared:
        mac.rows[0]["structured_output"] = declared
        mac.save()
    run = planned(mac, "Q", "b", "c")
    runner.run(run, suite=small_suite())
    rows, attempts = results(run, 3)
    assert rows[1]["reasons"] == reasons and rows[1]["status"] == ("failed" if reasons else "measured")
    assert rows[1]["structured_output"]["observed"] == "object"
    assert [row["measure"]["format"] for row in attempts[1]] == ["object"] * (1 if reasons else 6)
    assert rows[1]["counts"]["not_run"] == (5 if reasons else 0)
    assert rows[2]["status"] == "measured" and back(mac, run)["outcome"] == "completed"


@pytest.mark.parametrize("declared, text, finish, below", [
    ("native", "合成の文章だけの応答です", "stop", True),
    ("native", '```json\n{"summary": "合成"}\n```', "stop", True),
    ("native", '{"summary": "合成', "length", False),       # cut by the output limit
    ("native", "", "stop", False),
    ("native", '{"summary": "合成"}', "stop", False),       # JSON with fields missing is for the judge
    ("post_validated", "合成の文章だけの応答です", "stop", False),
    (None, "合成の文章だけの応答です", "stop", False),
])
def test_an_answer_that_is_no_json_disproves_only_an_enforced_format(mac, engine, declared, text, finish, below):
    """The small schema of the first check is followed, the extraction schema is accepted and ignored."""
    respond = engine.respond

    def ignore(body):
        wanted = body.get("response_format") or {}
        if engine.model == "Imaginary-B" and wanted["json_schema"]["name"] != "mcs_format_probe":
            return 200, {}, json.dumps({"choices": [{
                "message": {"content": text}, "finish_reason": finish}]}).encode()
        return respond(body)
    engine.respond = ignore
    if declared:
        mac.rows[0]["structured_output"] = declared
        mac.save()
    run = planned(mac, "Q", "b", "c")
    runner.run(run, suite=small_suite(kit.SHORT))
    rows, attempts = results(run, 3)
    assert rows[1]["reasons"] == (["structured_output_below_declared"] if below else [])
    assert rows[1]["structured_output"]["observed"] == ("plain" if below else "schema")
    assert rows[1]["counts"]["not_run"] == (2 if below else 0) and len(attempts[1]) == (1 if below else 3)
    first = attempts[1][0]
    assert first["attempt"]["calls"][0]["text"] == text and first["measure"]["format"] == "schema"
    assert rows[2]["status"] == "measured" and back(mac, run)["outcome"] == "completed"


def test_the_format_of_a_model_with_the_same_name_is_checked_again(mac, engine):
    run = planned(mac, "a", "a2")
    engine.before = lambda _count: engine.formats.update(
        {"Model-A": ("json_object",) if mac.loaded == "a2" else ("json_schema",)})
    runner.run(run, suite=small_suite(kit.SHORT))
    assert [row["structured_output"]["observed"] for row in results(run, 2)[0]] == ["schema", "object"]


def test_an_input_that_does_not_fit_is_a_failed_condition_and_not_cut(mac, engine):
    respond = engine.respond

    def short_context(body):
        if engine.model == "Model-A" and len(body["messages"][-1]["content"]) > 2500:
            return 400, {}, b'{"error": {"code": "context_length_exceeded", "message": "too long"}}'
        return respond(body)
    engine.respond = short_context
    run = planned(mac, "Q", "a", "b")
    runner.run(run, suite=small_suite())
    rows, attempts = results(run, 3)
    assert rows[1]["counts"] | {"completed": 3, "unsupported": 3} == rows[1]["counts"]
    long = [row["attempt"] for row in attempts[1] if row["attempt"]["case_id"] == kit.LONG]
    assert {(row["status"], row["status_reason"]) for row in long} == {("unsupported", "context_too_short")}
    assert rows[2]["counts"]["completed"] == 6


# ---- an early end ----

def cancel(run):
    return lambda: llm_runs.cancel(run)


def test_a_stop_during_a_case_lets_it_finish_and_starts_no_other(mac, engine):
    run = planned(mac, "Q", "a", "b")
    at(engine, 7, cancel(run))                      # Model-A's second case
    assert stopped(run, kit.SHORT) == "llm_run_cancelled"
    assert mac.starts() == ["a", "Q"] and len(engine.sent) == 7
    state = back(mac, run)
    assert (state["outcome"], state["counts"]["completed"], state["counts"]["not_run"]) == ("stopped", 5, 4)
    rows, attempts = results(run, 3)
    assert [row["status"] for row in rows] == ["measured", "stopped", "not_started"]
    assert [len(rows) for rows in attempts] == [3, 2, 0]


def test_a_stop_while_memory_is_released_loads_only_the_original(mac, engine):
    run = planned(mac, "Q", "a", "b")
    mac.on_sleep = lambda: llm_runs.cancel(run) if mac.job is None else None
    assert stopped(run, kit.SHORT) == "llm_run_cancelled"
    assert mac.starts() == ["Q"] and back(mac, run)["counts"]["not_run"] == 6
    assert results(run, 1)[0][0]["seconds"]["stop_to_release"] >= mac.exit_delay


def test_a_stop_after_the_last_case_still_counts(mac, engine):
    run = planned(mac, "Q", "a")
    at(engine, 8, cancel(run))
    assert stopped(run, kit.SHORT) == "llm_run_cancelled"
    state = back(mac, run)
    assert state["outcome"] == "stopped" and state["counts"]["not_run"] == 0


def test_a_stop_before_the_start_touches_nothing(mac, engine):
    run = planned(mac, "Q", "a")
    llm_runs.cancel(run)
    assert stopped(run) == "llm_run_cancelled"
    assert mac.events == [] and engine.sent == [] and back(mac, run)["outcome"] == "stopped"


@pytest.mark.parametrize("number", [5, 7])
def test_a_model_that_does_not_answer_ends_the_run(mac, engine, number):
    """Its first request, and one in the middle."""
    run = planned(mac, "Q", "a", "b")
    at(engine, number, lambda: engine.silent.add("Model-A"))
    assert stopped(run, kit.SHORT) == "llm_run_no_response"
    assert mac.starts() == ["a", "Q"] and len(engine.sent) == number
    counts = back(mac, run)["counts"]
    assert (counts["completed"], counts["failed"]) == ((3, 0) if number == 5 else (4, 1))
    assert results(run, 2)[0][1]["seconds"]["first_response"] == ({"missing": "no_answer"} if number == 5 else 2)


@pytest.mark.parametrize("case", [kit.SHORT, kit.LONG])
@pytest.mark.parametrize("dropped", [False, True])
def test_a_model_that_is_gone_at_a_repair_ends_the_run(mac, engine, case, dropped):
    """The extraction keeps the first answer. In the long case a later piece is answered again."""
    run, respond, good = planned(mac, "Q", "a"), engine.respond, engine.answer

    def gone(body):
        engine.answer = needs_repair(good) if len(engine.sent) == 2 else good
        if len(engine.sent) == 3:                   # after the check of the format and the first answer
            if dropped:
                raise ConnectionResetError
            return 503, {}, b'{"error": {"message": "Loading model"}}'
        return respond(body)
    engine.respond = gone
    assert stopped(run, case) == "llm_run_no_response"
    assert mac.starts() == []
    assert back(mac, run)["counts"] == dict.fromkeys(llm_runs.COUNTS, 0) | {"failed": 1, "not_run": 5}
    (row,) = results(run, 1)[1][0]
    assert (row["attempt"]["status"], row["attempt"]["status_reason"]) == ("failed", "repair_unanswered")
    assert row["attempt"]["output"] and row["attempt"]["calls"][0]["kind"] == "first"
    assert row["measure"]["repairs"] == 1


def test_a_model_that_never_gets_ready_keeps_its_own_record(mac, engine):
    """What is read while it is stopped again belongs to it, not to the model measured before."""
    mac.never_ready.add("Model-A")
    mac.rss = {"Q": 7000, "Model-A": 900}

    def wait():
        if mac.record() and mac.record()["phase"] == "restoring" and mac.loaded is None:
            mac.rss["Model-A"], mac.swap = 90000, 50 * 1024**2
            engine.monitor.sample()                 # what the monitoring thread does every few seconds
    mac.on_sleep = wait
    run = planned(mac, "Q", "a", "b")
    assert stopped(run, kit.SHORT) == "llm_start_failed"
    assert mac.starts() == ["a", "Q"] and back(mac, run)["counts"]["not_run"] == 6
    first, failed, waiting = results(run, 3)[0]
    assert first["status"] == "measured" and first["resources"]["process"]["rss_peak_bytes"] == 7000 * 1024
    assert first["resources"]["host"]["swap_growth_bytes"] == 0
    assert first["seconds"]["stop_to_release"] >= mac.exit_delay
    assert failed["status"] == "stopped" and failed["resources"]["process"]["rss_peak_bytes"] == 90000 * 1024
    assert failed["resources"]["host"]["swap_growth_bytes"] == 50 * 1024**2
    assert failed["seconds"]["start_to_ready"] == {"missing": "not_ready"}
    assert failed["seconds"]["first_response"] == {"missing": "not_sent"}
    assert failed["seconds"]["stop_to_release"] >= mac.exit_delay
    assert failed["context"]["observed"] == failed["structured_output"]["observed"] == {"missing": "not_observed"}
    assert waiting["status"] == "not_started" and waiting["resources"]["samples"] == 0
    assert waiting["seconds"] == {"start_to_ready": {"missing": "not_started"},
                                  "first_response": {"missing": "not_started"},
                                  "stop_to_release": {"missing": "not_stopped"}}


def test_a_model_that_changed_before_its_turn_was_not_started(mac, engine):
    """The refusal comes before the stop: the model measured until then is still the one that runs."""
    run = planned(mac, "Q", "b", "c")
    at(engine, 3, lambda: (mac.models / "b.strata").write_text("another synthetic model"))
    assert stopped(run, kit.SHORT) == "llm_entity_changed"
    assert mac.starts() == [] and back(mac, run)["counts"]["completed"] == 3
    first, *others = results(run, 3)[0]
    assert first["status"] == "measured" and first["seconds"]["stop_to_release"] == {"missing": "not_stopped"}
    for row in others:
        assert row["status"] == "not_started" and row["resources"]["samples"] == 0
        assert row["seconds"] == {"start_to_ready": {"missing": "not_started"},
                                  "first_response": {"missing": "not_started"},
                                  "stop_to_release": {"missing": "not_stopped"}}


@pytest.mark.parametrize("busy", ["Q", "Model-A"])
def test_a_model_that_is_busy_when_it_should_stop_was_not_stopped(mac, engine, monkeypatch, busy):
    """The last check before the stop refuses. Only the way back may stop it, and that is what counts then."""
    idle = sw.idle
    monkeypatch.setattr(sw, "idle", lambda model: idle(model) and not (
        model == busy and (mac.record() or {}).get("phase") == "stopping"))
    run = planned(mac, "Q", "a", "b")
    assert stopped(run, kit.SHORT) == "llm_requests_active"
    back(mac, run)
    first, second, last = results(run, 3)[0]
    if busy == "Q":
        assert mac.starts() == [] and first["seconds"]["stop_to_release"] == {"missing": "not_stopped"}
        assert second["status"] == "not_started" and second["resources"]["samples"] == 0
    else:
        assert mac.starts() == ["a", "Q"] and second["status"] == "measured"
        assert second["seconds"]["stop_to_release"] >= mac.exit_delay
    assert last["status"] == "not_started" and last["seconds"]["stop_to_release"] == {"missing": "not_stopped"}


def test_a_stop_while_a_model_starts_sends_it_nothing(mac, engine):
    run = planned(mac, "Q", "a", "b")
    mac.on_sleep = lambda: llm_runs.cancel(run) if mac.loaded == "a" else None
    assert stopped(run, kit.SHORT) == "llm_run_cancelled"
    assert mac.starts() == ["a", "Q"] and {request.model for request in engine.sent} == {"Q"}
    assert back(mac, run)["counts"]["not_run"] == 6
    row = results(run, 2)[0][1]
    assert row["status"] == "stopped" and row["seconds"]["start_to_ready"] == mac.start_delay
    assert row["seconds"]["first_response"] == {"missing": "not_sent"}


@pytest.mark.parametrize("spent", [6 * 3600, runner.LIMIT_S - runner.RESTORE_S - 60])
def test_the_time_limit_includes_the_way_back(mac, engine, spent):
    run = planned(mac, "Q", "a", "b")
    at(engine, 7, lambda: setattr(mac, "now", mac.now + spent))
    assert stopped(run, kit.SHORT) == "llm_run_deadline"
    assert mac.starts() == ["a", "Q"]
    counts = back(mac, run)["counts"]
    assert sum(counts.values()) == 9 and counts["not_run"] >= 4 and counts["completed"] >= 4
    assert counts["failed"] == 0


@pytest.mark.parametrize("held, case, unsupported", [
    ("the next piece", kit.LONG, 0), ("a repair", kit.SHORT, 0), ("smaller pieces", kit.LONG, 1)])
def test_a_case_cut_short_by_the_time_limit_is_no_failure_of_the_model(
        mac, engine, monkeypatch, held, case, unsupported):
    """Its first request is answered in time, and too little time is left for the next one."""
    run, respond = planned(mac, "Q", "a"), engine.respond

    def late(body):
        if len(engine.sent) == 2:
            mac.now = engine.monitor.deadline - 60
            if unsupported:                         # known by then, whatever the smaller pieces would bring
                return 400, {}, b'{"error": {"code": "context_length_exceeded", "message": "too long"}}'
        return respond(body)
    engine.respond = late
    if held == "a repair":
        monkeypatch.setattr(extract_quality, "is_thin", lambda *_args: True)
    assert stopped(run, case) == "llm_run_deadline"
    assert mac.starts() == [] and len(engine.sent) == 2
    assert back(mac, run)["counts"] == dict.fromkeys(llm_runs.COUNTS, 0) | {
        "unsupported": unsupported, "not_run": 6 - unsupported}


@pytest.mark.parametrize("cut, left, case, sent", [
    ("its answer", 0, kit.SHORT, 2), ("a repair", 75, kit.LONG, 4), (None, 140, kit.LONG, 3)])
def test_a_request_the_time_limit_cut_off_or_held_back_is_no_failure_of_the_model(
        mac, engine, cut, left, case, sent):
    """A long case needs a repair of its first piece, and its second piece is still answered in time."""
    run, respond, good = planned(mac, "Q", "a"), engine.respond, engine.answer

    def late(body):
        count = len(engine.sent)
        engine.answer = needs_repair(good) if case == kit.LONG and count == 2 else good
        if count == (3 if cut == "a repair" else 2):
            mac.now = engine.monitor.deadline - left
            if cut:
                raise TimeoutError
        return respond(body)
    engine.respond = late
    assert stopped(run, case) == "llm_run_deadline"
    assert mac.starts() == [] and len(engine.sent) == sent
    assert back(mac, run)["counts"] == dict.fromkeys(llm_runs.COUNTS, 0) | {"not_run": 6}


def test_no_model_is_started_that_could_not_be_changed_back_in_time(mac, engine):
    run = planned(mac, "Q", "a")
    at(engine, 2, lambda: setattr(mac, "now", mac.now + runner.LIMIT_S - runner.RESTORE_S - runner.CHANGE_S))
    assert stopped(run, kit.SHORT) == "llm_run_deadline"
    assert mac.starts() == [] and back(mac, run)["counts"]["completed"] == 3


def test_little_disk_space_ends_the_run(mac, engine, monkeypatch):
    run = planned(mac, "Q", "a", "b")
    at(engine, 7, lambda: monkeypatch.setattr(runner.shutil, "disk_usage", lambda _path: SimpleNamespace(free=1)))
    assert stopped(run, kit.SHORT) == "llm_run_disk_low"
    assert mac.starts() == ["a", "Q"] and back(mac, run)["counts"]["not_run"] == 4


def test_only_lasting_memory_pressure_ends_the_run(mac, engine):
    run = planned(mac, "Q", "a", "b")

    def press(count):
        mac.pressure = 4 if count == 2 or count >= 6 else 1
    engine.before = press
    mac.on_sleep = lambda: setattr(mac, "pressure", 1)
    engine.seconds = 6
    assert stopped(run, kit.SHORT) == "llm_run_memory_pressure"
    assert mac.starts() == ["a", "Q"] and back(mac, run)["counts"]["completed"] > 3


def test_results_that_cannot_be_written_do_not_delay_the_way_back(mac, engine):
    run = planned(mac, "Q", "a", "b")
    at(engine, 7, lambda: setattr(mac, "full", True))
    assert stopped(run, kit.SHORT) == "llm_run_write_failed"
    assert mac.starts() == ["a", "Q"]
    state = back(mac, run)
    assert state["outcome"] is None and state["interrupted"] and not state["recovery_required"]


def test_a_result_that_fails_after_the_way_back_is_no_success(mac, engine, monkeypatch):
    run = planned(mac, "Q", "a")
    write = llm_runs.write_result

    def fail(name, position, part, data):
        if part == "candidate":
            assert mac.loaded == "Q" and mac.record() is None
            raise OSError("synthetic")
        write(name, position, part, data)
    monkeypatch.setattr(llm_runs, "write_result", fail)
    assert stopped(run, kit.SHORT) == "llm_run_write_failed"
    assert back(mac, run)["outcome"] == "stopped"


def test_nothing_is_reported_as_complete_before_the_original_is_back(mac, engine):
    run = planned(mac, "Q", "a")
    at(engine, 8, lambda: mac.never_ready.add("Q"))
    with pytest.raises(moves.TransitionRefused):
        runner.run(run, suite=small_suite(kit.SHORT))
    state = llm_runs.status(run)
    assert (state["outcome"], state["code"], state["recovery_required"]) == ("unrestored", "llm_start_failed", True)
    assert state["counts"]["completed"] == 6 and results(run, 2)[0] == [None, None]
    with pytest.raises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, {"model": "Q"}):
        pytest.fail("ordinary requests stay on hold")
    mac.never_ready.clear()
    moves.recover()
    assert not back(mac, run)["recovery_required"]


@pytest.mark.parametrize("change", ["crash", "restart", "weights"])
def test_a_model_that_changed_under_the_measurement_ends_it(mac, engine, change):
    run = planned(mac, "Q", "b", "c")

    def happen():
        if change == "weights":
            (mac.models / "b.strata").write_text("another synthetic model")
        else:
            plist = mac.job[1]
            mac.crash()
            if change == "restart":
                mac._spawn(plist).ready = 0
                mac.events.pop()
    at(engine, 8, happen)                           # the last case of the condition
    assert stopped(run, kit.SHORT) in ("llm_service_unmanaged", "llm_entity_changed")
    assert mac.loaded == "Q" and mac.record() is None and "c" not in mac.starts()
    assert llm_runs.status(run)["outcome"] == "stopped"


def test_the_two_model_comparison_keeps_the_settings_it_started_with(mac, engine, monkeypatch, tmp_path):
    mac.run_original("a")
    fixed = sw.read_profile()
    record = moves.reserve("run-1", moves.registered("a"), [moves.registered("qwen")])
    mac.profile["profiles"]["a"]["model"] = "Renamed"
    mac.save()

    def cmd_run(args):
        Path(args.out).write_text(json.dumps({"actual_model": "Model-A", "n_cases": 1}))
        return 0
    monkeypatch.setattr(kit.extract_bench, "cmd_run", cmd_run)
    token = sw.evaluation_owner.set(moves.loaded(record))
    try:
        bench.measure(tmp_path / "out", "inkling", profile=fixed)
        with pytest.raises(ValueError):
            bench.measure(tmp_path / "other", "inkling")
    finally:
        sw.evaluation_owner.reset(token)
    report = json.loads((tmp_path / "out" / "inkling.json").read_text())
    assert {row["preset"] for row in report.values()} == {"a"} and set(report) == set(bench.CORPORA)


# ---- before the first stop, and the command ----

def test_a_changed_registration_is_not_measured(mac, engine):
    run = planned(mac, "Q", "a", "b")
    mac.rows[0]["quantization"] = "SQ-4"
    mac.save()
    assert stopped(run) == "plan_changed"
    assert mac.events == [] and engine.sent == []
    assert (llm_runs.status(run)["phase"], llm_runs.status(run)["code"]) == ("planned", "plan_changed")


@pytest.mark.parametrize("name", ["web_switch", "web_benchmark"])
def test_a_comparison_stays_off_unless_it_is_allowed(mac, engine, name):
    run = planned(mac, "Q", "a")
    mac.profile[name] = False
    mac.save()
    assert stopped(run) == "llm_run_disabled" and mac.events == []


def test_only_approved_synthetic_cases_are_sent(mac, engine):
    suite = small_suite(kit.SHORT)
    suite.cases[kit.CORPUS, kit.SHORT] = dict(suite.cases[kit.CORPUS, kit.SHORT], body="別の本文")
    with pytest.raises(ValueError, match="synthetic_corpus_required"):
        runner.run(planned(mac, "Q", "a"), suite=suite)
    assert engine.sent == [] and mac.events == []


def test_the_whole_suite_has_one_condition_per_attempt():
    suite = kit.absolute.load_suite()
    found = {case["judge"]["length"]: runner.condition_of(case) for (corpus, _), case in suite.cases.items()
             if corpus == suite.new_corpus}
    assert found == {"short": "short", "long": "long"}
    assert all(runner.condition_of(case) in llm_runs.CONDITIONS for case in suite.cases.values())
    assert extract_llm._CHUNK_SIZE < 4000


@pytest.fixture
def command(mac, engine, monkeypatch, capsys):
    suite = small_suite(kit.SHORT)
    monkeypatch.setattr(kit.absolute, "load_suite", lambda: suite)

    def call(*arguments):
        monkeypatch.setattr(sys, "argv", ["compare_local_backends.py", "series", *arguments])
        code = 0
        try:
            bench.main()
        except SystemExit as stop:
            code = stop.code
        return code, capsys.readouterr()
    return call


def test_the_command_runs_a_plan_once_and_prints_no_answer(mac, command):
    run = planned(mac, "Q", "a")
    code, shown = command(run)
    assert code == 0 and run in shown.out and "元のモデルに戻りました" in shown.out
    assert "symptoms" not in shown.out + shown.err and str(mac.home) not in shown.out + shown.err
    assert back(mac, run)["outcome"] == "completed"
    count = len(mac.events)
    code, shown = command(run)
    assert code == bench.REFUSED and "llm_run_finished" in shown.err and len(mac.events) == count


def test_the_command_plans_and_runs_in_one_go(mac, command):
    selection = llm_runs.read_plan(planned(mac, "Q", "a"))["selection"]
    code, shown = command("--select", *selection)
    assert code == 0 and mac.starts() == ["a", "Q"]


def test_the_command_does_not_leave_out_a_chosen_model_silently(mac, engine, command):
    """One that cannot be measured is refused before the first stop. The same contents twice are measured once."""
    mac.rows.append(dict(mac.rows[0], id="b2"))
    mac.save()
    whole = planned(mac, "Q", "b", "b2")
    code, shown = command(whole)
    same = llm_runs.read_plan(whole)["selection"][1]
    assert code == 0 and mac.starts() == ["b", "Q"] and f"{same} (same_entity)" in shown.err
    mac.job, mac.groups = None, {}
    (mac.models / "c.strata").unlink()
    run, sent = planned(mac, "Q", "a", "c"), len(engine.sent)
    selection = llm_runs.read_plan(run)["selection"]
    for arguments in ([run], ["--select", *selection]):
        code, shown = command(*arguments)
        assert code == bench.REFUSED and "llm_run_not_ready" in shown.err
        assert f"{selection[1]} (weights_missing)" in shown.err and str(mac.home) not in shown.out + shown.err
        assert mac.events == [] and len(engine.sent) == sent
    assert (llm_runs.status(run)["phase"], llm_runs.status(run)["code"]) == ("planned", "llm_run_not_ready")


def test_the_command_tells_a_refusal_from_a_broken_run(mac, engine, command):
    run = planned(mac, "Q", "a")
    with llm_operation.operation(mac.root):
        code, shown = command(run)
    assert code == bench.REFUSED and "llm_operation_busy" in shown.err and mac.events == []
    assert llm_runs.status(run)["phase"] == "planned"
    at(engine, 7, lambda: engine.silent.add("Model-A"))
    code, shown = command(run)
    assert code == str(llm_runs.RunRefused("llm_run_no_response"))
    mac.job, mac.groups = None, {}
    stopping = planned(mac, "Q", "a")
    llm_runs.cancel(stopping)
    assert command(stopping)[0] == 20
    assert command("missing")[0] == bench.REFUSED


def test_the_command_hides_the_text_of_an_unexpected_error(mac, command, monkeypatch):
    run = planned(mac, "Q", "a")

    def fail(*_args, **_values):
        raise ZeroDivisionError("合成の本文 /private/path")
    monkeypatch.setattr(runner, "measured", fail)
    code, shown = command(run)
    assert "ZeroDivisionError" in str(code) and "private" not in str(code) + shown.out + shown.err
    assert back(mac, run)["code"] == "llm_run_failed"
