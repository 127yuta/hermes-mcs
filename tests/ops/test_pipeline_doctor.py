"""mcs doctor pipelines judges each pipeline by what certainly happened in the window, read-only and bounded."""
import json
import sqlite3
from contextlib import closing

import pytest

import cloud_policy
import pipeline_doctor
from ledger import Ledger

NOW = 2_000_000.0
MIN = 60.0
CLOUD_ON = {"mode": "on", "project_ids": [1]}
JEV_ON = {"mode": "shadow", "project_ids": None}
# The production shape until the cloud is resumed: the cloud off on purpose, the local lanes and Jev on.
CFG = {"cloud_llm": {"mode": "off"}, "semantic": JEV_ON}


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    keys = {"anthropic": "synthetic-key"}
    monkeypatch.setattr(cloud_policy, "provider_key", lambda name, root=None, route=None: keys.get(name))
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda now=None, **kw: True)
    return keys


@pytest.fixture
def home(tmp_path):
    (tmp_path / "data").mkdir()
    Ledger(str(tmp_path / "data" / "ledger.db")).close()
    # a line older than the window and than SILENT_S: the log covers both
    (tmp_path / "data" / "mcs.log").write_text(json.dumps({"event": "synthetic", "ts": NOW - 90 * MIN}) + "\n")
    return tmp_path


def add(home, kind, *, ago, content=None, meta=None, model=None, project_id=None):
    with closing(sqlite3.connect(home / "data" / "ledger.db")) as db, db:
        db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                   "VALUES(?,?,NULL,?,?,?,?)",
                   (kind, project_id, content if content is None or isinstance(content, str) else json.dumps(content),
                    model,
                    json.dumps(meta) if meta is not None else None, NOW - ago * MIN))


def job(home, kind="semantic", *, due=True, state="pending", project_id=1):
    with closing(sqlite3.connect(home / "data" / "ledger.db")) as db, db:
        db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,state,next_try,created_at) "
                   "VALUES(?,?,(SELECT COALESCE(MAX(message_id),0)+1 FROM fetch_jobs),?,?,?)",
                   (kind, project_id, state, NOW - 60 if due else NOW + 3600, NOW - 3600))


def log(home, *records):
    with open(home / "data" / "mcs.log", "a") as handle:
        for ago, record in records:
            handle.write(json.dumps({**record, "ts": NOW - ago * MIN}) + "\n")


def report(home, cfg=CFG, **kwargs):
    return pipeline_doctor.diagnose(home, 60, cfg, now=NOW, **kwargs)


def run(home, cfg=CFG, **kwargs):
    return report(home, cfg, **kwargs)["pipelines"]


def verdict(row):
    return row["verdict"], row["reason"]


def lane(left=None, *, estimate=None, age=None):
    return {"lane": 0, "turn": "extract", "left": left, "left_estimate": estimate, "left_estimate_age_s": age}


NOTHING_DUE = "patient_context_nothing_due"
SCAN = "patient_context_scan_v1"
OVERVIEW = "patient_context_v1"
CHUNK = "patient_context_scan_chunk_v1"


def context_pass(worker, status, reason=None, unit=None, **fields):
    """One pass record as a cloud child (``event``) or a local lane (``patient_context``) logs it."""
    record = {"status": status, **({"reason": reason} if reason else {}), **({"lane": unit} if unit else {}),
              **fields}
    return {"event": "patient_context_pass", **record} if worker == "cloud" else {"patient_context": record}


def output(home, kind=SCAN, *, ago, meta=None, unit="u1", **content):
    """A stored context row (a scan row is an audited checkpoint unless told otherwise); a failure is
    saved with when it happened (patient_context_refresh_save)."""
    stamp = {"failure_at": NOW - ago * MIN} if content.get("failure") else {}
    add(home, kind, ago=ago, project_id=1,
        content={"failure": None, "held": False, "audited": True, **stamp, **content},
        meta={"unit_key": unit, "model": "local-synthetic", **(meta or {})})


def codes(row):
    return [tuple(pair) for pair in row["codes"]]


def test_local_llm_passes_only_when_the_real_pending_count_falls(home):
    log(home, (50, lane(120)), (30, lane(estimate=110, age=0)), (10, lane(90)))
    add(home, "extract_llm", ago=20, model="local-synthetic")
    row = run(home)["local_llm"]
    assert (row["verdict"], row["reason"], row["remaining_first"], row["remaining_last"]) == \
        ("progressing", "remaining_decreased", 120, 90)
    assert (row["observations"], row["completions"]) == (3, 1)


def test_local_llm_with_a_growing_backlog_and_no_local_completion_is_stalled(home):
    log(home, (50, lane(120)), (10, lane(125)))
    add(home, "extract_llm", ago=20, model="claude-synthetic")  # a cloud extraction is not a local one
    row = run(home)["local_llm"]
    assert (row["verdict"], row["reason"], row["completions"]) == ("stalled", "no_completions", 0)


def test_a_local_backlog_that_falls_with_no_completion_was_deferred_not_worked(home):
    log(home, (50, lane(120)), (10, lane(90)))
    assert verdict(run(home)["local_llm"]) == ("stalled", "no_completions")


def test_a_failed_local_extraction_is_not_a_completion(home):
    # a failure is stored as kind=extract_llm with the local model too (extract_llm_errors._fail_tx)
    log(home, (50, lane(120)), (10, lane(90)))
    add(home, "extract_llm", ago=20, model="local-synthetic", content={"_model": "local-synthetic", "_error": True},
        meta={"error": True, "attempts": 1})
    row = run(home)["local_llm"]
    assert (*verdict(row), row["completions"], row["failures"]) == ("stalled", "no_completions", 0, 1)
    add(home, "extract_llm", ago=15, model="local-synthetic", meta={"hash": "synthetic"})
    row = run(home)["local_llm"]
    assert (*verdict(row), row["completions"], row["failures"]) == ("progressing", "remaining_decreased", 1, 1)


