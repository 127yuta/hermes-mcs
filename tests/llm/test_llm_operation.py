"""One model comparison, model switch or update at a time, across processes. Synthetic folders only."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

import error_codes
import extract_llm
import extract_llm_errors
import extract_llm_provider
import extract_llm_runner
import llm_operation
import llm_switch as sw
import llm_transition
import mcs_util
import runtime_entry
import update_journal
from extract_testkit import _ledger, _message
from fake_launchd import FakeMac
from release_apply_checks import ReleaseApplyError, _verify_inherited_lock

REPO = Path(__file__).resolve().parents[2]


def _script(name):
    spec = importlib.util.spec_from_file_location(name + "_under_test", REPO / f"scripts/evaluation/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench, ordinary = _script("compare_local_backends"), _script("local_backend_requests")

# One contender: waits for the starting signal, tries, tells the outcome and keeps what it won until released.
CONTENDER = r'''
import contextlib, importlib.util, sys
from pathlib import Path
repo, role = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, str(repo / "mcs"))
import _mcs_path
import llm_operation, llm_switch as sw
spec = importlib.util.spec_from_file_location("compare", repo / "scripts/evaluation/compare_local_backends.py")
bench = importlib.util.module_from_spec(spec); spec.loader.exec_module(bench)

def tell(text):
    print(text, flush=True)

def won(*_args):
    tell("won"); sys.stdin.readline()

tell("ready"); sys.stdin.readline()
try:
    if role == "comparison":
        with bench.exclusive(sw):
            won()
    elif role == "loading":             # the moment a comparison changes the model
        with bench.exclusive(sw), sw.guard(sw.ROOT / "lock"):
            won()
    elif role == "request":
        with sw.wire(sw.ENDPOINT, {"model": "Q"}):
            won()
    elif role in ("qwen", "inkling"):
        sw.switch, sw.read_profile = won, lambda: {}
        with sw.operation(sw.ROOT):
            sw.change_model(role)
    else:
        fd = llm_operation.hold_for_update(wait_s=0.3)
        won()
except llm_operation.OperationRefused as refusal:
    tell(refusal.code); sys.stdin.readline()
except sw.SwitchBusy as busy:
    tell(str(busy)); sys.stdin.readline()
'''


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A host that opted into the model switch, with its home at tmp_path."""
    root = tmp_path / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    home = tmp_path / ".mcs"
    (home / "data").mkdir(parents=True)
    monkeypatch.setattr(llm_operation, "ROOT", root)
    monkeypatch.setattr(sw, "ROOT", root)
    monkeypatch.setattr(mcs_util, "HOME", str(home))
    monkeypatch.setattr(runtime_entry, "control_root", lambda _home=None: tmp_path / "no-control-root")
    return root


