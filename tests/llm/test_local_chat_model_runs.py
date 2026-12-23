"""The office screen's comparison of several local models (#1329): a fake Mac and fake processes only."""
from dataclasses import replace
from itertools import product
import json
import os
import sqlite3
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import error_codes
import llm_candidates as lc
import llm_monitor
import llm_operation
import llm_runs
import llm_transition as moves
import local_chat_model_runs as screen
import local_chat_models as panel
import mcs_local_chat as chat
import mcs_util
import update_reservation
from fake_launchd import FakeMac
from local_results_testkit import Model, conclude

SCORING = "5" * 64


class Process:
    """The comparison as the server sees it: it ends when the test says so."""

    def __init__(self, args, **options):
        self.args, self.options, self.code = args, options, None
        self.ended = threading.Event()

    def poll(self):
        return self.code

    def wait(self):
        assert self.ended.wait(10)
        return self.code

    def end(self, code, text=""):
        self.options["stderr"].write(text.encode())
        self.options["stderr"].flush()
        self.code = code
        self.ended.set()
        for thread in threading.enumerate():
            if thread is not threading.current_thread() and thread.daemon and getattr(thread, "_target", None) is screen._watch:
                thread.join(10)


@pytest.fixture
def mac(tmp_path, monkeypatch):
    mac = FakeMac(tmp_path / "mac", monkeypatch)
    mac.run_original("q")
    mac.profile.update(web_switch=True, web_benchmark=True, tenant_home=str(mac.data.parent))
    mac.save()
    monkeypatch.setenv("MCS_ROOT", str(mac.data.parent))
    monkeypatch.setattr(panel.sys, "platform", "darwin")
    monkeypatch.setattr(panel, "_JOB", {"state": "idle"})
    monkeypatch.setattr(panel, "system_value", lambda *_args: "")
    monkeypatch.setattr(screen, "_CHILD", {})
    monkeypatch.setattr(screen, "_VIEWS", {})
    monkeypatch.setattr(screen, "_SCORING", {"key": SCORING})
    mac.started = []

    def popen(args, **options):
        assert args[1:3] == [str(panel._SCRIPT), "series"] and options["start_new_session"] is True
        mac.started.append(Process(args, **options))
        return mac.started[-1]
    monkeypatch.setattr(screen, "subprocess", SimpleNamespace(
        Popen=popen, run=None, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError))
    yield mac
    for process in mac.started:
        if process.poll() is None:
            process.end(1)


def handler(mac, **changes):
    server = SimpleNamespace(tailnet_host="demo", allowed=None, read_only=False, homecare="/synthetic/homecare.db",
                             access_log_dir=mac.data, live_ledger=None)
    h = Mock(user={"admin": True, "staff_id": 7}, server=server)
    h._csrf_ok.return_value = h._audit.return_value = True
    for name, value in changes.items():
        setattr(server if hasattr(server, name) else h, name, value)
    return h


def post(mac, h=None, **body):
    """Status and answer of one request."""
    h = h or handler(mac)
    h._send.reset_mock()
    h._json.reset_mock()
    screen.change(h, body)
    return h._json.call_args.args if h._json.called else (h._send.call_args.args[0], None)


def get(mac, h=None):
    h = h or handler(mac)
    h._send.reset_mock()
    h._json.reset_mock()
    screen.status(h)
    return h._json.call_args.args if h._json.called else (h._send.call_args.args[0], None)


def picked(*keys):
    return [item.opaque for key in keys for item in lc.inventory(baseline=False).candidates if item.key == key]


def planned(mac, *keys):
    status, plan = post(mac, action="plan", candidates=picked(*(keys or ("a", "b"))))
    assert status == 200
    return plan


def started(mac, *keys):
    plan = planned(mac, *keys)
    assert post(mac, action="start", run=plan["run"], plan=plan["plan"])[0] == 202
    return plan


