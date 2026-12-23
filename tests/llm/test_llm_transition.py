"""One model at a time, and back to the original one after any interruption (#1325). Synthetic only."""
import importlib.util
import itertools
import json
import os
from pathlib import Path
import sys

import pytest

import error_codes
import llm_operation
import llm_switch as sw
import llm_transition as moves
from fake_launchd import GIB, LABEL, FakeMac, Killed, reason
from writer_lock import acquire_run_lock

REPO = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("compare_transition", REPO / "scripts/evaluation/compare_local_backends.py")
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)

HUMAN = {"use_qwen": True, "reason": "合成の理由"}


@pytest.fixture
def mac(tmp_path, monkeypatch):
    return FakeMac(tmp_path / "mac", monkeypatch)


def begin(mac, original, *targets):
    mac.run_original(original.lower())
    keys = {"Q": "qwen"}
    return moves.reserve("run-1", moves.registered(keys.get(original, original)),
                         [moves.registered(keys.get(key, key)) for key in targets])


def back(mac, original):
    """The original is loaded, the record is gone and an ordinary request passes."""
    assert mac.loaded == original and mac.record() is None
    model = "Q" if original == "Q" else "Model-A"
    with sw.wire(sw.ENDPOINT, {"model": model}) as body:
        assert body["model"] == model
    assert sw.verified_backend() == model
    assert not list(mac.root.glob("runs/*/*.plist"))


def held(mac):
    with pytest.raises(sw.SwitchBusy), sw.wire(sw.ENDPOINT, {"model": "Q"}):
        pytest.fail("an ordinary request must wait")
    return (mac.root / "restore.json").exists()     # it may be damaged


@pytest.mark.parametrize("original, targets", [
    ("Q", ["a", "b"]), ("a", ["b", "c"]), ("a", ["Q", "b"]), ("a", ["a2"]), ("Q", ["c"])])
def test_each_model_is_loaded_alone_and_the_original_returns(mac, original, targets):
    """Includes names the program does not know, models without a draft, and two of the same name."""
    saved = {name: (mac.root / name).read_bytes() for name in ("preset", "profile.json")}
    record = begin(mac, original, *targets)
    selection = (mac.root / "active").exists(), mac.qwen.read_bytes()
    for index, key in enumerate(targets):
        seen = moves.advance(record, index)
        assert seen["gpu"] == "unobserved" and seen["notes"] == []
        assert mac.loaded == key and held(mac)
        token = sw.evaluation_owner.set(moves.loaded(record))
        try:                                    # nothing is left locked that would stop the measurement
            model = moves.loaded(record).model
            assert sw.verified_backend() == sw.selected_model(sw.ENDPOINT, "other") == model
            with sw.wire(sw.ENDPOINT, {"model": model, "id_slot": 1}) as body:
                assert ("id_slot" in body) is (key == "Q")
        finally:
            sw.evaluation_owner.reset(token)
    moves.restore(record)
    assert mac.starts() == [*targets, original]
    mac.assert_one_at_a_time()
    back(mac, original)
    assert selection == ((mac.root / "active").exists(), mac.qwen.read_bytes())
    assert saved == {name: (mac.root / name).read_bytes() for name in saved}


@pytest.mark.parametrize("login", [False, True])
@pytest.mark.parametrize("original, targets", [("Q", ["a", "b"]), ("a", ["b", "Q"])])
def test_recovery_after_a_kill_at_any_moment(tmp_path, original, targets, login):
    """Every write, unload and load, just before and just after it. Recovery itself is killed as well."""
    for kill_at in itertools.count(1):
        with pytest.MonkeyPatch.context() as patch:
            mac = FakeMac(tmp_path / str(kill_at), patch)
            mac.points, mac.kill_at = 0, kill_at
            try:
                record = begin(mac, original, *targets)
                for index in range(len(targets)):
                    moves.advance(record, index)
                moves.restore(record)
                break
            except Killed:
                pass
            if login:
                mac.login()
            # A record from before the first check only says that nothing was stopped: a login that
            # brought Qwen up instead of Strata is then the ordinary case that ``qwen`` settles.
            record = mac.record()
            waiting = record is not None and not (login and record["phase"] == "reserved")
            assert record or mac.loaded == original or login
            for again in itertools.count(1):    # each attempt is killed a little later
                mac.points, mac.kill_at = 0, again
                try:
                    moves.recover()
                    break
                except Killed:
                    assert mac.record() is not None or mac.loaded == original
            assert "必要はありません" in moves.recover()
            mac.assert_one_at_a_time()
            assert mac.record() is None
            if waiting:
                back(mac, original)
    assert kill_at > 20