@pytest.fixture
def contender(host, tmp_path):
    started = []

    def start(role):
        child = subprocess.Popen([sys.executable, "-c", CONTENDER, str(REPO), role], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True,
                                 env={"HOME": str(tmp_path), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"})
        started.append(child)
        assert child.stdout.readline() == "ready\n"
        return child
    yield start
    for child in started:
        child.stdin.close()
        child.wait(timeout=20)
        child.stdout.close()


def _signal(child):
    child.stdin.write("go\n")
    child.stdin.flush()


def _verdict(child):
    return child.stdout.readline().strip()


@pytest.mark.parametrize("other", ["comparison", "qwen", "inkling", "update"])
def test_only_one_of_two_simultaneous_starts_wins(contender, other):
    pair = [contender("comparison"), contender(other)]
    for child in pair:
        _signal(child)
    # The winner keeps the lock until both answers are in, so the loser never merely came second.
    assert sorted(map(_verdict, pair)) == ["llm_operation_busy", "won"]


def test_a_request_and_a_model_change_never_run_together(contender):
    pair = [contender("loading"), contender("request")]
    for child in pair:
        _signal(child)
    assert sorted(map(_verdict, pair)) == ["backend busy", "won"]


@pytest.mark.parametrize("first, second", [
    ("comparison", "comparison"), ("comparison", "qwen"), ("qwen", "comparison"), ("comparison", "inkling"),
    ("inkling", "comparison"), ("comparison", "update"), ("update", "comparison"), ("update", "inkling"),
    ("inkling", "update")])
def test_whoever_holds_it_keeps_the_other_out_and_hands_it_on(contender, first, second):
    holder, refused = contender(first), contender(second)
    _signal(holder)
    assert _verdict(holder) == "won"
    _signal(refused)
    assert _verdict(refused) == "llm_operation_busy"
    _signal(holder)
    assert holder.wait(timeout=20) == 0
    late = contender(second)
    _signal(late)
    assert _verdict(late) == "won"


def test_a_killed_holder_leaves_no_lock(contender, host):
    holder = contender("comparison")
    _signal(holder)
    assert _verdict(holder) == "won"
    holder.kill()
    holder.wait(timeout=20)
    os.close(llm_operation.hold())


def test_a_child_with_the_descriptor_keeps_the_lock_after_its_parent(host):
    """install.sh runs on in its own session when the updater above it is killed."""
    fd = llm_operation.hold_for_update()
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE, pass_fds=(fd,))
    os.close(fd)
    try:
        with pytest.raises(llm_operation.OperationRefused, match="llm_operation_busy"):
            llm_operation.hold()
    finally:
        child.stdin.close()
        child.wait(timeout=20)
    os.close(llm_operation.hold())


def test_a_lock_file_an_earlier_version_made_readable_passes_the_child_check(host):
    path = host / "operation"
    path.touch()
    path.chmod(0o644)
    fd = llm_operation.hold_for_update()
    try:
        _verify_inherited_lock(fd, path)
        assert path.stat().st_mode & 0o777 == 0o600
    finally:
        os.close(fd)
    with path.open("wb") as unlocked, pytest.raises(ReleaseApplyError):
        _verify_inherited_lock(unlocked.fileno(), path)


def test_a_refused_start_leaves_the_lock_file_as_it_was(host):
    path = host / "operation"
    path.touch()
    path.chmod(0o644)
    with path.open("ab") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with pytest.raises(llm_operation.OperationRefused):
            llm_operation.hold()
    assert path.stat().st_mode & 0o777 == 0o644 and path.read_bytes() == b""


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "directory", "owner", "root_link"])
def test_a_lock_file_that_is_not_ours_alone_is_refused(host, monkeypatch, kind):
    path, elsewhere = host / "operation", host.parent / "elsewhere"
    if kind == "root_link":
        monkeypatch.setattr(llm_operation, "ROOT", host.parent / "broken")
        (host.parent / "broken").symlink_to(host.parent / "gone")
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "directory":
        path.mkdir()
    elif kind == "owner":
        monkeypatch.setattr(llm_operation.os, "getuid", lambda: -1)
    else:
        elsewhere.write_text("synthetic")
        path.symlink_to(elsewhere) if kind == "symlink" else os.link(elsewhere, path)
    before = len(os.listdir("/dev/fd"))
    with pytest.raises(llm_operation.OperationRefused, match="llm_operation_unverifiable"):
        llm_operation.hold()
    assert len(os.listdir("/dev/fd")) == before
    assert not elsewhere.exists() or elsewhere.read_text() == "synthetic"


@pytest.mark.parametrize("kind", ["link", "shared"])
def test_a_model_directory_must_be_local_and_owned_before_lock_creation(host, kind):
    if kind == "link":
        host.rename(host.parent / "other")
        host.symlink_to(host.parent / "other")
    else:
        host.chmod(0o770)
    assert llm_operation.update_refusal() == "llm_operation_unverifiable"
    assert not (host / "operation").exists()