def finish(run, **changes):
    state = {**llm_runs.read_state(run), "phase": "finished", "outcome": "completed", "restored": True, "waiting": None}
    llm_runs.write_state(run, state | changes)


def publish(mac, *models, **changes):
    """A finished run with a report made by the real judgement."""
    run = planned(mac)["run"]
    finish(run, **changes)
    report = conclude(*(models or (Model("a"), Model("b", 5.0))), run=run)
    report["scoring"]["key"] = SCORING
    report["machine"] = llm_runs.machine()
    return llm_runs.publish(run, report)


# ---- who may do what ----

WHO = {"admin": {}, "staff": {"user": {"admin": False, "staff_id": 7}}, "developer": {"user": None},
       "read_only": {"read_only": True}, "patients": {"allowed": frozenset({1})}, "no_ledger": {"homecare": None},
       "other_office": {"access_log_dir": "/synthetic/other/data"}}


@pytest.mark.parametrize("who", WHO)
@pytest.mark.parametrize(("switch", "benchmark"), list(product((True, False), repeat=2)))
def test_who_may_start_stop_and_recover(mac, monkeypatch, who, switch, benchmark):
    plan = planned(mac)
    run = plan["run"]
    mac.profile.update(web_switch=switch, web_benchmark=benchmark)
    mac.save()
    h = handler(mac, **WHO[who])
    permitted = who == "admin"
    with llm_runs.held(run):
        assert post(mac, h, action="cancel", run=run)[0] == (202 if permitted else 403)
        assert llm_runs.cancelled(run) == permitted
    (mac.root / "runs" / run / "cancel").unlink(missing_ok=True)
    can_start = permitted and switch and benchmark
    assert post(mac, h, action="inspect")[0] == (200 if can_start else 403)
    assert post(mac, h, action="plan", candidates=picked("a"))[0] == (200 if can_start else 403)
    assert post(mac, h, action="start", run=run, plan=plan["plan"])[0] == (202 if can_start else 403)
    assert len(mac.started) == can_start
    assert get(mac, h)[0] == (200 if permitted else 403)
    if can_start:
        mac.started[0].end(0)
    # The way back is the existing request, and neither permission closes it.
    (mac.root / "restore.json").write_text(json.dumps({"run": None, "tenant_home": mcs_util.HOME}))
    thread = Mock()
    monkeypatch.setattr(panel, "threading", SimpleNamespace(Thread=thread))
    h._json.reset_mock()
    panel.change(h, {"target": "recover", "confirm": True})
    assert thread.called == permitted
    assert mac.events == []


def test_nothing_is_done_without_the_csrf_token(mac):
    plan = planned(mac)
    h = handler(mac)
    h._csrf_ok.return_value = False
    for body in ({"action": "inspect"}, {"action": "plan", "candidates": picked("a")},
                 {"action": "start", "run": plan["run"], "plan": plan["plan"]}, {"action": "cancel", "run": plan["run"]}):
        assert post(mac, h, **body)[0] == 403
    assert not mac.started and not llm_runs.cancelled(plan["run"])


def test_the_requests_reach_the_screen_module_only():
    assert chat.REQUEST_OPS["api/ops/model.runs"] is screen.change
    assert not chat.reader_route("api/ops/model.runs", write=True)
    assert not chat.reader_route("api/ops/model.runs", write=False)


@pytest.mark.parametrize("body", [
    None, [], {}, {"action": "adopt"}, {"action": ["plan"]}, {"action": "inspect", "path": "/x"},
    {"action": "plan"}, {"action": "plan", "candidates": []}, {"action": "plan", "candidates": "c-" + "0" * 20},
    {"action": "plan", "candidates": [1]}, {"action": "plan", "candidates": ["https://example.invalid/model"]},
    {"action": "plan", "candidates": ["../../model"]}, {"action": "plan", "candidates": ["c-" + "0" * 20] * 2},
    {"action": "plan", "candidates": [f"c-{index:020x}" for index in range(lc.LIMIT + 3)]},
    {"action": "plan", "candidates": ["c-" + "0" * 20], "command": "ls"},
    {"action": "start", "run": "x"}, {"action": "start", "run": 1, "plan": "p"}, {"action": "cancel", "run": ["x"]},
    {"target": "auto", "confirm": True, "preset": "a"}])