def test_an_aged_estimate_that_only_subtracts_own_completions_is_not_evidence(home):
    log(home, (50, lane(estimate=120, age=0)), (10, lane(estimate=100, age=2400)))
    assert run(home)["local_llm"]["verdict"] == "unknown"
    assert run(home)["local_llm"]["reason"] == "too_few_observations"


def test_jev_completions_without_a_falling_backlog_are_not_a_pass(home):
    add(home, "semantic_drain_run", ago=50, content={"left": 40, "done": 2})
    add(home, "semantic_drain_run", ago=40, content={"left": None, "done": 1})  # scoped drain: no count
    add(home, "semantic_drain_run", ago=10, content={"left": 44, "done": 3})
    for _ in range(44):
        job(home)
    row = run(home)["jev"]
    # the queue read now is the last observation
    assert (row["verdict"], row["reason"], row["observations"], row["completions"]) == \
        ("stalled", "not_decreasing", 3, 6)


def test_jev_progresses_when_its_due_queue_falls_with_completions(home):
    add(home, "semantic_drain_run", ago=50, content={"left": 40, "done": 2})
    for _ in range(30):
        job(home)
    job(home, "semantic", state="done")
    row = run(home)["jev"]
    assert (*verdict(row), row["remaining_first"], row["remaining_last"]) == \
        ("progressing", "remaining_decreased", 40, 30)


def test_jev_with_an_empty_queue_is_drained_even_in_an_idle_window(home):
    # the drain records a pass only when it selected due work, so an idle window has no rows
    assert verdict(run(home)["jev"]) == ("drained", "nothing_left")
    add(home, "semantic_circuit", ago=1,
        content={"consecutive_failures": 3, "open_until": NOW + 600, "failure_class": "timeout"})
    assert verdict(run(home)["jev"]) == ("stalled", "circuit_open")


def test_jev_payment_reason_is_specific_and_limited_to_the_open_wait(home):
    job(home)
    add(home, "semantic_circuit", ago=2,
        content={"consecutive_failures": 6, "open_until": NOW + 1, "failure_class": "http_402"})
    assert verdict(run(home)["jev"]) == ("stalled", "payment_required")
    add(home, "semantic_circuit", ago=1,
        content={"consecutive_failures": 6, "open_until": NOW, "failure_class": "http_402"})
    assert verdict(run(home)["jev"]) == ("stalled", "no_completions")


def test_jev_stop_is_separate_from_observed_local_completions(home):
    add(home, "semantic_circuit", ago=30,
        content={"consecutive_failures": 6, "open_until": NOW + 30, "failure_class": "http_402"})
    add(home, "semantic_drain_run", ago=10, content={"left": 3, "done": 2, "local_judge_done": 2})
    job(home)
    result = report(home)
    row = result["pipelines"]["jev"]
    assert verdict(row) == ("progressing", "remaining_decreased")
    assert row["local_judge_done"] == row["completions"] == 2
    assert row["jev_stop"] == "payment_required"
    lines = "\n".join(pipeline_doctor._lines(result))
    assert "ローカル判定で完了2件" in lines and "payment_required" in lines
    # A local completion does not prove that the queue is shrinking.
    job(home)
    job(home)
    assert verdict(run(home)["jev"]) == ("stalled", "not_decreasing")
    fixed = {**CFG, "semantic": {**JEV_ON, "judge": "jev"}}
    assert verdict(run(home, cfg=fixed)["jev"]) == ("stalled", "payment_required")


@pytest.mark.parametrize("local", [None, True, -1, 2, "1"])
def test_jev_unconfirmed_local_count_cannot_override_the_stop(home, local):
    add(home, "semantic_circuit", ago=30,
        content={"consecutive_failures": 6, "open_until": NOW + 30, "failure_class": "http_402"})
    add(home, "semantic_drain_run", ago=10, content={"left": 3, "done": 1, "local_judge_done": local})
    job(home)
    assert verdict(run(home)["jev"]) == ("stalled", "payment_required")


def test_a_jev_pass_that_only_defers_is_neither_drained_nor_progressing(home):
    # left counts only jobs due at the pass's end: deferring every job records 0
    add(home, "semantic_drain_run", ago=30, content={"left": 5, "done": 0, "deferred": 0})
    add(home, "semantic_drain_run", ago=10, content={"left": 0, "done": 0, "deferred": 5})
    for _ in range(5):
        job(home, due=False)
    assert verdict(run(home)["jev"]) == ("stalled", "no_completions")
    add(home, "semantic_drain_run", ago=5, content={"left": 0, "done": 2})
    assert verdict(run(home)["jev"]) == ("progressing", "retry_waiting_only")


def test_jev_counts_only_the_job_kinds_its_drain_runs(home):
    for _ in range(3):
        job(home, "extract_qc")  # QC jobs wait unrun while extraction QC is off
    assert verdict(run(home)["jev"]) == ("drained", "nothing_left")
    assert verdict(run(home, {"semantic": {**JEV_ON, "extract_qc": "annotate"}})["jev"]) == \
        ("stalled", "no_completions")


def test_jev_leaves_out_jobs_its_drain_only_defers_for_a_reason(home):
    # the drain defers out-of-scope and paused patients' jobs by 300 s with no attempt limit
    scoped = {**CFG, "semantic": {**JEV_ON, "project_ids": [1, 3]}}
    for _ in range(3):
        job(home, project_id=2, due=False)  # outside the rollout scope
        job(home, project_id=3, due=False)  # a patient whose semantic work a human paused
    add(home, "semantic_control", ago=30, content="paused", project_id=3)
    assert verdict(run(home, scoped)["jev"]) == ("drained", "nothing_left")
    job(home, project_id=1)
    assert verdict(run(home, scoped)["jev"]) == ("stalled", "no_completions")
    add(home, "semantic_control", ago=5, content="running", project_id=3)  # resumed: its jobs count again
    row = run(home, scoped)["jev"]
    assert (*verdict(row), row["remaining_last"]) == ("stalled", "no_completions", 1)


@pytest.mark.parametrize("done, expected", [
    ((5, 10), ("progressing", "completions_only")), ((0, 0), ("stalled", "no_completions"))])