def test_an_error_between_opening_and_locking_closes_the_file(host, monkeypatch):
    def interrupted(*_args):
        raise KeyboardInterrupt
    before = len(os.listdir("/dev/fd"))
    with monkeypatch.context() as patched, pytest.raises(KeyboardInterrupt):
        patched.setattr(llm_operation.fcntl, "flock", interrupted)
        llm_operation.hold()
    assert len(os.listdir("/dev/fd")) == before
    os.close(llm_operation.hold())


def test_a_host_without_the_model_switch_takes_and_creates_nothing(tmp_path, monkeypatch):
    absent = tmp_path / ".mcs-llm-switch"
    monkeypatch.setattr(llm_operation, "ROOT", absent)
    assert llm_operation.hold() is None and llm_operation.hold_for_update() is None
    assert llm_operation.update_refusal() is None
    with llm_operation.operation() as fd:
        assert fd is None
    assert not absent.exists()


@pytest.mark.parametrize("name, code", [("restore.json", "llm_recovery_required"), ("pending", "llm_switch_incomplete")])
@pytest.mark.parametrize("content", ['{"version": 2}', '{"original": "qwen", "model": "Q"}', "not json", None])
def test_an_unfinished_model_operation_keeps_updates_and_comparisons_out(host, name, code, content):
    record = host / name
    record.symlink_to(host / "gone") if content is None else record.write_text(content)
    assert llm_operation.update_refusal() == code
    with pytest.raises(llm_operation.OperationRefused, match=code):
        llm_operation.hold_for_update()
    with pytest.raises(llm_operation.OperationRefused, match=code), bench.exclusive(sw):
        pytest.fail("a new comparison must not start")
    # The refusals let go again, and the way out stays open.
    with bench.exclusive(sw, recovering=True):
        pass
    assert os.path.lexists(record)


@pytest.mark.parametrize("trouble", ["applying", "stages", "marker", "corrupt", "restore", "UNKNOWN", "STARTED", "unreadable"])
def test_an_unsettled_update_keeps_comparisons_out_but_not_the_way_back(host, monkeypatch, trouble):
    data = Path(mcs_util.HOME) / "data"
    state = update_journal.default_state()
    if trouble == "applying":
        state["applying"] = {"tag": "v9.9.9"}
    elif trouble == "stages":
        state["stages"] = [{"stage": "local_checks", "at": 1.0}]
    elif trouble == "restore":
        state["restore_consent"] = {}
    if trouble == "corrupt":
        (data / "update_state.json").write_text("not json")
    else:
        update_journal.save_state(data / "update_state.json", state)
    if trouble == "marker":
        (data / "update_in_progress.marker").touch()
    elif trouble in ("UNKNOWN", "STARTED"):
        monkeypatch.setattr(runtime_entry, "active_release_phase", lambda _home: trouble)
    elif trouble == "unreadable":
        def unreadable(_home):
            raise runtime_entry.RuntimeEntryError()
        monkeypatch.setattr(runtime_entry, "active_release_phase", unreadable)
    code = "llm_operation_unverifiable" if trouble == "unreadable" else "llm_update_pending"
    monkeypatch.setattr(sw, "read_profile", dict)
    switched = []
    monkeypatch.setattr(sw, "switch", lambda target, _profile: switched.append(target))
    with pytest.raises(llm_operation.OperationRefused, match=code), bench.exclusive(sw):
        pytest.fail("a new comparison must not start")
    with pytest.raises(llm_operation.OperationRefused, match=code):
        sw.change_model("inkling")
    assert switched == []
    sw.change_model("qwen")
    with bench.exclusive(sw, recovering=True):
        pass
    assert switched == ["qwen"]


@pytest.mark.parametrize("phase", [None, "STAGED", "PREPARING", "PREPARED"])
def test_a_release_that_only_prepares_changes_nothing_here(host, monkeypatch, phase):
    monkeypatch.setattr(runtime_entry, "active_release_phase", lambda _home: phase)
    llm_operation.require_no_update()