def test_a_malformed_or_older_request_is_refused(mac, body):
    h = handler(mac)
    screen.change(h, body)
    h._send.assert_called_once_with(400)
    assert not mac.started and not (mac.root / "runs").exists()


# ---- choosing and confirming ----

def test_a_model_added_while_the_screen_is_open_can_be_chosen(mac):
    before = {row["key"] for row in post(mac, action="inspect")[1]["candidates"]}
    mac.register("new", "Never-Heard-Of", name="<img src=x>", quantization="SQ-4", revision="2027-01")
    rows = {row["key"]: row for row in post(mac, action="inspect")[1]["candidates"]}
    assert set(rows) - before == {"new"} and "fingerprint" in rows["new"]["reason"]
    assert rows["b"]["reason"] is None                              # the others stay usable
    lc.fingerprint(["new"])
    rows = {row["key"]: row for row in post(mac, action="inspect")[1]["candidates"]}
    assert rows["new"]["reason"] is None and rows["new"]["standing"]["state"] == "unmeasured"
    assert (rows["new"]["name"], rows["new"]["quantization"], rows["new"]["revision"]) == ("<img src=x>", "SQ-4", "2027-01")
    assert len(rows["new"]["short"]) == 12 and rows["qwen"]["current"]
    assert [row["key"] for row in planned(mac, "new")["order"]] == ["qwen", "new"]
    assert mac.events == [] and not mac.started                     # reading and planning start nothing


def test_unusable_candidates_say_why_and_never_stop_the_others(mac):
    mac.register("odd", "Odd", launch="unheard-of-v9")
    mac.register("gone", "Gone")
    lc.fingerprint(["gone"])
    (mac.models / "gone.strata").unlink()
    rows = {row["key"]: row for row in post(mac, action="inspect")[1]["candidates"]}
    assert "起動方式" in rows["odd"]["reason"] and "見つかりません" in rows["gone"]["reason"]
    assert rows["a"]["reason"] is None
    assert post(mac, action="plan", candidates=[rows["a"]["candidate"], rows["odd"]["candidate"]]) == (
        409, {"error": "llm_run_not_ready"})
    assert not (mac.root / "runs").exists()


def test_every_reason_has_a_sentence_and_no_code_is_shown(mac):
    texts = screen.texts()["codes"]
    assert set(screen.PLAN_TEXTS) == error_codes.LLM_PLAN_CODES
    assert error_codes.LLM_RUN_CODES <= set(texts)
    for status in (lc.MISSING, lc.RECHECK, lc.UNSUPPORTED):
        item = lc.Candidate(key="x", slot="x", launch="", status=status, reasons=("something_new",))
        assert screen._reason(item, None) and "something_new" not in screen._reason(item, None)


def test_the_plan_tells_what_is_confirmed(mac, tmp_path, monkeypatch):
    mac.swap = 1024**2
    plan = planned(mac)
    assert [row["key"] for row in plan["order"]] == ["qwen", "a", "b"]
    assert plan["volumes"][0]["free"] >= plan["volumes"][0]["required_free"]
    assert (plan["memory"]["pressure"], plan["memory"]["swap"], plan["cases"], plan["update"]) == (1, 1024**2, None, None)
    report = publish(mac)
    ledger = tmp_path / "ledger.db"
    sqlite3.connect(ledger).close()
    monkeypatch.setattr(update_reservation, "read", lambda *_a: {"status": "waiting", "start": update_reservation.MORNING})
    status, plan = post(mac, handler(mac, live_ledger=ledger), action="plan", candidates=picked("a"))
    assert (status, plan["update"], plan["cases"]) == (200, "morning", report["models"][0]["counts"]["planned"])