def test_jev_with_excluded_jobs_below_the_record_is_judged_by_its_completions(home, done, expected):
    # a recorded left still holds the out-of-scope jobs that were due then; the queue now leaves them out,
    # so a scoped queue below the record is not a measured fall: the window's completions decide
    scoped = {**CFG, "semantic": {**JEV_ON, "project_ids": [1]}}
    add(home, "semantic_drain_run", ago=50, content={"left": 40, "done": done[0]})
    add(home, "semantic_drain_run", ago=10, content={"left": 25, "done": done[1]})
    for _ in range(20):
        job(home, project_id=1)
    for _ in range(15):
        job(home, project_id=2)
    row = run(home, scoped)["jev"]
    assert (*verdict(row), row["completions"]) == (*expected, sum(done))


def test_jev_with_excluded_jobs_is_stalled_when_its_scoped_queue_alone_is_not_below_the_record(home):
    # a recorded left holds the scoped jobs due then plus perhaps some excluded ones, so it bounds the
    # scoped count from above: a scoped queue now at or past it did not fall
    scoped = {**CFG, "semantic": {**JEV_ON, "project_ids": [1]}}
    add(home, "semantic_drain_run", ago=50, content={"left": 40, "done": 1})
    for _ in range(40):
        job(home, project_id=1)
    job(home, project_id=2)
    row = run(home, scoped)["jev"]
    assert (*verdict(row), row["remaining_first"], row["remaining_last"]) == ("stalled", "not_decreasing", 40, 40)


def test_jev_switched_off_is_disabled(home):
    result = report(home, {"semantic": {"mode": "off"}})
    assert verdict(result["pipelines"]["jev"]) == ("disabled", "semantic_off")


@pytest.mark.parametrize("classes, expected", [
    ([], ("unknown", "no_sends")),
    (["not_sent"], ("unknown", "no_sends")),
    (["http_200", "http_200", "http_200", "timeout"], ("progressing", "sends_succeeding")),
    # sends that succeed but fail more often are degraded; sends with no 200 at all are stalled
    (["http_200", "http_529", "timeout"], ("degraded", "sends_failing")),
    (["http_429", "transport"], ("stalled", "no_completions")),
])
def test_cloud_is_judged_by_its_sends_in_the_window(home, classes, expected):
    log(home, (5, context_pass("cloud", "complete", NOTHING_DUE)))
    add(home, "cloud_usage_result", ago=90, meta={"http_class": "http_200"})  # outside the window
    for http in classes:
        add(home, "cloud_usage_result", ago=10, meta={"http_class": http}, model="claude-synthetic")
    row = run(home, {**CFG, "cloud_llm": CLOUD_ON})["cloud_llm"]
    assert (row["verdict"], row["reason"]) == expected


PAYMENT_STOP = {"consecutive_failures": 1, "open_until": 1e30, "failure_class": "payment_required"}


@pytest.mark.parametrize("failure_class, reason", [
    ("payment_required", "payment_required"), ("auth_error", "auth_error"), ("http_5xx", "circuit_open")])
def test_a_sending_cloud_held_by_a_latched_stop_is_stalled_with_its_code(home, failure_class, reason):
    add(home, "cloud_usage_result", ago=10, meta={"http_class": "http_200"})
    add(home, "cloud_circuit", ago=5, content={**PAYMENT_STOP, "failure_class": failure_class})
    before = (home / "data" / "ledger.db").read_bytes()
    result = report(home, {**CFG, "cloud_llm": CLOUD_ON})
    assert verdict(result["pipelines"]["cloud_llm"]) == ("stalled", reason)
    assert result["overall"] == "stalled"
    assert (home / "data" / "ledger.db").read_bytes() == before


@pytest.mark.parametrize("records, expected_codes", [
    # a child that found nothing due: nothing records what is left to send, so it is not idle
    ([context_pass("cloud", "complete", NOTHING_DUE)], [(NOTHING_DUE, 1)]),
    # a unit the daily cap kept from the cloud after its claim is held back, not stuck
    ([context_pass("cloud", "deferred", "patient_context_cloud_deferred", unit="A", cloud_refusal="daily_cap"),
      context_pass("cloud", "deferred", "patient_context_waiting")],
     [("daily_cap", 1), ("patient_context_waiting", 1)]),
    # no child reported: a stopped child and a quiet one look alike
    ([], []),
    # a local lane's passes say nothing about the cloud
    ([context_pass("local", "complete", NOTHING_DUE)], []),
])
def test_a_sending_cloud_with_nothing_sent_is_unknown_with_the_child_codes(home, records, expected_codes):
    log(home, *((10 - i, r) for i, r in enumerate(records)))
    result = report(home, {**CFG, "cloud_llm": CLOUD_ON})
    row = result["pipelines"]["cloud_llm"]
    assert (*verdict(row), codes(row)) == ("unknown", "no_sends", expected_codes)
    assert result["overall"] != "ok"


def test_a_child_that_writes_without_sending_is_not_stalled(home):
    # a lane C audit is done without a send; the cloud reports what it cannot know, the context progresses
    log(home, (10, context_pass("cloud", "progressed", unit="C", done=1)))
    output(home, ago=10, meta={"provider": "anthropic"})
    add(home, "cloud_usage_result", ago=12, meta={"http_class": "not_sent"})
    pipelines = run(home, {**CFG, "cloud_llm": CLOUD_ON})
    assert (*verdict(pipelines["cloud_llm"]), codes(pipelines["cloud_llm"])) == \
        ("unknown", "no_sends", [("not_sent", 1)])
    assert verdict(pipelines["patient_context"]) == ("progressing", "outputs_written")


def test_parsing_the_fetched_rows_stays_inside_the_deadline(home, monkeypatch):
    for _ in range(3):
        add(home, "cloud_usage_result", ago=10, meta={"http_class": "http_200"})
    clock = [0.0]
    parse = pipeline_doctor._json_object

    def slow_parse(raw):
        clock[0] = 100.0  # the deadline passes while the fetched rows are parsed
        return parse(raw)
    monkeypatch.setattr(pipeline_doctor, "_json_object", slow_parse)
    row = run(home, {**CFG, "cloud_llm": CLOUD_ON}, clock=lambda: clock[0])["cloud_llm"]
    assert verdict(row) == ("unknown", "read_deadline")