def test_the_ocr_job_and_a_comparison_exclude_each_other(host):
    from writer_lock import acquire_run_lock
    path = os.path.join(mcs_util.HOME, "data", "attachment_ocr_job.lock")
    job = acquire_run_lock(path)
    with pytest.raises(llm_operation.OperationRefused, match="llm_ocr_running"), bench.exclusive(sw):
        pytest.fail("a comparison must not start")
    os.close(job)
    with bench.exclusive(sw):
        assert acquire_run_lock(path) is None       # the job reports itself as busy and comes again
    os.close(acquire_run_lock(path))


@pytest.mark.parametrize("record", ["restore.json", "pending"])
def test_recovery_starts_beside_a_running_ocr_turn(host, tmp_path, monkeypatch, record):
    """The OCR job starts every minute for up to 15; recovery must not wait for a gap between its turns."""
    from writer_lock import acquire_run_lock
    path = os.path.join(mcs_util.HOME, "data", "attachment_ocr_job.lock")
    (host / record).write_text("{}")
    monkeypatch.setattr(sys, "argv", ["compare", "recover", str(tmp_path)])
    recovered = []

    def supervised(_sw, _directory, action, **_kwargs):
        assert acquire_run_lock(path) is None       # free at the start: no new turn begins until the model is back
        recovered.append(action)
    monkeypatch.setattr(bench, "supervised", supervised)
    job = acquire_run_lock(path)
    try:
        bench.main()
        assert acquire_run_lock(path) is None       # the running turn kept its lock
    finally:
        os.close(job)
    bench.main()
    assert recovered == ["recover"] * 2 and not (tmp_path / "refused.json").exists()
    os.close(acquire_run_lock(path))


def _answering(monkeypatch, bodies):
    """The ordinary extraction with a model that answers from memory: which of the bodies each request held."""
    sent = []

    def answer(_endpoint, _method, body, _timeout, _deadline=None):
        text = json.dumps(body, ensure_ascii=False)
        sent.append([number for number, body in enumerate(bodies, 1) if body in text])
        reply = {"message": {"content": '{"symptoms": []}'}, "finish_reason": "stop"}
        return 200, {}, json.dumps({"choices": [reply]}).encode()
    for module in (extract_llm, extract_llm_errors, extract_llm_provider):
        monkeypatch.setattr(module, "_opener_request", answer)
    for module in (extract_llm, extract_llm_provider, extract_llm_runner):
        monkeypatch.setattr(module, "_probe_format", lambda **_kwargs: "plain")
    return sent


@pytest.mark.parametrize("held_back", [False, True])
def test_held_back_messages_are_read_once_in_their_order(host, tmp_path, monkeypatch, held_back):
    """The same three messages with and without a comparison in between: none is lost, repeated or failed."""
    sent = _answering(monkeypatch, [f"合成の本文{mid}番" for mid in (1, 2, 3)])
    ledger = _ledger(tmp_path)
    try:
        ledger.ensure_patient(1)
        ledger.save_messages([_message(mid=mid, body=f"合成の本文{mid}番 カロナール服用") for mid in (1, 2, 3)])

        def drain():
            result = extract_llm.run_pending(ledger, limit=10, budget_s=900)
            return result["done"], result["deferred"], result["failed"]

        def read():
            return sorted(row["message_id"] for row in ledger.artifacts(extract_llm.KIND))
        if held_back:
            (host / "restore.json").write_text("{}")
            assert drain() == drain() == (0, 3, 0) and sent == [] and read() == []
            (host / "restore.json").unlink()
        assert drain() == (3, 0, 0) and read() == [1, 2, 3]
        assert sent == [[3], [2], [1]]              # newest first, as without a comparison
        assert drain() == (0, 0, 0) and len(sent) == 3
    finally:
        ledger.close()