def test_an_old_choice_starts_nothing(mac):
    chosen, plan = picked("b"), planned(mac, "b")
    (mac.models / "b.strata").write_text("other contents of the same length?")
    lc.fingerprint(["b"])
    assert post(mac, action="plan", candidates=chosen) == (409, {"error": "candidate_changed"})
    assert post(mac, action="start", run=plan["run"], plan=plan["plan"])[0] == 409
    plan = planned(mac, "a")
    assert post(mac, action="start", run=plan["run"], plan="p-other") == (409, {"error": "plan_changed"})
    assert post(mac, action="start", run="missing", plan=plan["plan"]) == (409, {"error": "llm_run_invalid"})
    kept = llm_runs.read_plan(plan["run"])
    (mac.root / "runs" / plan["run"] / "plan.json").write_text(json.dumps(dict(kept, tenant_home="/synthetic/other")))
    assert post(mac, action="start", run=plan["run"], plan=plan["plan"])[0] == 409
    assert not mac.started


# ---- starting once ----

def test_a_repeated_start_finds_the_same_run(mac):
    plan, answers = planned(mac), []
    body = {"action": "start", "run": plan["run"], "plan": plan["plan"]}
    taps = [threading.Thread(target=lambda: answers.append(post(mac, handler(mac), **body))) for _ in range(4)]
    for tap in taps:
        tap.start()
    for tap in taps:
        tap.join(10)
    assert answers == [(202, {"ok": True, "run": plan["run"]})] * 4 and len(mac.started) == 1
    assert get(mac)[1]["state"] == "running"
    # A second confirmed plan of another tab waits its turn.
    assert post(mac, action="plan", candidates=picked("a")) == (409, {"error": "llm_operation_busy"})
    finish(plan["run"])
    mac.started[0].end(0)
    assert post(mac, **body)[0] == 202 and len(mac.started) == 1    # over, and never begun again


def test_a_restarted_server_finds_and_stops_the_run(mac, monkeypatch):
    run = started(mac)["run"]
    monkeypatch.setattr(screen, "_CHILD", {})
    llm_runs.write_state(run, {**llm_runs.read_state(run), "phase": "measuring", "position": 1, "condition": "long",
                               "condition_done": 18, "condition_planned": 40, "done": 100, "planned": 633})
    with llm_runs.held(run):
        now = get(mac)[1]
        assert (now["state"], now["run"]["run"], now["run"]["position"], now["run"]["condition_done"]) == ("running", run, 1, 18)
        assert "result" not in now
        for _ in range(3):
            assert post(mac, action="cancel", run=run)[0] == 202
        assert get(mac)[1]["run"]["cancel_requested"]
        other = planned_beside(mac)
        assert post(mac, action="cancel", run=other) == (409, {"error": "stale"})
        assert not llm_runs.cancelled(other)
    log = [json.loads(line) for line in (mac.root / "switch.jsonl").read_text().splitlines()]
    assert [(row["state"], row["actor"]) for row in log] == [("started", 7), ("cancelling", 7)]
    assert post(mac, action="cancel", run=run) == (409, {"error": "stale"})      # nobody carries it out any more
    assert now_state(mac) == "idle" and get(mac)[1]["run"]["interrupted"]


def planned_beside(_mac):
    return llm_runs.create(lc.plan(picked("a")), picked("a"))


def now_state(mac):
    return get(mac)[1]["state"]


@pytest.mark.parametrize("filename, change", [
    ("plan.json", {"tenant_home": "/synthetic/\0"}), ("plan.json", {"plan": {}}),
    ("state.json", {"updated": None}), ("state.json", {"code": ["broken"]}),
])
def test_an_unreadable_run_does_not_hide_the_other_runs(mac, filename, change):
    previous = publish(mac)
    run = planned_beside(mac)
    finish(run)
    path = llm_runs.folder(run) / filename
    path.write_text(json.dumps(dict(json.loads(path.read_text()), **change)))
    status, now = get(mac)
    assert status == 200 and now["run"]["run"] == previous["run"] == now["result"]["run"]
    assert [row["run"] for row in llm_runs.reports()] == [previous["run"]]