def test_cloud_switched_on_without_its_key_is_stalled(home, provider):
    provider.clear()
    assert verdict(run(home, {**CFG, "cloud_llm": CLOUD_ON})["cloud_llm"]) == ("stalled", "no_api_key")


@pytest.mark.parametrize("cloud", [{"mode": "off"}, {}])
def test_the_production_shape_progresses_locally_with_the_cloud_disabled(home, provider, cloud):
    # until the cloud resumes: mode off (or no mode and no key), a payment stop latched, the local lanes
    # extracting and writing patient context, Jev with an empty queue
    provider.clear()
    add(home, "cloud_circuit", ago=5, content=PAYMENT_STOP)
    log(home, (50, lane(120)), (10, lane(90)), (30, context_pass("local", "progressed", unit="A", done=1)),
        (5, context_pass("local", "complete", NOTHING_DUE)))
    add(home, "extract_llm", ago=20, model="local-synthetic")
    output(home, OVERVIEW, ago=30)
    result = report(home, {**CFG, "cloud_llm": cloud})
    assert {name: verdict(row) for name, row in result["pipelines"].items()} == {
        "cloud_llm": ("disabled", "cloud_off"), "local_llm": ("progressing", "remaining_decreased"),
        "jev": ("drained", "nothing_left"), "patient_context": ("progressing", "outputs_written")}
    assert result["overall"] == "ok"


def test_a_human_cloud_stop_is_disabled_but_a_restore_stop_is_stalled(home):
    add(home, "cloud_control", ago=5, content="paused")
    assert verdict(run(home, {**CFG, "cloud_llm": CLOUD_ON})["cloud_llm"]) == ("disabled", "cloud_paused")
    add(home, "cloud_control", ago=1, content="paused", meta={"reason": cloud_policy.RESTORE_PAUSE})
    assert verdict(run(home, {**CFG, "cloud_llm": CLOUD_ON})["cloud_llm"]) == ("stalled", "restore_paused")


def test_an_unreadable_or_invalid_config_is_unknown_never_disabled(home):
    pipelines = run(home, None)
    assert verdict(pipelines["cloud_llm"]) == verdict(pipelines["jev"]) == ("unknown", "config_unreadable")
    pipelines = run(home, {"cloud_llm": {"mode": "sometimes"}, "semantic": {"mode": "enforce"}})
    assert verdict(pipelines["cloud_llm"]) == verdict(pipelines["jev"]) == ("unknown", "config_invalid")


def test_a_resting_lane_with_nothing_due_is_unknown_with_its_codes(home):
    # a lane that found nothing due rests a minute and logs each resting pass with the same reason; nothing
    # records how much is left, so a quiet system is not proven drained
    log(home, *((50 - i, context_pass("local", "complete" if i % 2 == 0 else "deferred", NOTHING_DUE))
                for i in range(6)), (40, context_pass("local", "deferred")))
    result = report(home)
    row = result["pipelines"]["patient_context"]
    assert (*verdict(row), row["completions"], row["failures"], codes(row)) == \
        ("unknown", "remaining_not_counted", 0, 0, [(NOTHING_DUE, 6), ("deferred", 1)])
    assert result["overall"] == "unknown"


def test_patients_waiting_for_their_extraction_are_unknown_not_stalled(home):
    log(home, *((50 - 5 * i, context_pass("local", "deferred", "patient_context_waiting")) for i in range(10)))
    row = run(home)["patient_context"]
    assert (*verdict(row), codes(row)) == ("unknown", "remaining_not_counted", [("patient_context_waiting", 10)])


def test_a_failure_recovered_by_a_retry_is_progressing(home):
    log(home, (40, context_pass("local", "failed", "patient_context_length_stop", unit="B")),
        (30, context_pass("local", "progressed", unit="B")), (20, context_pass("local", "complete", NOTHING_DUE)))
    output(home, CHUNK, ago=30)
    output(home, ago=40, failure="patient_context_length_stop")  # the failed attempt's row is no output
    row = run(home)["patient_context"]
    assert (*verdict(row), row["completions"], row["failures"]) == ("progressing", "outputs_written", 1, 1)


def test_outputs_with_more_failures_than_outputs_are_degraded(home):
    # four sources fail six times each; each attempt replaces the source's row, so only the last one is kept
    log(home, *((50 - i, context_pass("local", "failed", "patient_context_length_stop", unit="B")) for i in range(24)),
        (20, context_pass("local", "progressed", unit="A", done=1)))
    for source in range(4):
        add(home, SCAN, ago=27 + source, project_id=1, meta={"source_key": f"s{source}"},
            content={"failure": "patient_context_length_stop", "failure_at": NOW - (27 + source) * MIN})
    output(home, OVERVIEW, ago=20)
    result = report(home)
    row = result["pipelines"]["patient_context"]
    assert (*verdict(row), row["completions"], row["failures"]) == ("degraded", "outputs_failing", 1, 24)
    assert result["overall"] == "degraded"
    assert "総合: 失敗の多い処理があります" in "\n".join(pipeline_doctor._lines(result))


def test_failed_overviews_are_counted_from_the_log(home):
    # lane A keeps a failure only in the patient's progress row: ten failed overviews, three scanned units
    log(home, *((55 - 5 * i, context_pass("local", "failed", "ValueError", unit="A")) for i in range(10)),
        *((ago, context_pass("local", "progressed", unit="B", done=1)) for ago in (40, 30, 20)),
        (2, context_pass("local", "deferred", NOTHING_DUE)))
    for i, ago in enumerate((40, 30, 20)):
        output(home, CHUNK, ago=ago, unit=f"u{i}")
    row = run(home)["patient_context"]
    assert (*verdict(row), row["completions"], row["failures"]) == ("degraded", "outputs_failing", 3, 10)


