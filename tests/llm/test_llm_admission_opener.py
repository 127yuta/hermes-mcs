"""The health watch reopens a closed admission epoch only on proof that the backend is empty.

The AI server is synthetic: its listener, start time and slots are stubbed."""
import ast
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import environment_diagnostics
import llm_admission as adm
import llm_admission_opener as opener
import local_llm

ROOT = Path(__file__).resolve().parents[2]
CFG = {"local_llm": {"admission": True}}
SERVER_PID = 4242


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A synthetic AI server; ``started``, ``pids`` and ``busy`` steer the evidence."""
    state = SimpleNamespace(path=str(tmp_path / "adm.db"), pids={SERVER_PID},
                            started=0.0, busy=False, slots_answer=True, slot_calls=0)

    def request(url, method, body, timeout, deadline=None):
        assert (url, method) == ("http://127.0.0.1:8080/slots", "GET")
        state.slot_calls += 1
        if not state.slots_answer:
            raise OSError("synthetic refusal")
        return 200, {}, json.dumps(
            [{"id": n, "is_processing": state.busy and n == 1} for n in range(3)]).encode()

    monkeypatch.setenv("MCS_LLM_ADMISSION", state.path)
    monkeypatch.setattr(adm, "_proc_started", lambda pid: "proc:1000")
    monkeypatch.setattr(adm, "_pid_alive", lambda pid: False)
    monkeypatch.setattr(opener, "_listener_pids", lambda endpoint: set(state.pids))
    monkeypatch.setattr(environment_diagnostics, "process_started_at",
                        lambda pid, **kw: state.started)
    monkeypatch.setattr(local_llm, "bounded_request", request)
    return state


def _closed_at(path, value):
    broker = adm.Broker(path)
    with broker.db:
        broker.db.execute("UPDATE admission_meta SET rotated_at=?", (value,))
    broker.close()


def _crash_with_live_permit(path):
    """An owner exits with a sent request; the next start fences it and closes the epoch."""
    broker = adm.Broker(path)
    if not broker.is_open():
        assert broker.open_epoch(lambda: True)
    permit = broker.acquire("mcs.extract", "BACKLOG")["permit_id"]
    assert broker.sent(permit)["sent"]
    broker.close()
    broker = adm.Broker(path)
    assert not broker.is_open()
    broker.close()
    return permit


def test_disabled_admission_creates_no_store(server, monkeypatch):
    monkeypatch.delenv("MCS_LLM_ADMISSION")
    assert opener.run({}) is None
    assert opener.run({"local_llm": {"admission": False}}) is None
    assert not Path(server.path).exists() and server.slot_calls == 0


def test_a_new_epoch_waits_out_unrecorded_senders_before_it_opens(server):
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}
    now = time.time()
    _closed_at(server.path, now - adm.LEASE_S - 100)
    server.started = now - 150                    # after the closure, inside the lease
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}
    server.started = now - 50
    assert opener.run(CFG) == {"state": "open", "reason": "reopened"}
    assert opener.run(CFG) == {"state": "open"}


def test_reopening_after_a_crash_does_not_double_the_slots(server):
    permit = _crash_with_live_permit(server.path)
    server.started = time.time() - 3600           # the server that still holds the request
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}
    _closed_at(server.path, time.time() - 60)
    server.started = time.time() - 30
    assert opener.run(CFG) == {"state": "open", "reason": "reopened"}
    broker = adm.Broker(server.path, slots=2)
    try:
        assert broker._permit(permit)["state"] == "fenced"
        assert broker.sent(permit)["reason"] == "stale_epoch"
        assert [broker.acquire("mcs.extract", "BACKLOG")["admitted"] for _ in range(3)] == [True, True, False]
        assert opener.run(CFG) == {"state": "open"}          # joins nothing, retires nothing
        assert broker.status()["occupying"]["BACKLOG"] == 2
        assert not broker.acquire("mcs.extract", "BACKLOG")["admitted"]
    finally:
        broker.close()


def test_a_clean_restart_keeps_the_open_epoch(server):
    broker = adm.Broker(server.path)
    assert broker.open_epoch(lambda: True)
    epoch = broker.epoch()
    broker.close()
    assert opener.run(CFG) == {"state": "open"} and server.slot_calls == 0
    broker = adm.Broker(server.path)
    assert broker.epoch() == epoch and broker.is_open()
    broker.close()


def test_an_opener_that_dies_while_verifying_leaves_the_epoch_closed(server, monkeypatch):
    _crash_with_live_permit(server.path)
    _closed_at(server.path, time.time() - 60)
    server.started = time.time() - 30
    with monkeypatch.context() as patch:
        def killed(endpoint):
            raise KeyboardInterrupt
        patch.setattr(opener, "_listener_pids", killed)
        with pytest.raises(KeyboardInterrupt):
            opener.run(CFG)
    assert adm.recorded_state(server.path) == "closed"
    server.busy = True                            # the next run verifies again from the start
    assert opener.run(CFG) == {"state": "closed", "reason": "server_busy"}
    server.busy = False
    assert opener.run(CFG) == {"state": "open", "reason": "reopened"}


@pytest.mark.parametrize("change,reason", [
    ({"pids": set()}, "server_not_observed"),
    ({"started": None}, "server_start_unknown"),
    ({"started": "future"}, "clock_unverified"),
    ({"started": "tie"}, "server_not_restarted"),
    ({"busy": True}, "server_busy"),
    ({"slots_answer": False}, "server_busy"),
])
def test_unproven_evidence_keeps_the_epoch_closed(server, change, reason):
    _crash_with_live_permit(server.path)
    closed = float(int(time.time()) - 60)
    _closed_at(server.path, closed)
    server.started = closed + 30
    for key, value in change.items():
        setattr(server, key, {"future": time.time() + 3600, "tie": closed}.get(value, value)
                if isinstance(value, str) else value)
    assert opener.run(CFG) == {"state": "closed", "reason": reason}
    assert adm.recorded_state(server.path) == "closed"


def test_every_listener_must_be_newer_than_the_closure(server, monkeypatch):
    _crash_with_live_permit(server.path)
    _closed_at(server.path, time.time() - 60)
    server.pids = {SERVER_PID, SERVER_PID + 1}
    monkeypatch.setattr(environment_diagnostics, "process_started_at",
                        lambda pid, **kw: time.time() - (30 if pid == SERVER_PID else 3600))
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}


def test_a_possibly_live_fenced_owner_extends_the_closure(server, monkeypatch):
    _crash_with_live_permit(server.path)
    _closed_at(server.path, time.time() - 60)
    server.started = time.time() - 30
    monkeypatch.setattr(adm, "_pid_alive", lambda pid: True)
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}
    # A reused pid belongs to another process: the recorded owner is gone.
    broker = adm.Broker(server.path)
    with broker.db:
        broker.db.execute("UPDATE permits SET owner_pid=9000001, owner_started='proc:1'")
    broker.close()
    assert opener.run(CFG) == {"state": "open", "reason": "reopened"}


def test_a_remote_endpoint_is_never_opened(server):
    _crash_with_live_permit(server.path)
    cfg = {"local_llm": {"admission": True, "url": "http://192.0.2.1:8080/v1/chat/completions"}}
    assert opener.run(cfg) == {"state": "closed", "reason": "endpoint_not_loopback"}
    assert server.slot_calls == 0


@pytest.mark.parametrize("returncode,stdout,expected", [
    (0, "p4242\nf7\np4243\nf8\n", {4242, 4243}), (1, "p4242\n", set()), (0, "", set())])
def test_listener_pids_need_a_complete_listing(monkeypatch, returncode, stdout, expected):
    calls = []

    def listing(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=returncode, stdout=stdout)

    monkeypatch.setattr(opener.os, "access", lambda *a: True)
    monkeypatch.setattr(opener.subprocess, "run", listing)
    assert opener._listener_pids("http://127.0.0.1:9191/v1/chat/completions") == expected
    assert "-iTCP:9191" in calls[0]


def test_recorded_state_reads_without_creating_or_recovering(tmp_path):
    path = str(tmp_path / "adm.db")
    assert adm.recorded_state(path) is None and not Path(path).exists()
    broker = adm.Broker(path)
    assert adm.recorded_state(path) == "closed"
    broker.open_epoch(lambda: True)
    broker.acquire("mcs.extract", "BACKLOG")
    epoch = broker.epoch()
    broker.close()
    assert adm.recorded_state(path) == "open"     # the live permit is left for the next broker
    broker = adm.Broker(path)
    assert broker.epoch() == epoch + 1
    broker.close()


@pytest.mark.parametrize("outcome,expected", [
    (None, None), ({"state": "open"}, {"state": "open"}),
    (RuntimeError("synthetic"), {"state": "unknown", "reason": "opener_error"})])
def test_health_watch_runs_the_opener_and_records_its_result(tmp_path, monkeypatch, outcome, expected):
    import health_recovery
    import health_report
    import health_watch
    import notify_auto_repair
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    config = tmp_path / "config.json"
    config.write_text("{}")
    config.chmod(0o600)
    (data / "health.json").write_text(json.dumps({"overall": "ok", "at": 990, "state_reasons": []}))

    def run(cfg):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(health_report, "attachment_free_mb", lambda path=None: None)
    monkeypatch.setattr(health_recovery, "run", lambda *a: {"enabled": False, "actions": []})
    monkeypatch.setattr(notify_auto_repair, "run", lambda *a, **k: {"enabled": False, "actions": []})
    monkeypatch.setattr(opener, "run", run)
    assert health_watch.main(["--home", str(tmp_path), "--config", str(config), "--send"]) == 0
    status = json.loads((tmp_path / health_watch.STATUS_REL).read_text())
    assert status.get("llm_admission") == expected


def test_production_has_one_open_epoch_caller():
    callers = [str(path.relative_to(ROOT))
               for source in ("mcs", "mcs_standalone", "hermes_plugin", "adapters", "lineworks_adapter")
               for path in (ROOT / source).rglob("*.py")
               for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
               if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and node.func.attr == "open_epoch"]
    assert callers == ["mcs/llm/admission/llm_admission_opener.py"]