@pytest.mark.parametrize(("code", "text", "shown"), [
    (22, "測らない候補: c-1 (same_entity)\nllm_ocr_running: 合成\n", "llm_ocr_running"),
    (22, "plan_changed\n", "plan_changed"),
    (1, "Traceback /private/secret: x\n", "llm_run_failed")])
def test_a_refused_start_tells_its_reason(mac, code, text, shown):
    started(mac)
    mac.started[0].end(code, text)
    now = get(mac)[1]
    assert (now["state"], now["run"]["phase"], now["run"]["code"]) == ("idle", "planned", shown)
    assert "/private" not in json.dumps(now)


def test_a_process_that_cannot_be_started_or_logged_leaves_nothing_running(mac, monkeypatch):
    plan = planned(mac)
    body = {"action": "start", "run": plan["run"], "plan": plan["plan"]}
    with monkeypatch.context() as patch:
        patch.setattr(panel, "record_operation", lambda _entry: False)
        assert post(mac, **body) == (503, {"error": "llm_run_failed"}) and not mac.started
    monkeypatch.setattr(screen.subprocess, "Popen", Mock(side_effect=OSError("/private/python")))
    assert post(mac, **body) == (503, {"error": "llm_run_failed"})
    assert now_state(mac) == "idle"


@pytest.mark.parametrize(("left", "code"), [("restore.json", "llm_recovery_required"), ("pending", "llm_switch_incomplete")])
def test_an_unfinished_operation_comes_first(mac, left, code):
    plan = planned(mac)
    (mac.root / left).write_text("{}")
    assert post(mac, action="start", run=plan["run"], plan=plan["plan"]) == (409, {"error": code})
    assert not mac.started


# ---- what is shown ----

def reserved(mac, run):
    kept = llm_runs.read_plan(run)
    order = lc.confirm(kept["plan_id"], kept["selection"]).order
    return moves.reserve(run, order[0], order[1:])


def test_a_change_of_model_is_no_recovery_until_the_process_is_gone(mac, monkeypatch):
    run = planned(mac)["run"]
    record = reserved(mac, run)
    record["phase"] = "releasing"
    moves._save(record)
    llm_runs.write_state(run, {**llm_runs.read_state(run), "phase": "switching", "position": 1})
    monkeypatch.setattr(panel, "host_metrics", lambda _settings: {})
    h = handler(mac)
    with llm_operation.operation(mac.root), llm_runs.held(run):      # as the comparison holds them
        now = get(mac)[1]
        assert (now["state"], now["run"]["transition"]) == ("running", "releasing")
        panel.status(h)
        assert h._json.call_args.args[1]["recovery"] is False
    assert now_state(mac) == "recovery"
    panel.status(h)
    assert h._json.call_args.args[1]["recovery"] is True
    # The profile is not needed for the way back; another office's record is not ours to recover.
    (mac.root / "profile.json").write_text("{")
    assert now_state(mac) == "recovery"
    monkeypatch.setattr(panel, "_JOB", {"state": "recovery", "target": "recover", "run": run, "reason": "llm_start_failed"})
    assert get(mac)[1]["recovery"] == {"failed": True, "reason": "llm_start_failed"}
    record["tenant_home"] = "/synthetic/other"
    moves._save(record)
    assert get(mac)[0] == 403
    h._send.reset_mock()
    panel.change(h, {"target": "recover", "confirm": True})
    h._send.assert_called_once_with(403)