def test_every_retry_of_a_failing_source_counts(home):
    # four sources fail three times each in the hour; each retry replaces the source's row, the log keeps all
    log(home, *((ago - source, context_pass("local", "failed", "ValueError", unit="B"))
                for source in range(4) for ago in (58, 48, 28)),
        *((ago, context_pass("local", "progressed", unit="B", done=1)) for ago in (45, 35, 25, 15, 10)),
        (2, context_pass("local", "deferred", NOTHING_DUE)))
    for source in range(4):
        add(home, SCAN, ago=28 - source, project_id=1, meta={"source_key": f"s{source}"},
            content={"failure": "ValueError", "failure_at": NOW - (28 - source) * MIN, "attempts": 3})
    for i, ago in enumerate((45, 35, 25, 15, 10)):
        output(home, CHUNK, ago=ago, unit=f"u{i}")
    row = run(home)["patient_context"]
    assert (*verdict(row), row["completions"], row["failures"]) == ("degraded", "outputs_failing", 5, 12)


def test_resting_deferrals_do_not_outweigh_written_outputs(home):
    log(home, *((50 - i, context_pass("local", "progressed", unit="A")) for i in range(3)),
        *((40 - i, context_pass("local", "deferred", "patient_context_waiting")) for i in range(5)))
    for ago in (50, 49, 48):
        output(home, OVERVIEW, ago=ago)
    row = run(home)["patient_context"]
    assert (*verdict(row), row["completions"]) == ("progressing", "outputs_written", 3)


@pytest.mark.parametrize("records", [
    # a completed pass that names the lane of its unit, its output saved before the window
    [context_pass("local", "complete", unit="A", done=1)],
    # a unit the daily cap kept from the cloud after its claim
    [context_pass("local", "deferred", "patient_context_cloud_deferred", unit="B", cloud_refusal="daily_cap")],
    # a summary waiting for its quality check writes no output on every pass
    [context_pass("local", "deferred", "summary_quality_pending", unit="A") for _ in range(10)],
    [context_pass("local", "failed", "patient_context_length_stop", unit="B")],
    [context_pass("local", "deferred", "patient_context_other_role")],
])
def test_patient_context_without_outputs_from_a_live_worker_is_unknown(home, records):
    log(home, *((40 - i, r) for i, r in enumerate(records)))
    assert verdict(run(home)["patient_context"]) == ("unknown", "remaining_not_counted")


@pytest.mark.parametrize("last_pass_min, window, expected", [
    # a worker that passed within SILENT_S is alive, whatever the window
    (30, 5, ("unknown", "remaining_not_counted")),
    (58, 60, ("unknown", "remaining_not_counted")),
    # a claim that hung after the last pass: silent past SILENT_S is stalled
    (85, 60, ("stalled", "no_activity")),
    (None, 60, ("stalled", "no_activity")),
])
def test_patient_context_without_outputs_is_stalled_only_when_every_worker_went_silent(
        home, last_pass_min, window, expected):
    if last_pass_min is not None:
        log(home, (last_pass_min, context_pass("local", "complete", NOTHING_DUE)))
    row = pipeline_doctor.diagnose(home, window, CFG, now=NOW)["pipelines"]["patient_context"]
    assert verdict(row) == expected


def test_a_silence_the_log_does_not_reach_back_over_is_unknown(home):
    # rotated 60 minutes ago: the window is covered, SILENT_S is not
    (home / "data" / "mcs.log").write_text(json.dumps({"event": "synthetic", "ts": NOW - 60 * MIN}) + "\n")
    row = pipeline_doctor.diagnose(home, 30, CFG, now=NOW)["pipelines"]["patient_context"]
    assert verdict(row) == ("unknown", "log_window_truncated")


def test_failed_or_held_rows_are_not_outputs(home):
    log(home, (10, context_pass("local", "failed", "patient_context_length_stop", unit="C")))
    output(home, ago=10, failure="patient_context_length_stop")
    output(home, ago=9, held=True)
    output(home, ago=8, audited=False, quality_state="held")
    output(home, ago=90)  # before the window
    row = run(home)["patient_context"]
    assert (*verdict(row), row["completions"], row["failures"]) == ("unknown", "remaining_not_counted", 0, 1)


def test_a_retried_exception_is_no_failure_and_shows_as_a_code(home):
    # a database locked for three minutes: the child retries its pass every 5 seconds, each ending in an
    # exception that saved nothing (cloud_backlog_codes._context_retry_delay), in a healthy hour
    log(home, *((50 - 10 * i, context_pass("cloud", "progressed", unit="A", done=1)) for i in range(5)),
        *((30 - i / 12, context_pass("cloud", "error", "OperationalError")) for i in range(36)),
        (5, context_pass("cloud", "deferred", NOTHING_DUE)))
    for i in range(5):
        output(home, OVERVIEW, ago=50 - 10 * i)
    result = report(home, {**CFG, "cloud_llm": CLOUD_ON})
    row = result["pipelines"]["patient_context"]
    assert (*verdict(row), row["completions"], row["failures"], codes(row)) == \
        ("progressing", "outputs_written", 5, 0, [("error", 36), (NOTHING_DUE, 1)])


def test_a_failure_kept_by_a_later_hold_counts_once(home):
    # a lane C hold copies the failed row's failure and its time; only the failed pass counts, and a failed
    # pass before the window does not
    log(home, (90, context_pass("local", "failed", "patient_context_length_stop", unit="C")),
        (20, context_pass("local", "failed", "patient_context_length_stop", unit="C")),
        (10, context_pass("local", "deferred", "source_quality_held", unit="C")),
        (5, context_pass("local", "deferred", NOTHING_DUE)))
    output(home, ago=20, failure="patient_context_length_stop")
    add(home, SCAN, ago=10, project_id=1, content={"failure": "patient_context_length_stop", "failure_at": NOW - 20 * MIN,
                                                   "audited": False, "quality_state": "held"})
    add(home, SCAN, ago=10, project_id=2, content={"failure": "patient_context_length_stop", "failure_at": NOW - 90 * MIN,
                                                   "audited": False, "quality_state": "held"})
    row = run(home)["patient_context"]
    assert (row["completions"], row["failures"]) == (0, 1)