def test_the_acceptance_requests_are_held_back_and_then_finished_once(host, tmp_path, monkeypatch, capsys):
    """The command of docs/development/STRATA_ACCEPTANCE.md. It opens no ledger but its own."""
    sent, folder = _answering(monkeypatch, ordinary.POSTS), tmp_path / "requests"

    def command(path):
        monkeypatch.setattr(sys, "argv", ["command", str(path)])
        ordinary.main()
        report = json.loads(capsys.readouterr().out)
        return tuple(report[name] for name in ("done", "deferred", "failed", "saved"))
    (host / "restore.json").write_text("{}")
    assert command(folder) == (0, 3, 0, 0) and sent == []
    (host / "restore.json").unlink()
    assert command(folder) == (3, 0, 0, 3) and sorted(sent) == [[1], [2], [3]]
    assert command(folder) == (0, 0, 0, 3) and len(sent) == 3
    (tmp_path / "other").mkdir()
    with pytest.raises(SystemExit, match="FileExistsError"):
        command(tmp_path / "other")
    assert not list((tmp_path / "other").iterdir())


@pytest.mark.parametrize("kind", ["existing", "replacement", "symlink", "hardlink", "folder_link"])
def test_the_acceptance_command_checks_its_ledger_before_opening_it(host, tmp_path, monkeypatch, kind):
    _answering(monkeypatch, ordinary.POSTS)
    folder, other = tmp_path / "requests", tmp_path / "other"
    other.write_text("synthetic")
    if kind == "existing":
        folder.mkdir(mode=0o700)
        other.rename(folder / ordinary.FILE)
    else:
        (host / "restore.json").write_text("{}")
        assert ordinary.once(folder)["deferred"] == 3
        path = folder / ordinary.FILE
        if kind == "replacement":
            other.replace(path)
        elif kind == "symlink":
            path.unlink()
            path.symlink_to(other)
        elif kind == "hardlink":
            os.link(path, tmp_path / "copy")
        else:
            (tmp_path / "link").symlink_to(folder)
            folder = tmp_path / "link"
    monkeypatch.setattr(ordinary, "Ledger", lambda _path: pytest.fail("must refuse before opening"))
    with pytest.raises(FileExistsError):
        ordinary.once(folder)


def test_the_acceptance_command_never_sends_an_unexpected_post(host, tmp_path, monkeypatch):
    _answering(monkeypatch, ordinary.POSTS)
    folder = tmp_path / "requests"
    (host / "restore.json").write_text("{}")
    assert ordinary.once(folder)["deferred"] == 3
    ledger = ordinary.Ledger(str(folder / ordinary.FILE))
    try:
        ledger.save_messages([_message(mid=4, body="別の合成投稿")])
    finally:
        ledger.close()
    monkeypatch.setattr(extract_llm, "run_pending", lambda *_a, **_kw: pytest.fail("no extraction"))
    with pytest.raises(ValueError, match="unexpected messages"):
        ordinary.once(folder)


def test_requests_wait_while_a_comparison_owns_the_model(host):
    """The permission to send for the evaluation stays with the thread that measures."""
    (host / "restore.json").write_text("{}")
    outcome = []

    def ordinary_worker():
        try:
            with sw.wire(sw.ENDPOINT, {"model": "Q"}) as body:
                outcome.append(body)
        except sw.SwitchBusy as busy:
            outcome.append(str(busy))
    token = sw.evaluation_owner.set(SimpleNamespace(model="Q", strata=False))
    try:
        with sw.wire(sw.ENDPOINT, {"model": "Q"}) as body:
            assert body == {"model": "Q"}
        worker = threading.Thread(target=ordinary_worker)
        worker.start()
        worker.join(timeout=20)
    finally:
        sw.evaluation_owner.reset(token)
    ordinary_worker()
    assert outcome == ["synthetic evaluation reserved"] * 2
    (host / "restore.json").unlink()
    ordinary_worker()
    assert outcome[-1] == {"model": "Q"}