def test_a_failed_way_back_is_told_only_of_the_record_that_was_tried(mac, monkeypatch):
    first = planned(mac)["run"]
    reserved(mac, first)
    monkeypatch.setattr(panel, "threading", SimpleNamespace(Thread=Mock()))
    h = handler(mac)
    panel.change(h, {"target": "recover", "confirm": True})
    h._json.assert_called_once_with(202, {"ok": True})
    monkeypatch.setitem(panel._JOB, "state", "recovery")            # as the worker leaves a refused attempt
    monkeypatch.setitem(panel._JOB, "reason", "llm_start_failed")
    assert get(mac)[1]["recovery"] == {"failed": True, "reason": "llm_start_failed"}
    # Recovered in the terminal, which this server is not told. Then another comparison is cut off.
    (mac.root / "restore.json").unlink()
    assert now_state(mac) == "idle"
    reserved(mac, planned(mac)["run"])
    now = get(mac)[1]
    assert (now["state"], now["recovery"]) == ("recovery", None)


def test_work_of_another_process_is_no_interruption(mac, monkeypatch):
    """The terminal's comparison or recovery, or one that outlived a restart of this server."""
    order = lc.plan(picked("a")).order
    moves.reserve("1-pair", order[0], order[1:])                    # has no folder below runs/
    monkeypatch.setattr(panel, "host_metrics", lambda _settings: {})
    h = handler(mac)
    for held, state in ((True, "busy"), (False, "recovery")):
        fd = llm_operation.hold(mac.root) if held else None
        try:
            now = get(mac)[1]
            assert (now["state"], now["recovery"]) == (state, None)
            panel.status(h)
            shown = h._json.call_args.args[1]
            assert (shown["recovery"], shown["busy"]) == (not held, held)
        finally:
            if fd is not None:
                os.close(fd)
    os.close(llm_operation.hold(mac.root))                          # asking keeps nothing
    # A record of another office is not offered for recovery in either part of the screen.
    record = json.loads((mac.root / "restore.json").read_text())
    record["tenant_home"] = "/synthetic/other"
    moves._save(record)
    monkeypatch.setattr(panel, "tenant", lambda _server, settings: settings.get("tenant_home") != "/synthetic/other")
    panel.status(h)
    shown = h._json.call_args.args[1]
    assert (now_state(mac), shown["recovery"], shown["busy"]) == ("busy", False, True)
    (mac.root / "restore.json").unlink()
    panel.status(h)
    shown = h._json.call_args.args[1]
    assert (now_state(mac), shown["recovery"], shown["busy"]) == ("idle", False, False)


def test_a_changed_office_in_the_profile_does_not_hide_the_way_back(mac, monkeypatch):
    record = reserved(mac, planned(mac)["run"])
    mac.profile["tenant_home"] = "/synthetic/moved"
    mac.save()
    monkeypatch.setattr(panel, "host_metrics", lambda _settings: {})
    h = handler(mac)
    assert now_state(mac) == "recovery"
    panel.status(h)
    shown = h._json.call_args.args[1]
    assert shown["recovery"] is True and shown["models"] == {} and not shown["enabled"]
    record["tenant_home"] = "/synthetic/other"
    moves._save(record)
    assert get(mac)[0] == 403
    (mac.root / "restore.json").unlink()                            # back again: the profile decides alone
    assert get(mac)[0] == 403


@pytest.mark.parametrize("home", ["~no-such-user-synthetic/.mcs", "/synthetic/\0", 5])
def test_an_unusable_office_in_the_profile_does_not_hide_the_way_back(mac, monkeypatch, home):
    record = reserved(mac, planned(mac)["run"])
    mac.profile["tenant_home"] = home
    mac.save()
    monkeypatch.setattr(panel, "host_metrics", lambda _settings: {})
    h = handler(mac)
    assert now_state(mac) == "recovery"
    panel.status(h)
    shown = h._json.call_args.args[1]
    assert shown["recovery"] is True and not shown["enabled"]
    record["tenant_home"] = "/synthetic/other"                      # it opens nobody else's record
    moves._save(record)
    assert get(mac)[0] == 403
    (mac.root / "restore.json").unlink()
    assert get(mac)[0] == 403
    h._send.reset_mock()
    panel.status(h)
    h._send.assert_called_once_with(403)