def test_outputs_saved_before_every_worker_went_silent_are_stalled(home):
    # a whole day's window: one output 1000 minutes ago, and no worker has logged a pass for 100 minutes
    (home / "data" / "mcs.log").write_text(json.dumps({"event": "synthetic", "ts": NOW - 1500 * MIN}) + "\n")
    log(home, (1000, context_pass("local", "progressed", unit="A", done=1)),
        (100, context_pass("local", "deferred", "patient_context_waiting")))
    output(home, OVERVIEW, ago=1000)
    row = pipeline_doctor.diagnose(home, 1440, CFG, now=NOW)["pipelines"]["patient_context"]
    assert (*verdict(row), row["completions"]) == ("stalled", "no_activity", 1)


def test_a_scanned_unit_counts_once_even_after_a_later_hold_replaced_its_checkpoint(home):
    # lane B saves the unit's chunks and its checkpoint; a lane C hold of the same source then replaces
    # the checkpoint in its slot, leaving the chunks
    log(home, (30, context_pass("local", "progressed", unit="B")),
        (20, context_pass("local", "deferred", "source_quality_pending", unit="C")))
    output(home, CHUNK, ago=30, unit="u1")
    output(home, CHUNK, ago=30, unit="u1")  # a second part of the same unit
    output(home, ago=20, audited=False, quality_state="pending")
    row = run(home)["patient_context"]
    assert (*verdict(row), row["completions"]) == ("progressing", "outputs_written", 1)
    output(home, ago=10, audited=False)  # a checkpoint not yet audited is lane B's, counted by its chunks
    assert run(home)["patient_context"]["completions"] == 1


@pytest.mark.parametrize("meta", [{"provider": "anthropic"}, {"route_provider": "anthropic", "local_fallback": True},
                                  {}])
def test_patient_context_counts_outputs_whichever_worker_wrote_them(home, meta):
    # a local lane that took over the cloud's patients, or serves every patient, writes rows that name
    # the cloud route; a child that failed does not outweigh them
    log(home, (40, context_pass("local", "progressed", unit="B")), (30, context_pass("cloud", "failed", unit="B")))
    output(home, CHUNK, ago=40, meta=meta)
    output(home, ago=30, failure="patient_context_length_stop")
    row = run(home, {**CFG, "cloud_llm": CLOUD_ON})["patient_context"]
    assert (*verdict(row), row["completions"], row["failures"]) == ("progressing", "outputs_written", 1, 1)


def test_patient_context_switched_off_is_disabled(home):
    off = {**CFG, "extract": {"patient_context": {"enabled": False}}}
    result = report(home, off)
    assert verdict(result["pipelines"]["patient_context"]) == ("disabled", "context_off")
    assert verdict(run(home, None)["patient_context"]) == ("unknown", "config_unreadable")  # never off


def test_a_log_rotated_inside_the_window_is_unknown_whatever_its_size(home):
    # maintenance rotates mcs.log past 5 MiB on every tick, well under the 8 MiB tail
    (home / "data" / "mcs.log").write_text("")
    log(home, (8, lane(120)), (2, lane(90)), (1, context_pass("local", "complete", NOTHING_DUE)))
    add(home, "extract_llm", ago=5, model="local-synthetic")
    output(home, ago=5)  # an output does not stand in for a log that does not cover the window
    result = report(home)
    for name in ("local_llm", "patient_context"):
        assert verdict(result["pipelines"][name]) == ("unknown", "log_window_truncated")
    assert result["overall"] == "unknown"


def test_a_query_stopped_by_the_deadline_is_unknown_never_zero(home):
    log(home, (50, lane(120)), (10, lane(90)))
    for _ in range(50):
        add(home, "cloud_usage_result", ago=10, meta={"http_class": "http_200"})
    ticks = iter([0.0, 0.0, 0.0])  # the deadline, the log's first line, the check before the first query

    def clock():
        return next(ticks, 100.0)  # then only SQLite's progress handler sees the deadline pass
    result = report(home, {**CFG, "cloud_llm": CLOUD_ON}, clock=clock, seconds=1, steps=1)
    assert result["overall"] == "unknown"
    for name in ("cloud_llm", "local_llm", "jev", "patient_context"):
        row = result["pipelines"][name]
        assert (row["verdict"], row["reason"]) == ("unknown", "read_deadline")
        assert row["completions"] is None and row["remaining_last"] is None


def test_a_row_limit_is_unknown(home, monkeypatch):
    monkeypatch.setattr(pipeline_doctor, "ROW_LIMIT", 2)
    for _ in range(3):
        add(home, "cloud_usage_result", ago=10, meta={"http_class": "http_200"})
    assert run(home, {**CFG, "cloud_llm": CLOUD_ON})["cloud_llm"]["reason"] == "read_limit"


def test_missing_sources_are_unknown(tmp_path):
    result = report(tmp_path)
    assert result["overall"] == "unknown"
    assert {row["reason"] for row in result["pipelines"].values()} == {"read_failed"}


def test_human_report_leads_with_the_issue_and_keeps_evidence_in_scope():
    rows = {
        "cloud_llm": pipeline_doctor._row("disabled", "cloud_off"),
        "local_llm": pipeline_doctor._row("drained", "nothing_left", points=[0]),
        "jev": pipeline_doctor._row("progressing", "retry_waiting_only", points=[50, 0], completions=2),
        "patient_context": pipeline_doctor._row("stalled", "no_activity"),
    }
    out = "\n".join(pipeline_doctor._lines({"window_min": 5, "overall": "stalled", "pipelines": rows}))
    assert "総合: 停滞している処理があります" in out.splitlines()[1]
    assert out.index("患者コンテキスト: 停滞") < out.index("Jev") < out.index("設定で停止中")
    assert f"直近{pipeline_doctor.SILENT_S // 60}分の記録" in out
    assert "残り0件（観測1回）" in out and "0→0" not in out
    assert "現在の実行対象0件（再試行待ちを除く）" in out and "残り 50→0件" not in out
    assert "残りはすべて再試行を待っています。" in out


