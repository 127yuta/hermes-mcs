"""The health watch reopens a closed admission epoch only on proof that the backend is empty.

The AI server is synthetic: its listener, start time and slots are stubbed."""
import ast
import json
import time
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import pytest

import environment_diagnostics
import llm_admission as adm
import llm_admission_opener as opener
import llm_switch
import local_llm
import mcs_util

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

    root = tmp_path / "root"
    (root / "data").mkdir(parents=True)
    monkeypatch.setattr(mcs_util, "HOME", str(root))
    # The opener looks for a managed model selection there; never the developer's own folder.
    monkeypatch.setattr(llm_switch, "ROOT", tmp_path / "llm-switch")
    monkeypatch.setattr(local_llm, "_BROKERS", {})
    monkeypatch.setenv("MCS_LLM_ADMISSION", state.path)
    monkeypatch.setattr(adm, "_proc_started", lambda pid: "proc:1000")
    monkeypatch.setattr(adm, "_pid_alive", lambda pid: False)
    monkeypatch.setattr(opener, "_listener_pids", lambda endpoint: set(state.pids))
    monkeypatch.setattr(environment_diagnostics, "process_started_at",
                        lambda pid, **kw: state.started)
    monkeypatch.setattr(local_llm, "bounded_request", request)
    _claimed_long_ago(state.path)
    yield state
    for broker in local_llm._BROKERS.values():
        broker.close()


def _claimed_long_ago(path, at=0.0):
    """The store has been the one in use since ``at``, by default longer than any job budget."""
    state_dir = local_llm.admission_state_dir()
    adm.claim_store(state_dir, path)
    record = Path(state_dir, adm.ACTIVE_STORE_RECORD)
    record.write_text(json.dumps({**json.loads(record.read_text()), "claimed_at": at}))


def _closed_at(path, value, direct_until=None):
    broker = adm.Broker(path)
    with broker.db:
        broker.db.execute("UPDATE admission_meta SET rotated_at=?, direct_until=?",
                          (value, direct_until))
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
    _closed_at(server.path, now - adm.LEASE_S - 100, direct_until=now - 100)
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


OFF = {"local_llm": {"admission": False}}


def _open(server):
    """An epoch the opener itself opened, on a server that then keeps running."""
    _crash_with_live_permit(server.path)
    _closed_at(server.path, time.time() - 60)
    server.started = time.time() - 30
    assert opener.run(CFG) == {"state": "open", "reason": "reopened"}


def _send_directly(monkeypatch):
    """One synthetic request through the real shared send path, without a permit."""
    seen = []

    def send(url, method, body, timeout, deadline=None):
        seen.append(body)
        return 200, {}, json.dumps({"choices": [
            {"message": {"content": "{}"}, "finish_reason": "stop"}]}).encode()

    assert local_llm.chat("synthetic prompt", request_fn=send)["status"] == 200
    assert len(seen) == 1 and "admission_token" not in seen[0]


def test_an_off_period_the_watch_never_saw_is_not_continued(server, monkeypatch):
    """Off and on again between two watches (PR #1270 review, finding 1)."""
    _open(server)
    resident = local_llm._broker(server.path)     # keeps its handle through the toggle
    epoch = resident.epoch()
    assert resident.acquire("mcs.extract", "BACKLOG")["admitted"]
    _send_directly(monkeypatch)                   # admission was off; no watch ran
    # A client is refused before any watch runs, and the watch does not adopt it either.
    assert resident.acquire("mcs.extract", "BACKLOG")["reason"] == "epoch_closed"
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}
    assert resident.epoch() == epoch + 1
    assert resident.fenced_until() >= time.time() + adm.LEASE_S - 60


def test_the_watch_closes_an_epoch_another_process_still_holds(server, monkeypatch):
    """The watch joins the store beside a resident client that has not sent since."""
    _open(server)
    resident = local_llm._broker(server.path)
    _send_directly(monkeypatch)
    assert not resident.is_open()
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}
    assert adm.recorded_state(server.path) == "closed"


def test_an_unset_and_restored_custom_store_is_not_continued(server, monkeypatch):
    """MCS_LLM_ADMISSION names the store as well (PR #1270 review, finding 2)."""
    _open(server)
    monkeypatch.delenv("MCS_LLM_ADMISSION")
    assert opener.run({}) is None                 # the watch cannot see the custom store
    _send_directly(monkeypatch)
    monkeypatch.setenv("MCS_LLM_ADMISSION", server.path)
    assert adm.recorded_state(server.path) == "open"
    assert adm.recorded_state(server.path, local_llm.admission_state_dir()) == "closed"
    assert opener.run({}) == {"state": "closed", "reason": "server_not_restarted"}
    assert adm.recorded_state(server.path) == "closed"


def test_an_off_period_without_any_send_keeps_the_epoch(server):
    _open(server)
    assert opener.run(OFF) is None
    assert opener.run(CFG) == {"state": "open"}


def test_a_switched_store_waits_out_the_permits_of_the_previous_one(server, tmp_path, monkeypatch):
    """A closed store must not open beside requests the previous store admitted."""
    first, second = server.path, str(tmp_path / "second.db")
    _closed_at(second, time.time() - 7200)        # closed long before the running server
    _open(server)
    previous = local_llm._broker(first)
    sent, admitted = (previous.acquire("mcs.extract", "BACKLOG")["permit_id"] for _ in range(2))
    assert previous.sent(sent)["sent"]
    monkeypatch.setenv("MCS_LLM_ADMISSION", second)
    for _ in range(2):                            # a repeated watch neither opens nor restarts the wait
        assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}
    assert not previous.sent(admitted)["sent"]    # the previous store stops at the switch
    assert previous.acquire("mcs.extract", "BACKLOG")["reason"] == "epoch_closed"
    _claimed_long_ago(second, time.time() - 160)  # restarted after the switch, inside the budget
    server.started = time.time() - 100
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}
    _claimed_long_ago(second)                     # the budget passed and the server restarted
    assert opener.run(CFG) == {"state": "open", "reason": "reopened"}
    # Back again: the first store does not continue either.
    monkeypatch.setenv("MCS_LLM_ADMISSION", first)
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}