def test_a_switch_of_the_model_is_seen_in_the_state(mac):
    first = get(mac)[1]["selected"]
    assert first and get(mac)[1]["selected"] == first
    (mac.root / "active").write_text("/synthetic/models/other")
    other = get(mac)[1]["selected"]
    assert other and other != first and "/" not in other
    (mac.root / "active").unlink()
    assert get(mac)[1]["selected"] == first


def test_measured_restored_and_kept_are_told_apart(mac, monkeypatch):
    run = started(mac)["run"]
    finish(run)
    mac.started[0].end(0)
    assert now_state(mac) == "running"                              # the report is being made
    llm_runs.write_state(run, {**llm_runs.read_state(run), "publish_code": "llm_run_publish_failed"})
    now = get(mac)[1]
    assert (now["state"], now["run"]["published"], now["run"]["restored"], now["result"]) == ("idle", None, True, None)
    llm_runs.publish(run, conclude(Model("a"), Model("b", 5.0), run=run))
    llm_runs.write_state(run, {**llm_runs.read_state(run), "publish_code": None, "history": "failed"})
    now = get(mac)[1]
    assert (now["run"]["published"], now["run"]["history"], now["result"]["run"]) == ("result", "failed", run)


def test_an_unsuccessful_run_leaves_the_last_result_on_the_screen(mac):
    report = publish(mac)
    run = planned(mac)["run"]
    finish(run, outcome="stopped", code="llm_run_cancelled")
    path = mac.root / "runs" / run / "state.json"
    path.write_text(json.dumps(dict(json.loads(path.read_text()), updated=int(time.time()) + 5)))
    now = get(mac)[1]
    assert (now["run"]["run"], now["run"]["outcome"], now["run"]["code"]) == (run, "stopped", "llm_run_cancelled")
    assert now["result"]["run"] == report["run"]
    assert set(now["result"]["decisions"]) == set(screen.TASKS)
    assert now["result"]["decisions"]["extraction"]["decision"] == "recommend"


def test_older_results_stay_readable_after_the_run_is_gone(mac, monkeypatch):
    report = publish(mac)
    old = {"run": "1-old", "recorded": 5, "models": [{"position": 0, "name": "架空", "short": "abc", "key": "a"}],
           "decisions": {"summary": {"decision": "keep", "reason": "current_fastest", "positions": []}}}
    broken = [dict(old, run="bad", recorded=None), dict(old, run="missing", decisions=None),
              dict(old, run="bad-model", models=[None]), {"run": "incomplete"}]
    monkeypatch.setattr(llm_monitor, "comparisons", lambda: [dict(old, run=report["run"]), *broken, old])
    older = get(mac)[1]["older"]
    assert [row["run"] for row in older] == ["1-old"] and older[0]["models"] == [{"position": 0, "name": "架空", "short": "abc"}]


def test_an_outdated_result_is_named_and_an_unknown_scoring_is_not_guessed(mac, monkeypatch):
    assert post(mac, action="inspect")[1]["unchecked"] == []        # there is no result yet
    publish(mac)                                                    # of models that are not registered here
    found = post(mac, action="inspect")[1]
    assert set(found["outdated"]) == {"baseline_changed", "model_changed"} and found["unchecked"] == []
    monkeypatch.setattr(screen, "scoring", lambda: None)
    found = post(mac, action="inspect")[1]
    assert "scoring_changed" not in found["outdated"] and {row["standing"] for row in found["candidates"]} == {None}
    assert found["unchecked"] == ["scoring_changed"]
    seen = lc.inventory()
    monkeypatch.setattr(lc, "inventory", lambda **_options: replace(seen, baseline=None, baseline_reason="baseline_unverified"))
    found = post(mac, action="inspect")[1]
    assert "baseline_changed" not in found["outdated"] and found["unchecked"] == ["baseline_changed", "scoring_changed"]