def test_cli_prints_counts_and_codes_only(home, monkeypatch, capsys):
    monkeypatch.setattr(pipeline_doctor.mcs_util, "HOME", str(home))
    monkeypatch.setattr(pipeline_doctor.time, "time", lambda: NOW)
    monkeypatch.setattr(pipeline_doctor.mcs_util, "config_read_state", lambda: (CFG, "read"))
    log(home, (50, lane(120)), (10, {**lane(0), "patient": "SYNTHETIC-PRIVATE"}),
        (6, {"event": "patient_context_pass", "status": "deferred", "reason": "SYNTHETIC-PRIVATE"}),
        (5, {**context_pass("cloud", "complete", NOTHING_DUE), "patient": "SYNTHETIC-PRIVATE"}))
    add(home, "extract_llm", ago=20, model="local-synthetic", project_id=424242)
    add(home, "semantic_drain_run", ago=30, content={"left": 0, "done": 1})
    output(home, OVERVIEW, ago=20)
    assert pipeline_doctor.main(["--json"]) == 0
    out = capsys.readouterr().out
    result = json.loads(out)
    assert result["overall"] == "ok"
    assert verdict(result["pipelines"]["cloud_llm"]) == ("disabled", "cloud_off")
    # a reason the log carries that is not a fixed code is reported as unclassified
    assert codes(result["pipelines"]["patient_context"]) == [(NOTHING_DUE, 1), ("unclassified", 1)]
    for secret in ("SYNTHETIC-PRIVATE", "424242", "synthetic"):
        assert secret not in out
    assert pipeline_doctor.main([]) == 0
    out = capsys.readouterr().out
    assert "ローカルLLM: 残りなし" in out and "クラウドLLM: 設定で停止中（cloud_off）" in out
    assert "作業しなかった回の理由 patient_context_nothing_due 1回・unclassified 1回" in out
    monkeypatch.setattr(pipeline_doctor.mcs_util, "config_read_state", lambda: ({}, "unreadable"))
    assert pipeline_doctor.main([]) == 1
    capsys.readouterr()
    with pytest.raises(SystemExit):
        pipeline_doctor.main(["--window-min", "100000"])


def test_context_pass_times_interruptions_and_waits_are_summed_from_the_window_only(home):
    # P-3 (#895 #902): scan / work / save times by quantile, overall and by lane, scan interruptions and the
    # waiting counters, from the window's pass records only; a worked pass keeps its times too.
    log(home, (70, context_pass("local", "deferred", NOTHING_DUE, scan_ms=99999, scan_interrupts=1)),
        *((50 - i, context_pass("local", "deferred", NOTHING_DUE, scan_ms=10 * (i + 1),
                                wait_no_eligible_sources=2, wait_no_due_lane=1)) for i in range(19)),
        (20, context_pass("cloud", "progressed", unit="A", done=1, scan_ms=400, work_ms=3000, save_ms=50)),
        (10, context_pass("local", "progressed", unit="B", done=1, scan_ms=5, work_ms=800, save_ms=True)),
        (5, context_pass("local", "deferred", "patient_context_scan_incomplete", scan_ms=7, scan_interrupts=1)))
    timing = report(home)["context_timing"]
    assert timing["passes"] == 22 and timing["scan_interrupts"] == 1
    scans = sorted([10 * (i + 1) for i in range(19)] + [400, 5, 7])
    assert timing["scan_ms"] == {"n": 22, "p50": scans[10], "p95": scans[20], "max": 400}
    assert timing["work_ms"] == {"n": 2, "p50": 800, "p95": 3000, "max": 3000}
    # a value that is not a whole count (True) is no sample
    assert timing["save_ms"] == {"n": 1, "p50": 50, "p95": 50, "max": 50}
    assert timing["lanes"] == {"A": {"work_ms": {"n": 1, "p50": 3000, "p95": 3000, "max": 3000},
                                     "save_ms": {"n": 1, "p50": 50, "p95": 50, "max": 50}},
                               "B": {"work_ms": {"n": 1, "p50": 800, "p95": 800, "max": 800}, "save_ms": None}}
    assert timing["waits"] == {"wait_no_eligible_sources": 38, "wait_no_due_lane": 19}
    out = "\n".join(pipeline_doctor._lines(report(home)))
    assert "患者コンテキストの処理時間: 記録22回、走査の中断1回" in out
    assert "走査 中央" in out and "p95 190ms" in out and "最大400ms（22回）" in out
    assert "待たせた患者（延べ） wait_no_eligible_sources 38・wait_no_due_lane 19" in out


def test_context_pass_times_are_not_read_as_zero_when_the_log_does_not_cover_the_window(home):
    (home / "data" / "mcs.log").write_text(json.dumps(
        {**context_pass("local", "deferred", NOTHING_DUE, scan_ms=5), "ts": NOW - 10 * MIN}) + "\n")
    result = report(home)
    assert result["context_timing"] is None
    assert "患者コンテキストの処理時間: 未取得" in "\n".join(pipeline_doctor._lines(result))
    # a covered window without a pass is counted as none, with no quantiles
    (home / "data" / "mcs.log").write_text(json.dumps({"event": "synthetic", "ts": NOW - 90 * MIN}) + "\n")
    timing = report(home)["context_timing"]
    assert timing == {"passes": 0, "scan_interrupts": 0, "scan_ms": None, "work_ms": None, "save_ms": None,
                      "lanes": {}, "waits": {}}


def _patients(home, *rows):
    """Synthetic patients ``(project_id, archived, overview_ago, post_agos)``, minutes before NOW."""
    with closing(sqlite3.connect(home / "data" / "ledger.db")) as db, db:
        for pid, archived, made, posts in rows:
            db.execute("INSERT INTO patients(project_id,is_archived) VALUES(?,?)", (pid, archived))
            for index, ago in enumerate(posts):
                db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts) VALUES(?,?,?)",
                           (pid * 100 + index, pid, int(NOW - ago * MIN)))
    for pid, _archived, made, _posts in rows:
        if made is not None:
            add(home, OVERVIEW, ago=made, project_id=pid, content={}, meta={"model": "local-synthetic"})