def test_a_request_being_answered_keeps_a_comparison_from_switching(tmp_path, monkeypatch):
    mac = FakeMac(tmp_path / "mac", monkeypatch)
    mac.run_original("q")
    with sw.wire(sw.ENDPOINT, {"model": "Q"}), pytest.raises(llm_transition.TransitionRefused) as refused:
        bench.supervised(sw, tmp_path, "auto")
    assert refused.value.code == "llm_requests_active" and refused.value.untouched
    assert mac.record() is None and mac.events == []


def test_a_short_look_does_not_stop_a_waiting_comparison(host):
    looking = threading.Event()
    done = threading.Event()

    def look():
        with sw.guard(host / "lock", False):
            looking.set()
            done.wait(0.3)
    reader = threading.Thread(target=look)
    reader.start()
    assert looking.wait(20)
    with pytest.raises(sw.SwitchBusy), sw.guard(host / "lock"):
        pytest.fail("without a wait the answer is immediate")
    with sw.guard(host / "lock", wait_s=20):
        pass
    reader.join(timeout=20)


def test_the_way_back_passes_a_screen_that_only_asks(host):
    assert not llm_operation.busy()
    holder = llm_operation.hold()
    assert llm_operation.busy()
    asking = threading.Timer(0.3, os.close, [holder])
    asking.start()
    with bench.exclusive(sw, recovering=True):
        assert llm_operation.busy()
    asking.join(timeout=10)
    assert not llm_operation.busy()


@pytest.mark.parametrize("action", ["auto", "recover", "qwen"])
def test_the_comparison_command_reports_why_it_did_not_start(host, tmp_path, monkeypatch, capsys, action):
    monkeypatch.setattr(sys, "argv", ["compare", action, str(tmp_path)])
    monkeypatch.setattr(bench, "supervised", lambda *_a, **_k: pytest.fail("nothing may start"))
    monkeypatch.setattr(bench, "measure", lambda *_a: pytest.fail("nothing may start"))
    holder = llm_operation.hold()
    try:
        with pytest.raises(SystemExit) as stopped:
            bench.main()
    finally:
        os.close(holder)
    assert stopped.value.code == bench.REFUSED and "llm_operation_busy" in capsys.readouterr().err
    refused = tmp_path / "refused.json"
    assert refused.exists() is (action != "qwen")
    assert action == "qwen" or json.loads(refused.read_text()) == {"code": "llm_operation_busy"}
    assert sorted(p.name for p in host.iterdir()) == ["operation"]


def test_publishing_during_another_operation_changes_no_summary(host, tmp_path, monkeypatch, capsys):
    for key in ("qwen", "inkling"):
        (tmp_path / (key + ".json")).write_text(json.dumps({name: {} for name in bench.CORPORA}))
    monkeypatch.setattr(bench, "compare", lambda *_a: {"synthetic": True})
    monkeypatch.setattr(sys, "argv", ["compare", "compare", str(tmp_path), "--publish"])
    summary = host / "comparison.json"
    summary.write_text("before")
    holder = llm_operation.hold()
    try:
        with pytest.raises(SystemExit) as stopped:
            bench.main()
    finally:
        os.close(holder)
    shown = capsys.readouterr()
    assert stopped.value.code == bench.REFUSED and "llm_operation_busy" in shown.err and shown.out == ""
    assert summary.read_text() == "before"


def test_the_supervised_comparison_does_not_lose_against_its_own_lock(host, tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(sys, "argv", ["compare", "auto", str(tmp_path)])

    def supervised(_sw, _directory, action, **_kwargs):
        assert llm_operation.update_refusal() == "llm_operation_busy"
        called.append(action)
    monkeypatch.setattr(bench, "supervised", supervised)
    bench.main()
    assert called == ["auto"] and llm_operation.update_refusal() is None


def test_every_refusal_has_a_registered_code_and_a_text():
    assert set(llm_operation.MESSAGES) == error_codes.LLM_OPERATION_CODES