def test_an_open_store_is_not_continued_after_another_was_in_use(server, tmp_path, monkeypatch):
    """Away and back while the first store itself was never touched."""
    _open(server)
    state_dir = local_llm.admission_state_dir()
    adm.claim_store(state_dir, str(tmp_path / "second.db"))
    adm.claim_store(state_dir, server.path)
    assert adm.recorded_state(server.path) == "open"
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}


@pytest.mark.parametrize("damage", ["marker_lost", "record_lost", "record_corrupt"])
def test_lost_evidence_closes_the_epoch(server, damage):
    _open(server)
    state = Path(local_llm.admission_state_dir())
    if damage == "marker_lost":
        (state / adm.DIRECT_SEND_MARKER).unlink()
    elif damage == "record_lost":
        (state / adm.ACTIVE_STORE_RECORD).unlink()
    else:
        (state / adm.ACTIVE_STORE_RECORD).write_text("{")
    assert adm.recorded_state(server.path, str(state)) == "closed"
    for _ in range(2):                            # restored evidence proves nothing earlier
        assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}


def test_a_direct_send_during_marker_creation_keeps_its_time(tmp_path, monkeypatch):
    link = adm.os.link

    def send_first(src, dst):
        adm.note_direct_send(str(tmp_path))
        link(src, dst)

    monkeypatch.setattr(adm.os, "link", send_first)
    before = time.time() - 1
    adm.claim_store(str(tmp_path), str(tmp_path / "adm.db"))
    assert adm._direct_sent_at(str(tmp_path)) >= before
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        adm.ACTIVE_STORE_RECORD, adm.DIRECT_SEND_MARKER]


def test_an_admitted_send_leaves_the_epoch_open(server, monkeypatch):
    _open(server)

    def send(url, method, body, timeout, deadline=None):
        assert body["admission_token"]
        return 200, {}, json.dumps({"choices": [
            {"message": {"content": "{}"}, "finish_reason": "stop"}]}).encode()

    out = local_llm.admitted_chat("mcs.extract", "synthetic prompt", request_fn=send)
    assert out["status"] == 200 and "admission" not in out
    assert opener.run(CFG) == {"state": "open"}


def test_a_store_from_an_older_version_gets_a_fresh_grace_period(server):
    _crash_with_live_permit(server.path)
    _closed_at(server.path, time.time() - 7200)
    broker = adm.Broker(server.path)
    with broker.db:
        broker.db.execute("CREATE TABLE old AS SELECT singleton,epoch,state,rt_waiting,rotated_at"
                          " FROM admission_meta")
        broker.db.execute("DROP TABLE admission_meta")
        broker.db.execute("ALTER TABLE old RENAME TO admission_meta")
    broker.close()
    server.started = time.time() - 3600
    assert opener.run(CFG) == {"state": "closed", "reason": "server_not_restarted"}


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


def test_recorded_state_reads_without_creating_or_recovering(tmp_path, monkeypatch):
    monkeypatch.setattr(adm, "_proc_started", lambda pid: "proc:1000")
    path = str(tmp_path / "adm.db")
    assert adm.recorded_state(path) is None and not Path(path).exists()
    broker = adm.Broker(path)
    assert adm.recorded_state(path) == "closed"
    broker.open_epoch(lambda: True)
    assert broker.acquire("mcs.extract", "BACKLOG")["admitted"]
    epoch = broker.epoch()
    broker.close()
    assert adm.recorded_state(path) == "open"     # the live permit is left for the next broker
    broker = adm.Broker(path)
    assert broker.epoch() == epoch + 1
    broker.close()


def test_production_has_one_open_epoch_caller():
    callers = [str(path.relative_to(ROOT))
               for source in ("mcs", "mcs_standalone", "hermes_plugin", "adapters", "lineworks_adapter")
               for path in (ROOT / source).rglob("*.py")
               for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
               if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and node.func.attr == "open_epoch"]
    assert callers == ["mcs/llm/admission/llm_admission_opener.py"]


def test_a_send_stalled_between_clock_and_marker_holds_the_reopening_check(server, monkeypatch):
    """A time read before the check began must not land after the check read the marker."""
    _open(server)
    state_dir = local_llm.admission_state_dir()
    clock, sampled, written = time.time_ns, Event(), Event()
    stamps, seen = [], []

    def stalled_clock():
        stamps.append(clock())
        sampled.set()
        assert written.wait(10)
        return stamps[0]

    monkeypatch.setattr(adm.time, "time_ns", stalled_clock)
    sender = Thread(target=adm.note_direct_send, args=(state_dir,))
    watch = Thread(target=lambda: local_llm._broker(server.path).open_epoch(
        lambda: seen.append(adm._direct_sent_at(state_dir)) or False))
    sender.start()
    assert sampled.wait(10)
    watch.start()
    watch.join(0.2)
    assert watch.is_alive() and not seen          # the check waits for the write
    written.set()
    sender.join(10)
    watch.join(10)
    assert seen == [pytest.approx(stamps[0] / 1e9)]