def _followup(home, pid, *, closed=False):
    with closing(sqlite3.connect(home / "data" / "ledger.db")) as db, db:
        db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,priority,first_seen_at,"
                   "last_seen_at,closed_at) VALUES(?,?,'mention',?,1,?,?,?)",
                   (f"{pid:032x}", f"synthetic:{pid}", pid, NOW - 3600, NOW - 3600, NOW if closed else None))


def _homecare_visits(home, visits):
    """A synthetic home-care ledger: one registered room per patient and ``(project_id, date, status)`` visits."""
    import homecare_catalog
    import homecare_records
    import homecare_store
    registry = homecare_catalog.registry(["pharmacy"])
    db = homecare_store.connect(home / "data" / "homecare.db", registry.modules)
    try:
        actor = homecare_records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                                        actor=None, registry=registry)["staff_id"]
        patients = {}
        for project, date, status in visits:
            if project not in patients:
                patients[project] = homecare_records.create(db, "patient", {"name": f"合成 患者{project}", "phone": "0"},
                                                            actor=actor, registry=registry)["patient_id"]
                db.execute("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,registered_patient_id,"
                           "created_at) VALUES(?,?,'patient',?,1.0)", (project, 500 + project, patients[project]))
            db.execute("INSERT INTO visits(patient_id,staff_id,kind,visit_date,status,version,created_at,updated_at) "
                       "VALUES(?,?,'pharmacy.home_visit',?,?,1,1.0,1.0)",
                       (patients[project], actor, date, status))
        db.commit()
    finally:
        db.close()


def test_context_freshness_splits_near_visits_and_open_follow_ups_from_the_other_patients(home):
    # P-2 (#926): NOW is 1970-01-24 at the site; a planned visit up to two site days later or an open
    # follow-up item puts a patient in the first group. Only counts and seconds are reported.
    _patients(home, (11, 0, 100, [30]), (12, 0, 10, [60]), (13, 0, None, [300, 200]), (14, 1, None, [500]),
              (15, 0, None, []), (16, 0, None, [40]))
    _followup(home, 13)
    _followup(home, 12, closed=True)
    _homecare_visits(home, [(11, "1970-01-26", "planned"), (12, "1970-01-27", "planned"),
                            (16, "1970-01-25", "cancelled")])
    fresh = report(home)["context_freshness"]
    assert fresh == {"priority_state": "ok",
                     "priority": {"patients": 2, "stale": 2, "rate": 1.0, "longest_wait_s": 300 * 60},
                     "other": {"patients": 3, "stale": 1, "rate": 0.333, "longest_wait_s": 40 * 60},
                     "never_made": 2, "oldest_wait_s": 300 * 60}
    out = "\n".join(pipeline_doctor._lines(report(home)))
    assert "訪問2日以内・対応待ちの患者: 2人中 未更新2人（100.0%）、最長待機 5時間0分" in out
    assert "それ以外の患者: 3人中 未更新1人、最長待機 40分" in out


def test_context_freshness_counts_the_latest_saved_overview_under_either_name(home):
    import patient_context_refresh_state as state

    _patients(home, (11, 0, None, [60]), (12, 0, None, [90, 30]), (13, 0, 10, [60]), (14, 0, 90, [60]))
    for pid, ago in [(11, 10), (12, 45), (13, 90), (14, 10)]:
        add(home, state.LEGACY_KIND, ago=ago, project_id=pid, content={}, meta={"model": "local-synthetic"})
    _homecare_visits(home, [(11, "1970-01-24", "planned"), (12, "1970-01-25", "planned")])
    fresh = report(home)["context_freshness"]
    assert fresh["priority"] == {"patients": 2, "stale": 1, "rate": 0.5, "longest_wait_s": 30 * 60}
    assert fresh["other"] == {"patients": 2, "stale": 0, "rate": 0.0, "longest_wait_s": None}
    assert fresh["never_made"] == 0
    assert fresh["oldest_wait_s"] == 30 * 60


def test_context_freshness_without_a_readable_home_care_ledger_keeps_every_patient_in_one_group(home):
    _patients(home, (11, 0, 100, [30]), (12, 0, 10, [60]))
    _followup(home, 12)
    fresh = report(home)["context_freshness"]
    assert fresh["priority_state"] == "missing" and fresh["priority"] is None
    assert fresh["other"] == {"patients": 2, "stale": 1, "rate": 0.5, "longest_wait_s": 30 * 60}
    assert "訪問2日以内・対応待ちの患者: 未取得（在宅台帳がありません）" in "\n".join(pipeline_doctor._lines(report(home)))
    (home / "data" / "homecare.db").write_bytes(b"not a database, synthetic")
    fresh = report(home)["context_freshness"]
    assert fresh["priority_state"] == "unreadable" and fresh["priority"] is None
    # a configuration that keeps the context off reads no freshness
    assert report(home, {**CFG, "extract": {"patient_context": {"enabled": False}}})["context_freshness"] is None


def test_a_stopped_provider_is_shown_as_degraded_while_another_one_sends(home, provider, monkeypatch):
    import mcs_util
    monkeypatch.setattr(mcs_util, "HOME", str(home))
    provider["openai"] = "synthetic-key"
    add(home, "cloud_provider_stop", ago=5, content=PAYMENT_STOP, model="anthropic")
    add(home, "cloud_usage_result", ago=1, meta={"http_class": "http_200"}, model="gpt-synthetic")
    cloud = {**CLOUD_ON, "provider": "auto", "daily_cost_limit_usd": 50, "monthly_cost_limit_usd": 500}
    result = report(home, {**CFG, "cloud_llm": cloud})
    row = result["pipelines"]["cloud_llm"]
    assert row["verdict"] == "progressing" and row["stopped_providers"] == {"anthropic": "payment_required"}
    text = "\n".join(pipeline_doctor._lines(result))
    assert "縮退" in text and "Anthropic" in text and "payment_required" in text