def test_the_scoring_is_asked_from_the_evaluation_once(mac, monkeypatch):
    monkeypatch.setattr(screen, "_SCORING", {})
    run = Mock(side_effect=[Mock(returncode=0, stdout="/private/path\n"), Mock(returncode=0, stdout=SCORING + "\n")])
    monkeypatch.setattr(screen.subprocess, "run", run)
    assert [screen.scoring() for _ in range(3)] == [None, SCORING, SCORING]
    assert run.call_args.args[0][2:] == ["series", "--scoring"]


def test_an_unreadable_candidate_is_not_reported_as_changed(mac):
    publish(mac, Model("a", key="qwen"), Model("b", key="b"))
    (mac.models / "b.strata").unlink()
    found = post(mac, action="inspect")[1]
    assert found["outdated"] == ["baseline_changed"] and found["unchecked"] == ["model_changed"]
    mac.rows.clear()
    mac.save()
    found = post(mac, action="inspect")[1]
    assert found["outdated"] == ["baseline_changed", "model_changed"] and found["unchecked"] == []
    mac.hardware = ["?", "?", "?", "?"]
    assert post(mac, action="inspect")[1]["unchecked"] == ["machine_changed"]


def test_no_answer_carries_a_path_a_command_or_a_response(mac):
    publish(mac)
    answers = [post(mac, action="inspect")[1], planned(mac), get(mac)[1]]
    started(mac)
    answers.append(get(mac)[1])
    for answer in answers:
        answer.pop("texts", None)                                   # our own fixed sentences
        text = json.dumps(answer, ensure_ascii=False)
        assert str(mac.home) not in text and "tenant_home" not in text and "strata serve" not in text
        assert "--profile" not in text and "case_id" not in text and "evidence" not in text


def test_an_open_screen_is_logged_once_for_each_state(mac, monkeypatch):
    h, clock = handler(mac), [0.0]
    monkeypatch.setattr(screen, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))
    for _ in range(5):
        clock[0] += 3
        assert get(mac, h)[0] == 200
    assert h._audit.call_count == 1
    run = started(mac)["run"]
    get(mac, h)
    llm_runs.write_state(run, {**llm_runs.read_state(run), "done": 5})
    get(mac, h)
    assert h._audit.call_count == 2
    clock[0] += screen.VIEW_GAP_S + 1                               # looked at again later
    get(mac, h)
    assert h._audit.call_count == 3
    h._audit.return_value = False
    clock[0] += screen.VIEW_GAP_S + 1
    assert get(mac, h)[0] == 503


def test_view_deduplication_expires_and_only_retains_recent_successes(mac, monkeypatch):
    h, clock = handler(mac), [0.0]
    monkeypatch.setattr(screen, "_VIEWS_LIMIT", 2)
    monkeypatch.setattr(screen, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    state = {"state": "idle", "run": None}

    def view(who):
        h.user["staff_id"] = who
        return screen._recorded(h, state)

    assert view(1) and view(2)
    clock[0] = screen.VIEW_GAP_S
    assert view(1) and view(3)
    assert list(screen._VIEWS) == [1, 3]
    assert h._audit.call_count == 3
    h._audit.return_value = False
    assert not view(2) and not view(2)
    assert list(screen._VIEWS) == [1, 3]
    assert h._audit.call_count == 5
    h._audit.return_value = True
    clock[0] += screen.VIEW_GAP_S + 1
    assert view(1) and list(screen._VIEWS) == [1]
    assert h._audit.call_count == 6


def test_another_process_that_holds_the_lock_is_not_disturbed(mac):
    """Asking for the state takes no operation lock, so it cannot make a start or an update fail."""
    fd = llm_operation.hold(mac.root)
    try:
        assert get(mac)[0] == 200
    finally:
        os.close(fd)