def test_the_comparison_command_runs_to_the_end_under_its_own_locks(mac, tmp_path, monkeypatch):
    mac.run_original("q")
    out = tmp_path / "out"
    out.mkdir()
    measured = []

    def measure(directory, key, progress, profile):
        assert (profile["qwen"], profile["inkling"], profile["preset"]) == ("Q", "Model-A", "a")
        assert llm_operation.update_refusal() == "llm_operation_busy"
        model = mac.job[2].model
        with sw.guard(sw.ROOT / "lock", False), sw.wire(sw.ENDPOINT, {"model": model}):
            measured.append((key, model))
        progress(bench.CORPORA[0], 1, 1)
        row = dict.fromkeys(bench.MATCH, 1)
        row.update(actual_model=model, preset="a", errors=[], e2e_success_rate=1, elapsed_s=1, performance={},
                   fields={}, false_assertion={"total": 0}, cases=[{"id": "synthetic"}])
        (directory / f"{key}.json").write_text(json.dumps(dict.fromkeys(bench.CORPORA, row)))
    monkeypatch.setattr(bench, "measure", measure)
    monkeypatch.setattr(sys, "argv", ["compare", "auto", str(out), "--expected-preset=a"])
    bench.main()
    assert measured == [("qwen", "Q"), ("inkling", "Model-A")] and mac.starts() == ["a", "Q"]
    assert json.loads((mac.root / "comparison.json").read_text())["preset"] == "a"
    assert llm_operation.update_refusal() is None
    back(mac, "Q")


def test_a_refused_comparison_tells_its_code_and_changes_nothing(mac, tmp_path, monkeypatch):
    mac.run_original("q")
    mac.busy = True
    monkeypatch.setattr(sys, "argv", ["compare", "auto", str(tmp_path)])
    with pytest.raises(SystemExit) as stopped:
        bench.main()
    assert stopped.value.code == bench.REFUSED
    assert json.loads((tmp_path / "refused.json").read_text()) == {"code": "llm_requests_active"}
    assert mac.record() is None and mac.events == []


# ---- before the first stop ----

@pytest.mark.parametrize("trouble, code", [
    ("reload", "llm_reload_pending"), ("sysctl", "llm_memory_unobservable"), ("headroom", "llm_memory_unobservable"),
    ("busy", "llm_requests_active"), ("definition", "llm_entity_unverified"), ("foreign", "llm_service_unmanaged"),
    ("space", "llm_record_invalid"), ("full", "llm_record_invalid"), ("pending", "llm_switch_incomplete"), ("weights", "llm_entity_unverified")])
def test_what_is_not_certain_beforehand_stops_nothing(mac, trouble, code):
    mac.run_original("q")
    items = [moves.registered("qwen"), moves.registered("b")]
    if trouble == "reload":
        (mac.data / ".llama-reload-pending").touch()
    elif trouble in ("sysctl", "headroom"):
        mac.unreadable.add(trouble)
    elif trouble == "definition":               # the process still runs with other arguments
        mac.job[2].argv = [*mac.job[2].argv, "--ctx-size", "1"]
    elif trouble == "space":
        mac.fail_save = 0
    elif trouble == "pending":
        (mac.root / "pending").touch()
    elif trouble == "weights":
        (mac.models / "qwen.gguf").unlink()
    else:
        setattr(mac, trouble, True)
    assert reason(moves.reserve, "run-1", items[0], items[1:]) == code
    assert mac.record() is None and mac.events == [] and mac.loaded == "Q"


@pytest.mark.parametrize("trouble, code", [
    ("target", "llm_entity_changed"), ("target gone", "llm_entity_unverified"), ("origin", "llm_entity_changed"),
    ("job file", "llm_entity_changed"), ("busy", "llm_requests_active"), ("sysctl", "llm_memory_unobservable"),
    ("space", "llm_record_invalid"), ("ps", "llm_release_unverified")])
def test_a_step_that_cannot_be_finished_does_not_begin(mac, trouble, code):
    record = begin(mac, "Q", "b")
    if trouble == "target":
        mac.file("b.strata", "other contents")
    elif trouble == "target gone":
        (mac.models / "b.strata").unlink()
    elif trouble == "origin":
        mac.file("qwen.gguf", "other contents")
    elif trouble == "job file":
        (mac.root / "runs/run-1/0.plist").write_bytes(b"other")
    elif trouble == "space":
        mac.fail_save = 0
    elif trouble == "busy":
        mac.busy = True
    else:
        mac.unreadable.add(trouble)
    assert reason(moves.advance, record, 0) == code
    assert mac.events == [] and mac.loaded == "Q" and held(mac)
    assert record["phase"] == "measuring" and record["next"] is None


@pytest.mark.parametrize("step", ["_save", "_confirm", "_group"])
def test_an_interrupt_before_the_first_stop_leaves_no_record(mac, monkeypatch, step):
    mac.run_original("q")
    items = [moves.registered("qwen"), moves.registered("b")]
    real, seen = getattr(moves, step), []

    def interrupted(*args):
        real(*args)
        seen.append(mac.record() is not None)
        raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(moves, step, interrupted)
        with pytest.raises(KeyboardInterrupt):
            moves.reserve("run-1", items[0], items[1:])
    assert seen == [True] and mac.events == []
    back(mac, "Q")
    moves.reserve("run-2", items[0], items[1:])     # the next comparison can begin


def test_an_interrupt_after_a_stop_keeps_the_record(mac, monkeypatch):
    record = begin(mac, "Q", "b")
    with monkeypatch.context() as patch:
        patch.setattr(moves, "_release", lambda *_args, **_options: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            moves.advance(record, 0)
    assert mac.loaded is None and held(mac)
    moves.recover()
    assert mac.starts() == ["Q"]
    back(mac, "Q")


def test_a_request_being_answered_is_not_interrupted(mac):
    record = begin(mac, "Q", "b")
    with sw.guard(mac.root / "lock", False):
        assert reason(moves.advance, record, 0) == "llm_requests_active"
        assert reason(moves.recover) == "llm_requests_active"
    assert mac.events == []
    moves.recover()
    back(mac, "Q")


# ---- between two models ----

def _hold(mac, kind):
    if kind == "pressure":
        mac.pressure = 4
    elif kind == "headroom":
        mac.headroom = -1
    elif kind == "swap":
        def grow():
            mac.swap += 1024**2
        mac.on_sleep = grow
    elif kind == "children":
        mac.exit_delay = 10**6
    elif kind == "foreign":
        mac.on_sleep = lambda: setattr(mac, "foreign", True)
    elif kind == "launchd":
        def again():
            if mac.job is None and not any(map(mac.alive, mac.groups)):
                mac._spawn(mac.qwen)
        mac.on_sleep = again
    else:
        mac.on_sleep = lambda: mac.unreadable.add(kind)


@pytest.mark.parametrize("kind, code", [
    ("pressure", "llm_release_timeout"), ("headroom", "llm_release_timeout"), ("swap", "llm_release_timeout"),
    ("children", "llm_release_timeout"), ("launchd", "llm_release_timeout"), ("foreign", "llm_service_unmanaged"),
    ("sysctl", "llm_release_unverified")])
def test_nothing_is_loaded_until_the_last_model_is_gone(mac, kind, code):
    record = begin(mac, "Q", "b")
    if kind in ("pressure", "headroom"):
        mac.exit_delay = 0
        mac.on_sleep = lambda: _hold(mac, kind)
    else:
        _hold(mac, kind)
    began = mac.now
    assert reason(moves.advance, record, 0) == code
    assert mac.now - began >= moves.RELEASE_WAIT_S
    assert "b" not in mac.starts() and held(mac)
    assert mac.record()["reason"] == code


def test_a_slow_release_is_waited_for(mac):
    record = begin(mac, "Q", "b")
    mac.exit_delay = 200
    assert moves.advance(record, 0)["release_seconds"] >= 200
    mac.assert_one_at_a_time()


@pytest.mark.parametrize("changed", ["target", "plist", "origin", "qwen"])
def test_files_changed_while_waiting_are_not_launched(mac, changed):
    record = begin(mac, "a", "b")
    if changed in ("origin", "qwen"):
        moves.advance(record, 0)
    previous = mac.starts()

    def change_after_stop():
        if mac.job is None:
            mac.on_sleep = lambda: None
            if changed == "plist":
                (mac.root / "runs/run-1/0.plist").write_bytes(mac.qwen.read_bytes())
            else:
                name = {"target": "b.strata", "origin": "a.strata", "qwen": "qwen.gguf"}[changed]
                mac.file(name, "synthetic replacement while waiting")

    mac.on_sleep = change_after_stop
    if changed == "origin":
        assert reason(moves.restore, record) == "llm_origin_changed"
    elif changed == "qwen":
        assert reason(moves.recover, **HUMAN) == "llm_entity_changed"
    else:
        assert reason(moves.advance, record, 0) == "llm_entity_changed"
    assert mac.loaded is None and mac.starts() == previous and held(mac)


def test_swap_that_stays_high_does_not_lock_the_original_out(mac):
    record = begin(mac, "Q", "b")
    moves.advance(record, 0)
    mac.swap += 2 * GIB                         # grew while measuring and never shrinks again
    mac.pressure = 2
    moves.restore(record)
    back(mac, "Q")


def test_a_step_compares_with_the_moment_before_its_own_stop(mac):
    record = begin(mac, "Q", "a", "b")
    moves.advance(record, 0)
    mac.swap += 2 * GIB
    moves.advance(record, 1)
    assert mac.loaded == "b"

    def grow():
        mac.swap = max(mac.swap, 3 * GIB)
    mac.on_sleep = grow
    moves.restore(record)
    back(mac, "Q")


def test_swap_growth_during_a_step_holds_the_next_model_but_not_the_way_back(mac):
    record = begin(mac, "Q", "b")
    mac.on_sleep = lambda: setattr(mac, "swap", GIB)
    assert reason(moves.advance, record, 0) == "llm_release_timeout"
    moves.restore(record)
    assert mac.starts() == ["Q"]
    back(mac, "Q")


@pytest.mark.parametrize("saves", range(1, 5))
def test_a_full_disk_leads_back_to_the_original(mac, saves):
    record = begin(mac, "Q", "b")
    mac.fail_save = saves
    assert reason(moves.advance, record, 0) == "llm_record_invalid"
    moves.restore(record)                       # still full
    mac.assert_one_at_a_time()
    back(mac, "Q")


@pytest.mark.parametrize("call", ["restore", "recover"])
def test_a_disk_that_fills_while_measuring_leads_back_to_the_original(mac, call):
    record = begin(mac, "Q", "b")
    moves.advance(record, 0)
    mac.full = True
    moves.restore(record) if call == "restore" else moves.recover()
    mac.assert_one_at_a_time()
    back(mac, "Q")


def test_a_full_disk_stops_nothing_that_no_record_names(mac):
    """Qwen came up at a login. Killed right after its unload, recovery would not know of it any more."""
    begin(mac, "a", "b")
    mac.login()
    mac.events.clear()
    mac.full = True
    assert reason(moves.recover) == "llm_record_invalid"
    assert mac.events == [] and mac.loaded == "Q" and held(mac)
    mac.full = False
    moves.recover()
    back(mac, "a")


def test_resuming_on_qwen_with_a_full_disk_waits_only_for_its_receipt(mac):
    moves.advance(begin(mac, "a", "b"), 0)
    mac.full = True
    assert reason(moves.recover, **HUMAN) == "llm_record_invalid"
    assert mac.loaded == "Q" and held(mac)
    mac.full = False
    moves.recover(**HUMAN)
    mac.assert_one_at_a_time()
    back(mac, "Q")


def test_a_model_that_never_gets_ready_leads_back(mac):
    record = begin(mac, "Q", "b")
    mac.never_ready.add("Imaginary-B")
    assert reason(moves.advance, record, 0) == "llm_start_failed"
    moves.restore(record)
    assert mac.starts() == ["b", "Q"]
    back(mac, "Q")


# ---- the way back ----

def test_children_that_outlive_the_server_count_as_loaded(mac):
    record = begin(mac, "Q", "b")
    moves.advance(record, 0)
    group = mac.job[2]
    mac.crash(children=True)
    assert reason(moves.restore, record) == "llm_release_timeout"
    assert mac.starts() == ["b"] and held(mac)
    group.ends = mac.now
    moves.recover()
    back(mac, "Q")


@pytest.mark.parametrize("options, returns", [({}, "a"), (HUMAN, "Q")])
def test_children_of_a_server_that_ends_right_after_it_answered_count_as_loaded(mac, monkeypatch, options, returns):
    record, serving = begin(mac, "a", "b"), sw.serving
    left = []

    def ends_after_the_answer(*args):
        answered = serving(*args)
        if answered:
            left.append(mac.job[2])
            mac.crash(children=True)
        return answered
    with monkeypatch.context() as patch:
        patch.setattr(sw, "serving", ends_after_the_answer)
        assert reason(moves.advance, record, 0) == "llm_start_failed"
    process, = left
    assert mac.record()["group"] == {"pgid": process.pid, "started": process.started}
    for _ in range(2):
        assert reason(moves.recover, **options) == "llm_release_timeout"
    assert mac.starts() == ["b"] and held(mac)
    process.ends = mac.now
    moves.recover(**options)
    assert mac.starts() == ["b", returns]
    back(mac, returns)


@pytest.mark.parametrize("action", ["restore", "human", "advance"])
def test_an_automatic_restart_during_the_probe_must_answer_for_itself(mac, monkeypatch, action):
    record = begin(mac, "Q", "b")
    serving, answers = sw.serving, []

    def restart(*args):
        answered = serving(*args)
        if answered:
            answers.append(mac.job[2].pid)
            if len(answers) == 1:
                plist = mac.job[1]
                mac.crash()
                mac._spawn(plist)
        return answered

    monkeypatch.setattr(sw, "serving", restart)
    if action == "restore":
        moves.restore(record)
    elif action == "human":
        moves.recover(**HUMAN)
    else:
        moves.advance(record, 0)
    assert len(answers) == 2 and answers[0] != answers[1] == mac.listener().pid
    if action == "advance":
        assert mac.record()["group"]["pgid"] == answers[1]
        moves.restore(record)
    back(mac, "Q")


def test_recovery_keeps_the_record_if_the_replacement_does_not_answer(mac, monkeypatch):
    record, serving = begin(mac, "Q", "b"), sw.serving

    def crash(*args):
        answered = serving(*args)
        if answered:
            mac.crash()
            mac.never_ready.add("Q")
            mac._spawn(mac.qwen)
        return answered

    monkeypatch.setattr(sw, "serving", crash)
    assert reason(moves.restore, record) == "llm_start_failed"
    assert held(mac)


def _killed_right_after_the_start(record, monkeypatch):
    """The run ends as soon as launchd started the next model, so the record has no group to wait for."""
    load = sw.load

    def killed(path):
        load(path)
        raise Killed
    with monkeypatch.context() as patch:
        patch.setattr(sw, "load", killed)
        with pytest.raises(Killed):
            moves.advance(record, 0)


@pytest.mark.parametrize("options, returns", [({}, "a"), (HUMAN, "Q")])
@pytest.mark.parametrize("children", [True, False])
def test_children_of_a_start_that_was_never_noted_count_as_loaded(mac, monkeypatch, options, returns, children):
    _killed_right_after_the_start(begin(mac, "a", "b"), monkeypatch)
    assert mac.record()["phase"] == "starting" and mac.record()["group"] is None
    left = mac.job[2]
    mac.crash(children=children)
    if children:
        assert reason(moves.recover, **options) == "llm_release_timeout"
        assert reason(moves.recover, **options) == "llm_release_timeout"        # it is not forgotten either
        assert mac.starts() == ["b"] and held(mac)
        left.ends = mac.now
    moves.recover(**options)
    assert mac.starts() == ["b", returns]
    back(mac, returns)


@pytest.mark.parametrize("damaged", [False, True])
@pytest.mark.parametrize("options, returns", [({}, "a"), (HUMAN, "Q")])
@pytest.mark.parametrize("noted", [False, True])
def test_children_of_a_qwen_whose_resuming_was_interrupted_count_as_loaded(
        mac, monkeypatch, noted, options, returns, damaged):
    """The record names the model from before; what resuming started is noted beside it and also waited for."""
    if damaged and not options:
        return                                      # only a person can go on without a usable record
    moves.advance(begin(mac, "a", "b"), 0)
    if damaged:
        (mac.root / "restore.json").write_text("not json")
    before = (mac.root / "restore.json").read_text()
    load = sw.load

    def killed(path):
        load(path)
        raise Killed
    with monkeypatch.context() as patch:
        if noted:
            patch.setattr(sw, "serving", lambda *_args: (_ for _ in ()).throw(Killed()) if mac.loaded == "Q" else False)
        else:
            patch.setattr(sw, "load", killed)
        with pytest.raises(Killed):
            moves.recover(**HUMAN)
    assert mac.starts() == ["b", "Q"] and (mac.root / "restore.json").read_text() == before
    left = mac.job[2]
    mac.crash(children=True)
    for _ in range(2):
        assert reason(moves.recover, **options) == "llm_release_timeout"
    assert mac.starts() == ["b", "Q"] and held(mac)
    left.ends = mac.now
    moves.recover(**options)
    assert mac.starts() == ["b", "Q", returns] and not (mac.root / "restore.started.json").exists()
    if damaged:
        (mac.root / "runs/run-1/0.plist").unlink()  # only the record named the run, so this stays
    back(mac, returns)


def test_a_full_disk_does_not_keep_a_qwen_that_only_the_note_beside_the_record_names(mac, monkeypatch):
    moves.advance(begin(mac, "a", "b"), 0)
    with monkeypatch.context() as patch:
        patch.setattr(moves, "_confirm", lambda *_args: (_ for _ in ()).throw(Killed()))
        with pytest.raises(Killed):
            moves.recover(**HUMAN)
    assert mac.loaded == "Q" and (mac.root / "restore.started.json").exists()
    mac.full = True
    moves.recover()
    assert mac.starts() == ["b", "Q", "a"]
    mac.assert_one_at_a_time()
    back(mac, "a")


def test_a_return_after_qwen_replaced_an_original_nothing_had_stopped(mac, monkeypatch):
    """The run ended before its first stop, resuming on Qwen after its own: the original is loaded again."""
    record = begin(mac, "a", "b")
    record["phase"] = "reserved"
    (mac.root / "restore.json").write_text(json.dumps(record))
    with monkeypatch.context() as patch:
        patch.setattr(sw, "load", lambda _path: (_ for _ in ()).throw(Killed()))
        with pytest.raises(Killed):
            moves.recover(**HUMAN)
    moves.recover()
    assert mac.starts() == ["a"]
    back(mac, "a")


@pytest.mark.parametrize("leader", [True, False])
@pytest.mark.parametrize("killed", [True, False])
def test_a_server_of_another_program_does_not_hold_the_next_model(mac, monkeypatch, leader, killed):
    """The same executable on another port, also as the rest of a shell pipeline whose first command ended."""
    record = begin(mac, "a", "b")
    mac.reuse(9000)
    mac.groups[9000].argv = [mac.engine, "serve", "--port", "9999"]
    mac.groups[9000].leader = leader
    if killed:
        _killed_right_after_the_start(record, monkeypatch)
        mac.crash()
    else:
        moves.advance(record, 0)
    moves.recover()
    assert mac.starts() == ["b", "a"] and mac.alive(9000)
    back(mac, "a")


def test_a_reused_process_number_is_not_the_old_server(mac):
    record = begin(mac, "Q", "b")
    moves.advance(record, 0)
    number = mac.job[2].pid
    mac.crash()
    mac.reuse(number)
    moves.recover()
    assert mac.alive(number)
    back(mac, "Q")


@pytest.mark.parametrize("original", ["Q", "a"])
def test_a_registration_without_a_process_is_replaced(mac, original):
    record = begin(mac, original, "b")
    mac.crash()
    moves.restore(record)
    assert mac.starts() == [original]
    back(mac, original)


def test_an_original_that_is_not_ready_is_never_ended(mac):
    begin(mac, "Q", "b")
    mac.never_ready.add("Q")
    assert reason(moves.recover) == "llm_start_failed"
    assert mac.events == [] and mac.loaded == "Q" and held(mac)
    mac.never_ready.clear()
    moves.recover()
    back(mac, "Q")


def test_a_busy_qwen_after_a_login_is_not_interrupted(mac):
    begin(mac, "a", "b")
    mac.login()
    mac.events.clear()
    mac.busy = True
    assert reason(moves.recover) == "llm_requests_active"
    assert mac.events == [] and held(mac)
    mac.busy = False
    moves.recover()
    assert mac.starts() == ["a"]
    back(mac, "a")


def test_an_evaluation_request_nobody_reads_does_not_block_the_way_back(mac):
    record = begin(mac, "Q", "b")
    moves.advance(record, 0)
    mac.busy = True

    def finish():                               # Qwen, once loaded, is idle
        mac.busy = mac.loaded == "b"
    mac.on_sleep = finish
    moves.restore(record)
    back(mac, "Q")


def test_an_unknown_job_is_left_alone(mac):
    begin(mac, "Q", "b")
    mac.job[1] = mac.home / "foreign.plist"
    mac.job[1].write_bytes(mac.qwen.read_bytes())
    assert reason(moves.recover) == "llm_service_unmanaged"
    assert mac.events == [] and mac.record() is not None


@pytest.mark.parametrize("hashed, change, code", [
    (True, "same", None), (False, "same", "llm_entity_unverified"), (True, "other", "llm_origin_changed"),
    (True, "gone", "llm_entity_unverified"), (False, "none", None), (True, "plist", "llm_origin_changed")])
def test_files_of_the_original_that_were_put_back(tmp_path, monkeypatch, hashed, change, code):
    mac = FakeMac(tmp_path / "mac", monkeypatch, hashed=hashed)
    record = begin(mac, "Q", "a")
    moves.advance(record, 0)
    weights = mac.models / "qwen.gguf"
    if change in ("same", "other"):
        body = weights.read_text()
        weights.unlink()
        weights.write_text(body if change == "same" else body[::-1])
    elif change == "gone":
        weights.unlink()
    elif change == "plist":
        mac.write_qwen(ThrottleInterval=1)
    mac.events.clear()
    if code is None:
        moves.recover()
        back(mac, "Q")
    else:
        assert reason(moves.recover) == code
        assert mac.events == [] and held(mac)


@pytest.mark.parametrize("original, name", [("Q", "qwen.gguf"), ("a", "a.strata")])
def test_an_original_whose_files_were_put_back_while_it_ran_is_loaded_again(mac, original, name):
    begin(mac, original, "b")
    mac.put_back(mac.models / name)
    mac.busy = True
    assert reason(moves.recover) == "llm_requests_active"
    assert mac.events == [] and held(mac)
    mac.busy = False
    moves.recover()
    assert mac.starts() == [original]
    mac.assert_one_at_a_time()
    back(mac, original)


def test_recovery_needs_neither_the_profile_nor_the_permission(mac):
    record = begin(mac, "a", "b")
    moves.advance(record, 0)
    (mac.root / "profile.json").write_text("not json")
    moves.recover()
    assert mac.loaded == "a" and mac.record() is None
    mac.save()
    back(mac, "a")


# ---- the record ----

@pytest.mark.parametrize("change", [
    "text", "version", "label", "plist", "group", "missing", "link", "wrong_slot", "wrong_job", "files", "phase",
])
def test_a_damaged_record_loads_nothing(mac, change):
    begin(mac, "Q", "b")
    path, record = mac.root / "restore.json", mac.record()
    if change == "version":
        record["version"] = 3
    elif change == "label":
        record["label"] = "com.example.other"
    elif change == "plist":
        record["entities"][0]["plist"] = "/tmp/elsewhere.plist"
    elif change == "group":
        record["group"] = {"pgid": -1, "started": 1}
    elif change == "missing":
        del record["origin"]
    elif change == "wrong_slot":
        record["origin"]["slot"] = "inkling"
    elif change == "wrong_job":
        record["origin"]["entity"]["plist"] = str(mac.root / "inkling.plist")
    elif change == "files":
        record["origin"]["entity"]["item"]["files"][0] = []
    elif change == "phase":
        record["phase"] = "unknown"
    path.unlink()
    if change == "link":
        path.symlink_to(mac.home / "gone")
    else:
        path.write_text("not json" if change == "text" else json.dumps(record))
    assert reason(moves.recover) == "llm_record_invalid"
    assert mac.events == []
    moves.recover(**HUMAN)                      # the way out that does not need the record
    assert not os.path.lexists(path) and mac.loaded == sw.verified_backend() == "Q" and mac.events == []


def test_a_record_that_says_no_stop_despite_a_switch_does_not_clear_the_hold(mac):
    moves.advance(begin(mac, "a", "b"), 0)
    record = mac.record()
    record["phase"] = "reserved"
    (mac.root / "restore.json").write_text(json.dumps(record))
    assert reason(moves.recover) == "llm_record_invalid"
    assert mac.loaded == "b" and held(mac)


def test_an_earlier_version_cannot_act_on_the_record(mac):
    begin(mac, "Q", "b")
    path = mac.root / "restore.json"
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(KeyError):               # the first thing the earlier restore() reads
        json.loads(path.read_text())["original"]


@pytest.mark.parametrize("original", ["qwen", "inkling"])
@pytest.mark.parametrize("state", ["other", "original", "none", "stopped"])
def test_a_record_of_an_earlier_version_is_finished(mac, original, state):
    """It changed the saved selection and inkling.plist as it went, and left ``pending`` in between."""
    keys = {"qwen": "Q", "inkling": "a"}
    other = {"qwen": "inkling", "inkling": "qwen"}[original]
    mac.run_original("a")
    if keys[original if state == "original" else other] == "Q":
        mac.job, mac.groups = None, {}
        mac.run_original("q")
        (mac.root / "active").unlink()
    if state in ("none", "stopped"):
        mac.crash()
        (mac.root / "pending").touch()
        if state == "none":
            mac.job = None
    model = {"qwen": "Q", "inkling": "Model-A"}[original]
    (mac.root / "restore.json").write_text(json.dumps({"original": original, "model": model}))
    if state == "stopped":
        job, mac.foreign = list(mac.job), True      # an occupied port keeps even a dead registration
        assert reason(moves.recover) == "llm_service_unmanaged"
        assert mac.job == job and mac.record() is not None
        mac.foreign = False
    moves.recover()
    assert mac.starts() == ([] if state == "original" else [keys[original]])
    assert not (mac.root / "pending").exists()
    back(mac, keys[original])


@pytest.mark.parametrize("text", [json.dumps({"original": "qwen", "model": "Q"}), "not json"])
def test_a_stop_without_a_usable_record_is_still_waited_for(mac, text):
    """Only ``retiring`` names the group then: its children count, a later program of that number does not."""
    mac.run_original("q")
    mac.exit_delay = 10**6
    number = sw.unload(sw.current())
    (mac.root / "restore.json").write_text(text)
    mac.events.clear()
    call = HUMAN if text == "not json" else {}
    assert reason(moves.recover, **call) == "llm_release_timeout"
    assert mac.starts() == [] and (mac.root / "restore.json").exists()
    mac.groups[number].ends = mac.now
    mac.reuse(number)
    moves.recover(**call)
    assert mac.starts() == ["Q"] and mac.alive(number)
    back(mac, "Q")


def test_an_empty_note_of_an_earlier_version_does_not_block_recovery(mac):
    mac.run_original("q")
    mac.crash()
    (mac.root / "retiring").write_text("")
    (mac.root / "restore.json").write_text(json.dumps({"original": "qwen", "model": "Q"}))
    moves.recover()
    assert mac.starts() == ["Q"]
    back(mac, "Q")


# ---- resuming on Qwen instead ----

@pytest.mark.parametrize("again", [HUMAN, {}])
def test_a_stop_interrupted_after_a_login_is_not_forgotten(tmp_path, again):
    """The record names the model from before the login; the one being stopped is another, and slow to end."""
    for kill_at in itertools.count(1):
        with pytest.MonkeyPatch.context() as patch:
            mac = FakeMac(tmp_path / str(kill_at), patch)
            moves.advance(begin(mac, "a", "b"), 0)
            mac.login()
            mac.exit_delay = 60
            mac.never_ready.add("Q")
            mac.on_sleep = lambda mac=mac: mac.job is None and mac.never_ready.clear()
            mac.points, mac.kill_at = 0, kill_at
            try:
                moves.recover(**HUMAN)
                break
            except Killed:
                assert mac.record() is not None
            mac.kill_at = None
            mac.never_ready.clear()
            moves.recover(**again)
            mac.assert_one_at_a_time()
            back(mac, "a" if not again else "Q")
    assert kill_at > 6


@pytest.mark.parametrize("state", ["evaluated", "original", "login", "none", "not ready"])
def test_a_person_can_resume_on_qwen(mac, state):
    record = begin(mac, "a", "b")
    if state != "original":
        moves.advance(record, 0)
    if state == "login":
        mac.login()
    elif state == "none":
        mac.crash()
        mac.job = None
    elif state == "not ready":
        mac.never_ready.add("Imaginary-B")
    (mac.models / "a.strata").unlink()
    assert reason(moves.recover) == "llm_entity_unverified"
    mac.events.clear()
    assert "Qwen で再開しました" in moves.recover(**HUMAN)
    assert mac.starts() == ([] if state == "login" else ["Q"])
    mac.assert_one_at_a_time()
    assert not (mac.root / "active").exists()
    back(mac, "Q")
    kept, = (mac.root / "abandoned").iterdir()
    receipt = json.loads(kept.read_text())
    assert (receipt["confirmed_by"], receipt["reason"]) == ("human", "合成の理由")
    assert json.loads(receipt["record"])["run"] == "run-1" and kept.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("local, told", [
    ({"model": "Q"}, False), ({"model": "Other-Qwen"}, True), ({}, True),
    ({"model": "Other-Qwen", "url": "http://127.0.0.1:9999/v1/chat/completions"}, False)])
def test_resuming_on_another_qwen_than_the_settings_name_says_so(mac, local, told):
    """Ordinary requests name the model of config.json and would be refused without a word about why."""
    config = mac.data.parent / "config.json"
    config.write_text(json.dumps({"local_llm": local}))
    before = config.read_bytes()
    moves.advance(begin(mac, "a", "b"), 0)
    assert ("通常のAI処理はまだ再開しません" in moves.recover(**HUMAN)) is told
    assert config.read_bytes() == before
    back(mac, "Q")


def test_resuming_on_qwen_finishes_after_a_kill_at_any_moment(tmp_path):
    for kill_at in itertools.count(1):
        with pytest.MonkeyPatch.context() as patch:
            mac = FakeMac(tmp_path / str(kill_at), patch)
            moves.advance(begin(mac, "a", "b"), 0)
            publish = sw.publish

            def published(*args, mac=mac, publish=publish):
                mac.point("before the selection")
                publish(*args)
                mac.point("after the selection")
            patch.setattr(sw, "publish", published)
            mac.points, mac.kill_at = 0, kill_at
            try:
                moves.recover(**HUMAN)
                break
            except Killed:
                assert mac.record() is not None
            mac.kill_at = None
            moves.recover(**HUMAN)
            mac.assert_one_at_a_time()
            assert mac.starts()[-1] == "Q"
            back(mac, "Q")
    assert kill_at > 6


@pytest.mark.parametrize("trouble", ["weights", "plist", "label"])
def test_a_damaged_qwen_is_not_started_and_nothing_is_stopped(mac, trouble):
    record = begin(mac, "a", "b")
    moves.advance(record, 0)
    mac.events.clear()
    if trouble == "weights":
        (mac.models / "qwen.gguf").unlink()
    elif trouble == "plist":
        mac.qwen.write_bytes(b"not a plist")
    else:
        mac.write_qwen(Label="com.example.other")
    assert reason(moves.recover, **HUMAN) in ("llm_entity_unverified", "llm_entity_changed")
    assert mac.events == [] and held(mac)


@pytest.mark.parametrize("options", [
    ["--use-qwen"], ["--use-qwen", "--confirm-human"], ["--use-qwen", "--reason", "x"], ["--confirm-human"],
    ["--use-qwen", "--confirm-human", "--reason", " "]])
def test_resuming_on_qwen_needs_a_person_and_a_reason(mac, monkeypatch, options):
    begin(mac, "a", "b")
    monkeypatch.setattr(sys, "argv", ["llm_switch.py", "recover", *options])
    with pytest.raises(SystemExit) as stopped:
        sw.main()
    assert stopped.value.code == 2 and mac.events == [] and mac.record() is not None


def test_the_command_line_recovers_beside_a_running_ocr_turn(mac, monkeypatch, capsys):
    record = begin(mac, "a", "b")
    moves.advance(record, 0)
    job = acquire_run_lock(str(mac.data / "attachment_ocr_job.lock"))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "argv", ["llm_switch.py", "recover"])
    try:
        sw.main()
        sw.main()
    finally:
        os.close(job)
    assert "元のモデルに復旧しました" in capsys.readouterr().out
    back(mac, "a")


def test_every_reason_is_registered_and_has_a_text():
    assert set(moves.MESSAGES) == error_codes.LLM_TRANSITION_CODES


def test_the_job_label_is_the_managed_one(mac):
    record = begin(mac, "Q", "b")
    assert {record["label"], moves.loaded(record).label} == {LABEL}
