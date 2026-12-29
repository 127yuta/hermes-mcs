"""Care-board approvals start inside their window or never, and an older version never starts them (#1309)."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import errno
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from unittest.mock import Mock, patch
import uuid

import pytest

import command_drain
import llm_operation
import mcs_requests
import mcs_update
import mcs_util
import service_management
import settings_migration_receipt
import release_auto_holds
import update_apply
import update_cli
import update_discovery
import update_execution
import update_homecare
import update_journal
import update_launch
import update_preflight
import update_reservation as reservation
from developers_testkit import every_approver_registered  # noqa: F401  (autouse)
from ledger import Ledger
from ledger_table_ddl import REQUEST_SCHEMA
from mcs_update_testkit import PollClock, _apply_env
from mcs_update_testkit import prepared_run_log as prepared_run_log, updater as updater
from ops_testkit import _git, _load, in_process_post_merge, patch_updater

JST = timezone(timedelta(hours=9))
DEV = "tailscale:dev@example.invalid"


def _at(hour, minute=0):
    return datetime(2027, 1, 10, hour, minute, tzinfo=JST).timestamp()


def _clock(value):
    return datetime.fromtimestamp(value, JST).strftime("%d %H:%M")


@pytest.mark.parametrize("now, expected", [
    (_at(4, 59), ("10 05:00", "10 07:00")), (_at(5), ("11 05:00", "11 07:00")),
    (_at(6, 30), ("11 05:00", "11 07:00")), (_at(23), ("11 05:00", "11 07:00"))])
def test_the_morning_is_the_next_one_that_has_not_begun(now, expected):
    assert tuple(map(_clock, reservation.window("morning", now))) == expected


def _schedule(start="now", now=None, tag="v1.2.3", **fields):
    begin, end = reservation.window(start, time.time() if now is None else now)
    return {"version": 1, "cmd": reservation.SCHEDULE, "command_id": str(uuid.uuid4()), "actor": DEV,
            "human_confirmed": True, "project_id": None, "reason": "導入先の了承: 合成（2027-01-10）", "tag": tag,
            "target_sha": "a" * 40, "base_sha": "b" * 40, "start": start, "not_before": begin, "not_after": end, **fields}


def _cancel(target):
    return {"version": 1, "cmd": reservation.CANCEL, "command_id": str(uuid.uuid4()), "actor": DEV,
            "human_confirmed": True, "project_id": None, "reason": "synthetic", "reservation_id": target}


@pytest.mark.parametrize("changes, error", [
    ({"start": "later"}, "bad_start"), ({"base_sha": None}, "bad_sha"), ({"tag": "main"}, "bad_tag"),
    ({"not_after": 2_000_000_000}, "bad_window"), ({"not_before": 1.5}, "bad_window"), ({"extra": 1}, "unknown_field"),
    ({"reason": ""}, "bad_reason"), ({"project_id": 1}, "bad_project_id")])
def test_a_command_carries_only_a_window_the_page_can_show(changes, error):
    assert mcs_requests.validate(_schedule()) is None and mcs_requests.validate(_schedule("morning")) is None
    assert mcs_requests.validate(_schedule(**changes)) == error


@pytest.fixture
def intake(tmp_path, monkeypatch):
    """The real receipt transaction on a temporary runtime, plus its journal."""
    wrapper = tmp_path / "mcs_update.sh"
    wrapper.write_text("#!/bin/sh\n")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(update_launch, "HERMES_WRAPPER", str(wrapper))
    monkeypatch.setattr(update_launch, "wrapper_path", lambda *_a, **_k: str(wrapper))
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_util, "load_config", lambda *_a: {"update": {"mode": "notify"}})
    path = tmp_path / "data/ledger.db"
    monkeypatch.setattr(update_execution, "LEDGER", str(path))

    def apply(req):
        db = Ledger(str(path))
        try:
            return mcs_requests.apply_command(db, req)
        finally:
            db.close()
    apply.path, apply.state = path, tmp_path / "data/update_state.json"
    return apply


@pytest.mark.parametrize("cmd, start", [(reservation.SCHEDULE, "morning"), (reservation.SCHEDULE, "now"), (reservation.UNDO, "now")])
def test_a_window_beyond_the_next_start_is_neither_taken_in_nor_run(intake, monkeypatch, cmd, start):
    """It would outlive the days the care board looks back, where nobody could see or cancel it."""
    far = _schedule(start, now=time.time() + 10 * 86400, cmd=cmd)
    if cmd == reservation.SCHEDULE:             # an undo is refused earlier here: there is no update to undo
        assert intake(far)["error"] == "bad_window"
    assert intake(_schedule("morning", tag="v1.2.2"))["outcome"] == "applied"
    with sqlite3.connect(intake.path) as db:    # a receipt that got in another way
        db.execute("DELETE FROM command_receipts")
        db.execute("INSERT INTO command_receipts(command_id,payload_hash,receipt_json,outcome,processed_at)"
                   " VALUES(?,?,?,'applied',?)", (far["command_id"], "0" * 64, json.dumps({**far, "scheduled": True}), time.time()))
    db.close()
    assert reservation.read(intake.path, {}) is None
    assert _scan(monkeypatch, far["not_before"]) == ([], [])


@pytest.mark.parametrize("taken_in", [_at(4, 59), _at(5), _at(23)])
def test_the_next_morning_always_fits_the_time_it_was_taken_in(taken_in):
    assert reservation.receipt_error(_schedule("morning", now=taken_in), taken_in) is None
    assert reservation.receipt_error(_schedule("morning", now=taken_in + 86400), taken_in) == "bad_window"
    assert reservation.receipt_error(_schedule("morning", now=taken_in), None) == "bad_window"


def _executed(consumed):
    return {"executed": {cid: {"result": result} for cid, result in consumed}}


def test_one_approval_is_held_at_a_time_and_a_repeat_is_the_same_one(intake):
    first = _schedule("morning")
    assert intake(first)["outcome"] == "applied" and intake(first)["outcome"] == "applied"
    assert intake(_schedule())["error"] == "update_already_reserved"
    assert intake(_cancel(str(uuid.uuid4())))["error"] == "reservation_not_found"
    assert intake(_cancel(first["command_id"]))["outcome"] == "applied"
    assert intake(_cancel(first["command_id"]))["error"] == "reservation_not_found"
    assert intake(_schedule())["outcome"] == "applied"


def test_a_late_command_and_a_running_update_are_refused(intake):
    assert intake(_schedule(now=time.time() - reservation.NOW_WINDOW_S - 5))["error"] == "reservation_window_passed"
    held = _schedule()
    assert intake(held)["outcome"] == "applied"
    update_journal.save_state(str(intake.state), {
        **update_journal.default_state(), "applying": {"tag": "v1.2.3", "command_id": held["command_id"]}})
    assert intake(_cancel(held["command_id"]))["error"] == "update_already_started"
    update_journal.save_state(str(intake.state), {
        **update_journal.default_state(), "applying": {"tag": "v1.2.3", "command_id": "other"},
        "executed": {held["command_id"]: {"result": "failed"}}})
    assert intake(_schedule())["error"] == "update_in_progress"
    intake.state.write_text("not json")
    assert intake(_schedule())["error"] == "update_state_unreadable"


def _scan(monkeypatch, now, state=None):
    monkeypatch.setattr(update_execution.time, "time", lambda: now)
    return update_execution.scan_pending_approvals(state or {"executed": {}})


def test_an_approval_runs_only_inside_its_window(intake, monkeypatch):
    req = _schedule("morning")
    intake(req)
    assert _scan(monkeypatch, req["not_before"] - 1) == ([], [])
    [due], consumed = _scan(monkeypatch, req["not_before"])
    assert (due["command_id"], due["base_sha"], due["not_after"], consumed) == (
        req["command_id"], "b" * 40, req["not_after"], [])
    assert _scan(monkeypatch, req["not_after"] + 1) == ([], [(req["command_id"], "expired")])


def test_a_cancelled_or_replaced_approval_is_spent(intake, monkeypatch):
    now, req = time.time(), _schedule("morning")
    intake(req)
    stop = _cancel(req["command_id"])
    intake(stop)
    candidates, consumed = _scan(monkeypatch, req["not_before"])
    assert candidates == [] and dict(consumed) == {req["command_id"]: "cancelled", stop["command_id"]: "cancelled"}
    monkeypatch.setattr(update_execution.time, "time", lambda: now)
    waiting = _schedule("morning")
    assert intake(waiting)["outcome"] == "applied"
    direct = {key: value for key, value in _schedule(tag="v1.2.2").items()
              if key not in ("start", "not_before", "not_after")} | {"cmd": "ops.update_apply"}
    assert intake(direct)["outcome"] == "applied"
    [picked], consumed = _scan(monkeypatch, now, _executed(consumed))
    assert picked["command_id"] == direct["command_id"] and consumed == [(waiting["command_id"], "superseded")]


def test_a_later_rollback_vetoes_a_waiting_approval(intake, monkeypatch):
    req = _schedule("morning")
    intake(req)
    undo = {key: req[key] for key in ("version", "actor", "human_confirmed", "project_id", "reason")} | {
        "cmd": "ops.update_rollback", "command_id": str(uuid.uuid4())}
    intake(undo)
    [picked], consumed = _scan(monkeypatch, time.time())
    assert picked["rollback"] is True and consumed == [(req["command_id"], "vetoed")]


def _v151_starts(path, executed):
    """The command selection of v1.5.1's update_execution._scan_receipt, frozen."""
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT command_id,receipt_json FROM command_receipts WHERE outcome='applied'").fetchall()
    db.close()
    return [cid for cid, raw in rows if cid not in executed and json.loads(raw).get("scheduled") is True
            and json.loads(raw)["cmd"] in ("ops.update_apply", "ops.update_rollback")]


@pytest.mark.parametrize("state", ["waiting", "cancelled", "expired"])
def test_an_older_version_starts_nothing_after_a_rollback(intake, state):
    req = _schedule("morning")
    intake(req)
    if state == "cancelled":
        intake(_cancel(req["command_id"]))
    executed = {req["command_id"]} if state == "expired" else set()
    assert _v151_starts(intake.path, executed) == []


def test_only_an_approval_for_now_starts_the_updater(intake, tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(update_launch, "spawn_detached", lambda **_k: started.append(True))
    inbox = tmp_path / "cmd"
    inbox.mkdir()

    def drain(req):
        mcs_requests.enqueue(req, str(inbox))
        db = Ledger(str(intake.path))
        try:
            command_drain.drain_commands(db, {"errors": []}, str(inbox))
        finally:
            db.close()
        return len(started)
    morning = _schedule("morning")
    assert drain(morning) == 0
    assert drain(_cancel(morning["command_id"])) == 1
    assert drain(_schedule()) == 2


def test_the_status_follows_the_journal(intake):
    req = _schedule("morning")
    intake(req)

    def status(now, **state):
        return reservation.read(intake.path, state, now=now)["status"]
    cid = req["command_id"]
    assert status(req["not_before"] - 1) == "waiting" and status(req["not_before"]) == "starting"
    assert status(req["not_after"] + 1) == "expired"
    assert status(req["not_before"], applying={"command_id": cid}) == "running"
    assert status(req["not_before"], executed={cid: {"result": "applied"}}) == "applied"
    intake(_cancel(cid))
    assert status(req["not_before"]) == "cancelled"


def test_recent_approvals_skip_old_history_but_keep_commit_order(tmp_path):
    now = _at(12)
    cutoff = now - reservation.LOOKBACK_S
    path = tmp_path / "synthetic.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(REQUEST_SCHEMA)
        insert = ("INSERT INTO command_receipts(command_id,payload_hash,receipt_json,outcome,processed_at)"
                  " VALUES(?,'synthetic',?,'applied',?)")
        db.executemany(insert, ((str(i), "{}", cutoff - i) for i in range(1, 5001)))
        # Even with no approval to find, reading recent notices must not scan the whole history.
        db.set_progress_handler(lambda: 1, 2000)
        try:
            assert reservation.latest(db, {}, now=now) is None
        finally:
            db.set_progress_handler(None, 0)
        req = _schedule(now=now - 30)
        earlier = _schedule(now=now - 10)
        old = _schedule(now=cutoff - 1)
        for cmd, at in [(earlier, now - 10), (req, now - 30), (_cancel(req["command_id"]), cutoff), (old, cutoff - 1)]:
            db.execute(insert, (cmd["command_id"], json.dumps({**cmd, "scheduled": True}), at))
        db.commit()
        latest = reservation.latest(db, {}, now=now)
        assert (latest["command_id"], latest["status"]) == (req["command_id"], "cancelled")
        longer = reservation.latest(db, {}, now=now, lookback=reservation.LOOKBACK_S + 1)
        assert (longer["command_id"], longer["status"]) == (old["command_id"], "expired")
    assert reservation.cancelled(path, req["command_id"], now=now)
    assert not reservation.cancelled(path, req["command_id"], now=now + 1)


def test_new_approval_does_not_collect_the_entire_recent_window(tmp_path):
    now = _at(12)
    path = tmp_path / "receipts.db"
    insert = ("INSERT INTO command_receipts(command_id,payload_hash,receipt_json,outcome,processed_at)"
              " VALUES(?,'synthetic',?,'applied',?)")
    with closing(sqlite3.connect(path)) as db:
        db.executescript(REQUEST_SCHEMA)
        db.executemany(insert, ((str(i), "{}", now) for i in range(5000)))
        req = _schedule(now=now)
        db.execute(insert, (req["command_id"], json.dumps({**req, "scheduled": True}), now))
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        db.set_progress_handler(lambda: 1, 2000)
        try:
            assert reservation.latest(db, {}, now=now)["command_id"] == req["command_id"]
        finally:
            db.set_progress_handler(None, 0)
        assert db.in_transaction


@pytest.mark.parametrize("gap", [0, 15, 16, 17, 500])
def test_cancellation_and_approval_share_one_snapshot_across_the_recent_rows(tmp_path, gap):
    now = _at(12)
    path = tmp_path / "receipts.db"
    req = _schedule(now=now)
    stop = _cancel(req["command_id"])
    insert = ("INSERT INTO command_receipts(command_id,payload_hash,receipt_json,outcome,processed_at)"
              " VALUES(?,'synthetic',?,'applied',?)")
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.executescript(REQUEST_SCHEMA)
        writer.execute(insert, (req["command_id"], json.dumps({**req, "scheduled": True}), now))
        writer.executemany(insert, ((str(i), "{}", now) for i in range(gap)))
        writer.commit()
        with reservation._receipt_snapshot(path, timeout=2) as reader:
            assert reservation.latest(reader, {}, now=now)["status"] == "starting"
            writer.execute(insert, (stop["command_id"], json.dumps({**stop, "scheduled": True}), now - 30))
            writer.commit()
            assert reservation.latest(reader, {}, now=now)["status"] == "starting"
        assert reservation.read(path, {}, now=now)["status"] == "cancelled"
        with reservation._receipt_snapshot(path, timeout=2) as reader:
            ids = [cid for cid, _, _ in reservation._recent(reader, now)]
            assert ids == [stop["command_id"], req["command_id"]]


def test_cancellation_check_propagates_an_unreadable_recent_receipt(tmp_path):
    path = tmp_path / "receipts.db"
    now = _at(12)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(REQUEST_SCHEMA)
        db.execute("INSERT INTO command_receipts VALUES('bad','synthetic',NULL,NULL,'applied',CAST(x'FF' AS TEXT),?)",
                   (now,))
        db.executemany("INSERT INTO command_receipts VALUES(?,'synthetic',NULL,NULL,'applied','{}',?)",
                       ((str(i), now) for i in range(50)))
        db.commit()
    with pytest.raises(sqlite3.Error):
        reservation.cancelled(path, str(uuid.uuid4()), now=now)


def test_undated_cancellation_still_counts_without_a_time_index(tmp_path):
    path = tmp_path / "legacy.db"
    target = str(uuid.uuid4())
    stop = _cancel(target)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE command_receipts(command_id TEXT,receipt_json TEXT,outcome TEXT,processed_at REAL)")
        db.execute("INSERT INTO command_receipts VALUES(?,?,'applied',NULL)",
                   (stop["command_id"], json.dumps({**stop, "scheduled": True})))
        db.commit()
    assert reservation.cancelled(path, target, now=_at(12))


@pytest.fixture
def world(updater, monkeypatch):
    """apply() with synthetic outer boundaries and v1.1.0 on offer."""
    repo = _apply_env(updater, monkeypatch, cfg={"update": {"mode": "notify"}})
    sha = _git(repo, "rev-list", "-n1", "v1.1.0").stdout.strip()
    monkeypatch.setattr(update_discovery, "remote_tag_sha", lambda _tag, **_paths: sha)
    monkeypatch.setattr(update_discovery, "detect_latest", lambda *_a, **_k: (None, None))
    monkeypatch.setattr(update_discovery, "still_published", lambda *_a, **_k: True)
    monkeypatch.setattr(update_cli, "_drug_info_notices", lambda _cfg: None)
    notices = []
    patch_updater(monkeypatch, "_enqueue_notice", lambda text, **_k: notices.append(text) or True)
    picked = {"command_id": "reserved", "tag": "v1.1.0", "target_sha": sha, "rowid": 1, "at": 1.0,
              "base_sha": _git(repo, "rev-parse", "HEAD").stdout.strip(), "not_after": int(time.time()) + 600}
    patch_updater(monkeypatch, "scan_pending_approvals", lambda _state: ([picked], []))
    monkeypatch.setattr(update_apply.update_reservation, "cancelled", lambda *_a: False)

    def journal():
        return updater.journal_store.load_state(updater.STATE_PATH)
    return repo, picked, notices, journal


def _before_the_update(repo, picked):
    """Put the checkout on v1.0.0: a target already in place ends as applied before the change."""
    _git(repo, "reset", "-q", "--hard", "v1.0.0")
    picked["base_sha"] = _git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.mark.parametrize("read", ["load_config", "config_unreadable"])
def test_a_provider_read_interruption_holds_the_check_but_not_recovery(updater, monkeypatch, capsys, read):
    def unavailable():
        raise mcs_util.ProviderSettingsUnreadable("synthetic")

    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    monkeypatch.setattr(mcs_util, read, unavailable)
    monkeypatch.setattr(update_discovery, "detect_latest", lambda *_a, **_k: pytest.fail("no network"))
    monkeypatch.setattr(update_cli, "scan_pending_approvals", lambda *_a: pytest.fail("cannot spend an approval"))
    before = updater.journal_store.load_state(updater.STATE_PATH)
    assert mcs_update.cmd_check() == 2
    assert "提供元の設定" in capsys.readouterr().out
    assert updater.journal_store.load_state(updater.STATE_PATH) == before
    updater.journal_store.save_state(updater.STATE_PATH, {**before, "stages": [{"stage": "local_checks"}]})
    monkeypatch.setattr(update_cli, "recover_interrupted", lambda: 37)
    assert mcs_update.cmd_check() == 37


@pytest.mark.parametrize("trouble", ["lock", "unreachable", "expired", "refused", "ledger", "unregistered", "disabled",
                                     "withdrawn", "unconfirmed"])
def test_an_approval_that_cannot_start_ends_there_and_is_announced(world, monkeypatch, trouble):
    repo, picked, notices, journal = world
    if trouble == "lock":
        patch_updater(monkeypatch, "_acquire_run_lock_wait", lambda **_k: None)
    elif trouble == "unreachable":
        def unreachable(*_a, **_k):
            raise update_discovery.DiscoveryError("git_timeout: ls-remote")
        monkeypatch.setattr(update_discovery, "remote_tag_sha", unreachable)
    elif trouble == "withdrawn":
        monkeypatch.setattr(update_discovery, "still_published", lambda *_a, **_k: False)
    elif trouble == "unconfirmed":
        def unconfirmed(*_a, **_k):
            raise update_discovery.DiscoveryError("release_unconfirmed: URLError")
        monkeypatch.setattr(update_discovery, "still_published", unconfirmed)
    elif trouble == "expired":
        picked["not_after"] = int(time.time()) - 1
    elif trouble == "refused":
        monkeypatch.setattr(update_apply, "_apply_runtime_gate_errors", lambda *_a: ["synthetic"])
    elif trouble == "disabled":
        monkeypatch.setattr(update_apply, "approval_refused", lambda cid: cid == "reserved" and "update_disabled")
    elif trouble == "unregistered":
        monkeypatch.setattr(update_apply, "approval_refused", lambda cid: cid == "reserved" and "developer_not_registered")
    else:
        def unreadable(*_a):
            raise sqlite3.OperationalError("synthetic")
        monkeypatch.setattr(update_apply.update_reservation, "cancelled", unreadable)
    assert mcs_update.cmd_check() != 0
    state = journal()
    assert state["executed"]["reserved"]["result"] == "failed" and state["attempts"]["v1.1.0"]["result"] == "failed"
    if trouble == "disabled":
        assert state["executed"]["reserved"]["detail"] == "update_disabled"
    assert len(notices) == 1 and _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]


def test_unreadable_completion_receipt_fences_every_mutating_entry(updater, monkeypatch, capsys):
    import update_recovery

    path = Path(updater.STATE_PATH)
    marker = Path(updater.MARKER_PATH)
    marker.write_text("synthetic")
    receipt = path.parent.parent / settings_migration_receipt.COMPLETION_NAME
    receipt.write_bytes(b"{")
    monkeypatch.setattr(update_cli, "_current_version", lambda: ("v1.5.3", "b" * 40))
    monkeypatch.setattr(update_cli, "_v3_status_dto", lambda: None)
    monkeypatch.setattr(update_journal, "save_state", lambda *_: pytest.fail("must not recreate history"))
    monkeypatch.setattr(update_cli, "_give_up", lambda *_a, **_k: pytest.fail("must not announce"))
    assert update_cli.cmd_status() == 0
    assert json.loads(capsys.readouterr().out)["update_completion_pending"] is True
    update_cli._settle_unstarted({"command_id": "reserved", "tag": "v1.5.3"})
    assert update_apply._apply_pipeline("v1.5.3", "b" * 40, None) == 2
    assert update_apply.rollback() == update_recovery.reinstall_done() == 2
    assert update_cli.cmd_check() == update_recovery.recover_interrupted() == 2
    assert not path.exists() and marker.read_text() == "synthetic" and receipt.read_bytes() == b"{"


@pytest.mark.parametrize("fault", [
    "once", "persistent", "missing", "corrupt", "other", "no_done", "after_save", "after_restart",
    "spent", "wrong_sha", "changed_stages", "changed_lock", "wrong_plugin", "settings", "child_error", "changed_handoff",
])
def test_completed_child_never_becomes_an_unstarted_or_reverted_reservation(
        world, updater, prepared_run_log, monkeypatch, capsys, fault):
    repo, picked, notices, journal = world
    _before_the_update(repo, picked)
    path, marker = Path(updater.STATE_PATH), Path(updater.MARKER_PATH)
    prior = {"tag": "v1.0.0", "sha": picked["base_sha"], "command_id": "prior"}
    receipts = {"prior": {"result": "applied", "postcheck": "pending"}}
    update_journal.save_state(path, {**journal(), "applied": [prior], "executed": receipts})
    child = in_process_post_merge(updater, monkeypatch)
    read, save = update_journal.read_control_json, update_journal.save_state
    kept, reads, requests = [], [], []
    receipt = path.parent.parent / settings_migration_receipt.COMPLETION_NAME

    def restart(*_args, **_kwargs):
        assert receipt.is_file()
        requests.append(1)
        if fault == "after_restart":
            raise OSError("synthetic dispatch error")
        assert fault == "once"

    def fail_settings(*_args):
        raise update_apply.UpdateError("synthetic settings mismatch")

    def parent_read(name):
        if Path(name) == path:
            reads.append(name)
            if fault == "persistent" or (fault == "once" and len(reads) == 1):
                raise OSError(errno.EIO, "synthetic")
        return read(name)

    def parent_save(name, state):
        if fault not in ("once", "after_save", "after_restart") or len(kept) != 1:
            pytest.fail("cannot overwrite an unconfirmed journal")
        save(name, state)
        kept.append(path.read_bytes())
        if fault == "after_save":
            raise OSError(errno.EIO, "synthetic publication failure")

    def complete(*args, **kwargs):
        assert child(*args, **kwargs) == 0
        assert notices == [] and json.loads(receipt.read_bytes())["phase"] == "notify_due"
        current = journal()
        assert current["stages"][-1]["stage"] == "done" and current["applied"][0] == prior
        if fault in ("missing", "settings", "child_error"):
            path.unlink()
            if fault == "settings":
                injected.setattr(update_apply, "_verify_install_options_base", fail_settings)
        elif fault == "spent":
            current["executed"]["reserved"] = {"result": "cancelled"}
            save(path, current)
        elif fault == "wrong_sha":
            current["applied"][-1]["sha"] = "f" * 40
            save(path, current)
        elif fault == "changed_stages":
            current["stages"][0]["at"] = 1
            save(path, current)
        elif fault == "wrong_plugin":
            current["applied"][-1]["plugin_changed"] = not current["applied"][-1]["plugin_changed"]
            save(path, current)
        elif fault == "changed_handoff":
            receipt.write_bytes(receipt.read_bytes().replace(b"notify_due", b"notify_bad"))
        elif fault == "changed_lock":
            lock = Path(updater.UPDATE_LOCK)
            lock.unlink()
            lock.touch(mode=0o600)
        elif fault == "corrupt":
            path.write_text("{")
        elif fault == "other":
            current["applied"][-1]["command_id"] = "different"
            save(path, current)
        elif fault == "no_done":
            current["stages"].pop()
            save(path, current)
        kept.append(path.read_bytes() if path.exists() else None)
        injected.setattr(update_journal, "read_control_json", parent_read)
        injected.setattr(update_journal, "save_state", parent_save)
        if fault == "child_error":
            raise update_apply.UpdateError("synthetic child error")

    monkeypatch.setattr(update_apply, "_run_post_merge", complete)
    monkeypatch.setattr(update_apply, "_rollback_tree", lambda *_a, **_k: pytest.fail("already applied"))
    monkeypatch.setattr(update_cli, "_settle_unstarted", lambda *_a: pytest.fail("already started"))
    monkeypatch.setattr(update_apply, "restart_services", restart)
    with monkeypatch.context() as injected:
        assert mcs_update.cmd_check() == (0 if fault == "once" else 1)
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["target_sha"]
    if fault in ("once", "after_restart"):
        assert len(notices) == 1 and "更新を適用しました" in notices[0]
    else:
        assert notices == []
    assert kept[-1] == (path.read_bytes() if path.exists() else None)
    if fault == "once":
        assert len(reads) >= 2 and not receipt.exists() and not marker.exists()
    else:
        assert "結果を確定していません" in capsys.readouterr().out
        assert receipt.is_file()
        if fault != "after_restart":
            assert marker.is_file()
        before = receipt.read_bytes()
        assert "update_completion_pending" in release_auto_holds.unresolved_holds(path.parent)
        assert mcs_update.cmd_check() == mcs_update.recover_interrupted() == 2
        tool = _load()
        monkeypatch.setattr(tool.mcs_recovery_core, "DATA", str(path.parent))
        assert tool._recover_legacy() == 2
        assert receipt.read_bytes() == before
        assert kept[-1] == (path.read_bytes() if path.exists() else None)
        assert len(notices) == int(fault == "after_restart")
    assert requests == ([1] if fault in ("once", "after_restart") else [])
    if fault in ("once", "after_save", "after_restart"):
        final = journal()
        assert final["applied"] == json.loads(kept[0])["applied"]
        assert final["executed"]["prior"] == receipts["prior"]
        assert final["executed"]["reserved"]["result"] == "applied"
    elif fault == "persistent":
        assert journal()["executed"] == receipts


@pytest.mark.parametrize("withdrawn, offered, kept", [
    (True, "v1.1.0", False), (True, "v1.2.0", True), (False, "v1.1.0", True)])
def test_only_a_withdrawn_version_leaves_the_care_board(world, updater, monkeypatch, withdrawn, offered, kept):
    import update_offer
    _repo, picked, _notices, _journal = world
    def published(*_a, **_k):
        if withdrawn:
            return False
        raise update_discovery.DiscoveryError("release_unconfirmed: URLError")
    monkeypatch.setattr(update_discovery, "still_published", published)
    data = Path(updater.STATE_PATH).parent
    monkeypatch.setattr(update_offer, "head_sha", lambda _checkout: picked["base_sha"])
    update_offer.write(data, update_offer.build(
        {"tag": "v1.0.0", "sha": picked["base_sha"]}, target={"tag": offered, "sha": "b" * 40},
        plan={"route": "apply", "blockers": [], "reinstall": [], "restarts": [], "rollback": "program"}))
    assert mcs_update.cmd_check() != 0
    assert (data / update_offer.FILENAME).exists() is kept


def test_a_cancellation_taken_in_while_the_updater_prepared_stops_it_quietly(world, monkeypatch):
    repo, picked, notices, journal = world
    monkeypatch.setattr(update_apply.update_reservation, "cancelled", lambda _path, cid: cid == "reserved")
    assert mcs_update.cmd_check() == 0
    state = journal()
    assert state["executed"]["reserved"]["result"] == "cancelled" and not state["stages"] and not state["attempts"]
    assert notices == [] and _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]


def test_a_window_that_passed_unused_is_recorded_and_announced(world, monkeypatch):
    _repo, _picked, notices, journal = world
    patch_updater(monkeypatch, "scan_pending_approvals", lambda _state: ([], [("reserved", "expired")]))
    monkeypatch.setattr(update_cli.update_reservation, "approved", lambda *_a: {"tag": "v1.1.0"})
    assert mcs_update.cmd_check() == 0
    state = journal()
    assert state["executed"]["reserved"]["result"] == "expired" and state["attempts"]["v1.1.0"]["result"] == "failed"
    assert len(notices) == 1 and "v1.1.0" in notices[0]


def test_a_window_that_passed_after_the_version_was_applied_is_no_failure(world, monkeypatch):
    repo, _picked, notices, journal = world
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    patch_updater(monkeypatch, "scan_pending_approvals", lambda _state: ([], [("reserved", "expired")]))
    monkeypatch.setattr(update_cli.update_reservation, "approved", lambda *_a: {"tag": "v1.1.0", "target_sha": head})
    assert mcs_update.cmd_check() == 0
    state = journal()
    assert state["executed"]["reserved"]["result"] == "already_applied"
    assert not state["attempts"] and notices == []


def _undo(**fields):
    return {**_schedule(), "cmd": reservation.UNDO, "reason": "合成の理由", **fields}


def _applied(at=100.0, **state):
    return {**update_journal.default_state(), "applied": [
        {"tag": "v1.2.3", "sha": "b" * 40, "prev_sha": "a" * 40, "at": at}], **state}


def test_an_undo_is_accepted_once_for_the_update_that_is_installed(intake):
    def journal(state):
        update_journal.save_state(str(intake.state), state)
    assert mcs_requests.validate(_undo()) is None and mcs_requests.validate(_undo(start="morning")) == "bad_start"
    assert intake(_undo())["error"] == "undo_not_available"             # nothing was applied
    journal(_applied())
    assert intake(_undo(target_sha="c" * 40))["error"] == "undo_not_available"
    journal(_applied(attempts={"v1.2.4": {"result": "rolled_back", "at": 200.0}}))
    assert intake(_undo())["error"] == "undo_not_available"             # a second step back
    again = _applied(attempts={"v1.2.4": {"result": "rolled_back", "at": 200.0}})
    update_execution._record_attempt(again, "v1.2.4", "failed", "synthetic")
    update_execution._record_attempt(again, "v1.2.4", "failed", "synthetic")
    journal(again)                                                      # trying that version again forgets nothing
    assert intake(_undo())["error"] == "undo_not_available"
    journal(_applied(at=300.0, attempts={"v1.2.3": {"result": "rolled_back", "at": 200.0}}))
    held = _undo()
    assert intake(held)["outcome"] == "applied" and intake(_schedule())["error"] == "update_already_reserved"
    current = reservation.read(intake.path, {})
    assert current["undo"] is True and current["status"] == "starting"
    assert intake(_cancel(held["command_id"]))["outcome"] == "applied"


def test_a_rollback_without_a_receipt_ends_what_was_approved_before_it(intake, monkeypatch):
    """The terminal's apply and rollback leave no receipt, and the installed version is again the approved base."""
    req = _schedule("morning")
    assert intake(req)["outcome"] == "applied"
    approved = reservation.read(intake.path, {})["at"]
    back = {"attempts": {"v1.2.3": {"result": "rolled_back", "at": approved + 60}}, "executed": {}}
    assert _scan(monkeypatch, req["not_before"], back) == ([], [(req["command_id"], "vetoed")])
    assert reservation.read(intake.path, back)["status"] == "vetoed"
    # A later failed try keeps the rollback known, and one from before the approval ends nothing.
    back["attempts"]["v1.2.3"] = {"result": "failed", "at": approved + 90, "returned_at": approved + 60}
    assert _scan(monkeypatch, req["not_before"], back) == ([], [(req["command_id"], "vetoed")])
    back["attempts"]["v1.2.3"]["returned_at"] = approved - 60
    [due], consumed = _scan(monkeypatch, req["not_before"], back)
    assert (due["command_id"], consumed) == (req["command_id"], [])


@pytest.mark.parametrize("loss, error", [(True, None), (False, "bad_homecare_loss"), (1, "bad_homecare_loss")])
def test_giving_up_records_is_agreed_to_explicitly(loss, error):
    assert mcs_requests.validate(_undo(homecare_loss=loss)) == error
    assert mcs_requests.validate({**_schedule(), "homecare_loss": True}) == "unknown_field"


@pytest.mark.parametrize("agreed", [True, False])
def test_the_agreement_reaches_the_rollback(intake, monkeypatch, agreed):
    update_journal.save_state(str(intake.state), _applied())
    req = _undo(**({"homecare_loss": True} if agreed else {}))
    assert intake(req)["outcome"] == "applied"
    [picked], _consumed = _scan(monkeypatch, req["not_before"])
    assert picked["homecare_loss"] is agreed


def test_a_registration_removed_after_the_approval_was_read_still_stops_it(intake, monkeypatch):
    import update_developers
    import update_execution
    monkeypatch.setattr(update_execution, "LEDGER", str(intake.path))
    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    req = _schedule()
    assert intake(req)["outcome"] == "applied" and update_execution.approval_refused(req["command_id"]) is None
    monkeypatch.setattr(update_developers, "registration", lambda *_a, **_k: None)
    assert update_execution.approval_refused(req["command_id"]) == "developer_not_registered"
    assert update_execution.approval_refused("synthetic-other") is None is update_execution.approval_refused(None)


def test_the_daily_check_holds_the_release_lock_for_its_whole_run(monkeypatch):
    import update_lifecycle_context
    monkeypatch.setattr(update_lifecycle_context, "_call_legacy", lambda function, *_a, **_k: function.__name__)
    assert update_cli.cmd_check() == "cmd_check"


def test_an_undo_runs_only_in_its_hour_and_no_older_version_runs_it(intake, monkeypatch):
    update_journal.save_state(str(intake.state), _applied())
    req = _undo()
    intake(req)
    [picked], consumed = _scan(monkeypatch, req["not_before"])
    assert (picked["rollback"], picked["base_sha"], picked["target_sha"], consumed) == (True, "b" * 40, "a" * 40, [])
    assert _scan(monkeypatch, req["not_after"] + 1) == ([], [(req["command_id"], "expired")])
    assert _v151_starts(intake.path, set()) == []


@pytest.fixture
def installed(world, updater, monkeypatch):
    """v1.1.0 is installed over v1.0.0 and its undo is approved."""
    repo, picked, notices, journal = world
    before = _git(repo, "rev-list", "-n1", "v1.0.0").stdout.strip()
    after = picked["target_sha"]
    _git(repo, "reset", "--hard", after)
    state = updater.journal_store.default_state()
    state["applied"] = [{"tag": "v1.1.0", "sha": after, "prev_sha": before, "schema_bump": False, "at": 100.0}]
    updater.journal_store.save_state(updater.STATE_PATH, state)
    picked.update(rollback=True, base_sha=after, target_sha=before, homecare_loss=False)
    monkeypatch.setattr(update_apply, "_rollback_refusal", lambda _entry: None)
    monkeypatch.setattr(update_homecare, "plan_restore", lambda _entry: {"needed": False, "error": None, "lost": None})
    monkeypatch.setattr(update_apply, "_provider_rollback_preflight", lambda _target: None)
    monkeypatch.setattr(update_apply, "_freeze_schema_rollback", lambda *_a: None)
    monkeypatch.setattr(update_apply, "_rollback_tree",
                        lambda entry, *_a, **_k: _git(repo, "reset", "--hard", entry["prev_sha"]) and "")
    monkeypatch.setattr(update_apply, "restart_services", lambda *_a, **_k: None)
    return repo, picked, notices, journal


@pytest.mark.parametrize("action", ["apply", "chat_rollback", "undo"])
def test_a_second_check_cannot_reuse_an_approval_spent_before_relocking(
        installed, updater, monkeypatch, action):
    """Both checks picked the receipt. The other one has finished and released update.lock."""
    repo, picked, notices, journal = installed
    if action == "apply":
        picked.update(rollback=False, base_sha=picked["target_sha"], target_sha=picked["base_sha"])
    elif action == "chat_rollback":
        picked.pop("not_after")
    finished = {"result": "applied" if action == "apply" else "rolled_back", "at": 120.0}
    state = journal()
    state["executed"][picked["command_id"]] = finished
    updater.journal_store.save_state(updater.STATE_PATH, state)
    before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    monkeypatch.setattr(update_apply, "quiesce", lambda: pytest.fail("a second version would be lost"))
    monkeypatch.setattr(llm_operation, "hold_for_update", lambda: pytest.fail("already finished"))
    assert mcs_update.cmd_check() == 0
    assert journal() == state and notices == []
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == before


@pytest.mark.parametrize("source", ["terminal", "chat", "undo"])
def test_a_rollback_leaves_a_restore_hold_and_its_approval_untouched(installed, updater, monkeypatch, source, capsys):
    repo, picked, notices, journal = installed
    monkeypatch.setattr(update_apply, "quiesce", lambda: pytest.fail("nothing may stop"))
    marker = Path(updater.DATA, "restore_pending.json")
    raw = json.dumps({"v": 1, "by": "mcs_update", "phase": "awaiting_consent", "report_id": "a" * 64})
    before = journal()
    marker.write_text(raw)
    marker.chmod(0o600)
    cid = None if source == "terminal" else picked["command_id"]
    assert updater.rollback(cid, undo=picked if source == "undo" else None) == 2
    assert "DBの復元" in capsys.readouterr().out
    if source == "undo":
        update_cli._settle_unstarted(picked)   # cmd_check also tries to spend an unstarted undo
    assert marker.read_text() == raw and journal() == before and notices == []
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("fault", ["once", "twice", "denied", "missing", "corrupt", "consent", "freeze", "spent"])
def test_started_undo_requires_the_same_terminal_journal(installed, updater, monkeypatch, capsys, failed, fault):
    _repo, _picked, notices, journal = installed
    path = Path(updater.STATE_PATH)
    read = update_journal.read_control_json
    reads, restarts, kept = [], [], []

    def terminal_read(name):
        if Path(name) == path:
            reads.append(name)
            if fault == "denied":
                raise OSError(errno.EACCES, "synthetic")
            if len(reads) == 1 or fault == "twice":
                raise OSError(errno.EIO, "synthetic")
        return read(name)

    def restart():
        state = journal()
        if fault == "missing":
            path.unlink()
        elif fault == "corrupt":
            path.write_text("{")
        else:
            if fault == "consent":
                state["restore_consent"] = {"report_id": "synthetic"}
            elif fault == "freeze":
                state["applying"]["restore_incomplete"] = True
            elif fault == "spent":
                state["executed"]["reserved"] = {"result": "cancelled"}
            state["applying"]["homecare_set_aside"] = {"path": "synthetic"}
            update_journal.save_state(path, state)
        kept.append(path.read_bytes() if path.exists() else None)
        monkeypatch.setattr(update_journal, "read_control_json", terminal_read)
        return ["synthetic"] if failed else []

    monkeypatch.setattr(update_apply, "restart_agents", restart)
    monkeypatch.setattr(update_apply, "restart_services", lambda *_a, **_kw: restarts.append(True))
    monkeypatch.setattr(update_cli, "_settle_unstarted", lambda *_a: pytest.fail("already started"))
    result = mcs_update.cmd_check()
    assert len(reads) == (1 if fault == "denied" else 2)
    if fault == "once":
        assert result == int(failed)
        assert len(notices) == 1 and restarts == ([] if failed else [True])
        state = journal()
        assert state["executed"]["reserved"]["result"] == ("rollback_failed" if failed else "rolled_back")
        if failed:
            assert state["applying"]["homecare_set_aside"] == {"path": "synthetic"}
        else:
            assert state["applying"] is None and state["applied"] == []
    else:
        assert result == 1 and notices == restarts == []
        assert "結果を確定していません" in capsys.readouterr().out
        assert kept == [path.read_bytes() if path.exists() else None]


def test_manual_rollback_failure_requires_terminal_journal(installed, updater, monkeypatch, capsys):
    _repo, _picked, notices, journal = installed
    kept = []

    def restart():
        kept.append(journal())
        monkeypatch.setattr(update_journal, "read_control_json", Mock(side_effect=OSError(errno.EIO, "synthetic")))
        return ["synthetic"]

    monkeypatch.setattr(update_apply, "restart_agents", restart)
    assert updater.rollback() == 1
    assert "結果を確定していません" in capsys.readouterr().out
    assert notices == [] and kept == [json.loads(Path(updater.STATE_PATH).read_text())]


@pytest.mark.parametrize("change", ["same", "stage", "target", "type", "missing", "owner", "interrupted"])
def test_rollback_terminal_checks_start_and_last_verified_hold(tmp_path, monkeypatch, change):
    path = tmp_path / "update_state.json"
    start = _applied()
    start["applying"] = {"tag": "rollback:v1.2.3", "rollback": True, "at": 10, "command_id": "undo"}
    start["stages"] = [{"stage": "rollback", "at": 10}]
    attempt = update_journal.RollbackAttempt()
    attempt.started = start
    latest = json.loads(json.dumps(start))
    latest["restore_consent"] = {"report_id": "synthetic", "detail": [True]}
    latest["applying"]["restore_incomplete"] = True
    fresh = json.loads(json.dumps(latest))
    if change == "stage":
        fresh["stages"][0]["at"] += 1
    elif change == "target":
        fresh["applied"][-1]["sha"] = "d" * 40
    elif change == "type":
        fresh["restore_consent"]["detail"] = [1]
    elif change == "missing":
        fresh["applying"]["backup_path"] = None
    elif change == "owner":
        fresh["standalone_restart"] = {}
    update_journal.save_state(path, fresh)
    raw = path.read_bytes()
    with patch.object(update_journal, "read_control_json", side_effect=[
            OSError(errno.EIO, "synthetic"), KeyboardInterrupt() if change == "interrupted" else fresh]) as read:
        if change == "interrupted":
            with pytest.raises(KeyboardInterrupt):
                attempt.terminal_state(path, latest)
        else:
            assert attempt.terminal_state(path, latest) == (fresh if change == "same" else None)
        assert read.call_count == 2
    assert path.read_bytes() == raw
    with patch.object(update_journal, "read_control_json", side_effect=OSError(errno.EIO, "synthetic")) as read:
        assert update_journal.load_state(path) == {"_corrupt": True}
        assert read.call_count == 1


def test_an_approved_undo_returns_to_the_version_before(installed, monkeypatch):
    repo, picked, notices, journal = installed
    changed = []
    import config_edit
    monkeypatch.setattr(mcs_util, "load_config", lambda: {"update": {"mode": "auto"}})
    monkeypatch.setattr(config_edit, "apply", lambda changes, **_k: changed.append(changes) or ({}, []))
    assert mcs_update.cmd_check() == 0
    state = journal()
    assert state["executed"]["reserved"]["result"] == "rolled_back" and state["applied"] == []
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["target_sha"]
    assert changed == [{"update.mode": "notify"}] and len(notices) == 1


@pytest.mark.parametrize("trouble", ["lock", "moved", "expired", "schema", "refused", "loss", "runtime", "auto_mode",
                                     "unregistered", "disabled"])
def test_an_undo_that_cannot_start_stops_nothing_and_ends_there(installed, updater, monkeypatch, trouble):
    repo, picked, notices, journal = installed
    monkeypatch.setattr(update_apply, "quiesce", lambda: pytest.fail("nothing may stop"))
    if trouble == "lock":
        patch_updater(monkeypatch, "_acquire_run_lock_wait", lambda **_k: None)
    elif trouble == "disabled":
        monkeypatch.setattr(update_apply, "approval_refused", lambda cid: cid == "reserved" and "update_disabled")
    elif trouble == "unregistered":
        monkeypatch.setattr(update_apply, "approval_refused", lambda cid: cid == "reserved" and "developer_not_registered")
    elif trouble == "moved":
        picked["target_sha"] = "c" * 40
    elif trouble == "expired":
        picked["not_after"] = int(time.time()) - 1
    elif trouble == "schema":
        state = journal()
        state["applied"][-1].update(schema_bump=True, backup_path="synthetic")
        updater.journal_store.save_state(updater.STATE_PATH, state)
    elif trouble == "refused":
        monkeypatch.setattr(update_homecare, "plan_restore", lambda _entry: {
            "needed": True, "error": "homecare_copy_changed", "lost": None})
    elif trouble == "loss":                 # the screen showed an undo that gives nothing up
        monkeypatch.setattr(update_homecare, "plan_restore", lambda _entry: {
            "needed": True, "error": None, "lost": {"events": 2, "since": 1.0, "until": 2.0}})
    elif trouble == "runtime":
        def changed(_entry):
            raise update_apply.UpdateError("runtime_restore_checkout_changed")
        monkeypatch.setattr(update_apply, "_check_runtime_restore", changed)
    else:
        import config_edit
        monkeypatch.setattr(mcs_util, "load_config", lambda: {"update": {"mode": "auto"}})
        monkeypatch.setattr(config_edit, "apply", lambda *_a, **_k: (None, ["synthetic"]))
    assert mcs_update.cmd_check() != 0
    state = journal()
    assert state["executed"]["reserved"]["result"] == "rollback_failed" and state["applying"] is None
    if trouble == "disabled":
        assert state["executed"]["reserved"]["detail"] == "update_disabled"
    assert state["attempts"] == {} and [row["tag"] for row in state["applied"]] == ["v1.1.0"]
    assert len(notices) == 1 and _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]


@pytest.mark.parametrize("refused", ["developer_unverified", "update_disabled"])
@pytest.mark.parametrize("rollback", [False, True])
def test_a_chat_approval_waits_while_it_cannot_run(world, updater, monkeypatch, request, rollback, refused):
    repo, picked, notices, journal = request.getfixturevalue("installed") if rollback else world
    for key in ("not_before", "not_after"):
        picked.pop(key, None)
    monkeypatch.setattr(update_apply, "quiesce", lambda: pytest.fail("nothing may stop"))
    monkeypatch.setattr(update_apply, "approval_refused", lambda cid: cid == "reserved" and refused)
    assert mcs_update.cmd_check() == 2
    state = journal()
    assert state["executed"] == {} and state["attempts"] == {} and not state["applying"] and not state["stages"]
    assert notices == [] and _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]


@pytest.mark.parametrize("rollback", [False, True])
@pytest.mark.parametrize("problem, wait", [
    ("pending", True), ("changed", True), ("invalid", False), ("missing", False), ("board", False)])
def test_only_a_provider_save_in_progress_holds_a_chat_approval(world, monkeypatch, request, rollback, problem, wait):
    from types import SimpleNamespace

    repo, picked, notices, journal = request.getfixturevalue("installed") if rollback else world
    if not rollback:
        _before_the_update(repo, picked)
    if problem != "board":
        picked.pop("not_after")
    monkeypatch.setattr(update_apply, "quiesce", lambda: pytest.fail("nothing may stop"))

    def read(*_a, **_kw):
        raise ValueError({"changed": "provider_settings_changed", "invalid": "provider_json_invalid",
                          "missing": "provider_file_missing"}.get(problem, "provider_settings_pending"))

    state = "pending" if problem in ("pending", "board") else "requires_checked_read"
    monkeypatch.setattr(update_preflight, "provider_settings", SimpleNamespace(probe=lambda _root: {"state": state}, read=read))
    monkeypatch.setattr(update_apply, "_provider_rollback_preflight", update_preflight._provider_rollback_preflight)
    monkeypatch.setattr(update_apply, "_provider_migration_needed", update_preflight._provider_migration_needed)
    assert mcs_update.cmd_check() == (2 if wait else 1)
    saved = journal()
    assert not saved["applying"] and not saved["stages"]
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]
    if wait:
        assert not saved["executed"] and not saved["attempts"] and not notices
    else:
        assert saved["executed"]["reserved"]["result"] == ("rollback_failed" if rollback else "failed")
        assert len(notices) == 1


@pytest.mark.parametrize("published", [False, True])
def test_a_provider_interruption_under_lock_only_waits_before_settings_publication(world, monkeypatch, published):
    repo, picked, notices, journal = world
    _before_the_update(repo, picked)
    picked.pop("not_after")
    monkeypatch.setattr(update_apply, "quiesce", lambda: pytest.fail("nothing may stop"))
    reads = []

    def migration_needed():
        reads.append(True)
        if len(reads) == 1:
            return False
        raise ValueError("provider_settings_pending")

    def migrate(run):
        if published:
            update_apply.journal(run.state, "settings_migration")

    monkeypatch.setattr(update_apply, "_provider_migration_needed", migration_needed)
    monkeypatch.setattr(update_apply._ApplyRun, "_migrate_settings", migrate)
    assert mcs_update.cmd_check() == (1 if published else 2)
    saved = journal()
    assert len(reads) == 2 and not saved["applying"] and not saved["stages"]
    if published:
        assert saved["executed"]["reserved"]["result"] == "failed" and len(notices) == 1
    else:
        assert not saved["executed"] and not saved["attempts"] and not notices
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]


def test_a_cancelled_undo_ends_quietly(installed, monkeypatch):
    repo, picked, notices, journal = installed
    monkeypatch.setattr(update_apply.update_reservation, "cancelled", lambda _path, cid: cid == "reserved")
    assert mcs_update.cmd_check() == 0
    assert journal()["executed"]["reserved"]["result"] == "cancelled" and notices == []
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]


def test_the_outlook_is_written_only_while_the_last_update_can_be_undone(installed, updater, monkeypatch):
    _repo, picked, _notices, journal = installed
    monkeypatch.setattr(update_cli, "rollback_outlook",
                        lambda _entry: {"to_name": "v1.0.0", "gate": False, "reason": None, "reach": "program"})
    import update_offer
    data = Path(updater.STATE_PATH).parent
    pair = (picked["base_sha"], picked["target_sha"])
    monkeypatch.setattr(update_offer, "head_sha", lambda _checkout: picked["base_sha"])
    update_cli._publish_undo(journal())
    assert update_offer.read_undo(data, data.parent, pair)["to_name"] == "v1.0.0"
    assert update_offer.read_undo(data, data.parent, pair[::-1]) is None
    update_cli._publish_undo({**journal(), "attempts": {"v1.1.0": {"result": "rolled_back", "at": 200.0}}})
    assert not (data / update_offer.UNDO_FILENAME).exists()


@pytest.fixture
def model_dir(tmp_path, monkeypatch):
    """This host uses the local model switch."""
    root = tmp_path / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(llm_operation, "ROOT", root)
    return root


def _occupy(root, trouble):
    """A running comparison, or the record of one that stopped. Returns what the test releases."""
    if trouble == "llm_operation_busy":
        return llm_operation.hold(root)
    (root / {"llm_recovery_required": "restore.json", "llm_switch_incomplete": "pending"}[trouble]).write_text("{}")
    return None


_MODEL_TROUBLES = ["llm_operation_busy", "llm_recovery_required", "llm_switch_incomplete"]


@pytest.mark.parametrize("trouble", _MODEL_TROUBLES)
def test_an_approval_that_meets_a_model_operation_ends_there(world, updater, model_dir, monkeypatch, trouble):
    repo, picked, notices, journal = world
    monkeypatch.setattr(update_apply, "quiesce", lambda: pytest.fail("nothing may stop"))
    held = _occupy(model_dir, trouble)
    try:
        assert mcs_update.cmd_check() != 0
    finally:
        if held is not None:
            os.close(held)
    state = journal()
    assert state["executed"]["reserved"]["result"] == "failed" and state["applying"] is None and not state["stages"]
    assert len(notices) == 1 and trouble in state["attempts"]["v1.1.0"]["detail"]
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]
    os.close(updater.acquire_update_lock())                 # both locks are free again
    os.close(llm_operation.hold())


@pytest.mark.parametrize("trouble", _MODEL_TROUBLES)
def test_an_undo_that_meets_a_model_operation_stops_nothing_and_ends_there(installed, updater, model_dir, monkeypatch,
                                                                           trouble):
    repo, picked, notices, journal = installed
    monkeypatch.setattr(update_apply, "quiesce", lambda: pytest.fail("nothing may stop"))
    held = _occupy(model_dir, trouble)
    try:
        assert mcs_update.cmd_check() != 0
    finally:
        if held is not None:
            os.close(held)
    state = journal()
    assert state["executed"]["reserved"]["result"] == "rollback_failed" and state["applying"] is None
    assert [row["tag"] for row in state["applied"]] == ["v1.1.0"] and len(notices) == 1
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]
    os.close(updater.acquire_update_lock())
    os.close(llm_operation.hold())


def test_a_terminal_update_or_undo_during_a_comparison_records_nothing(installed, updater, model_dir, capsys):
    repo, picked, notices, _journal = installed
    before = Path(updater.STATE_PATH).read_bytes()
    poll_ns = round(llm_operation.POLL_S * 1_000_000_000)
    assert llm_operation.UPDATE_WAIT_S == 5 and poll_ns > 0
    polls = len(range(0, 5_000_000_000, poll_ns))

    def check_refusal(owner: int, command, *args):
        clock = PollClock()
        blocked_at, contenders = [], set()

        def flock(fd, flags):
            if flags != (fcntl.LOCK_EX | fcntl.LOCK_NB) or len(blocked_at) >= 192:
                pytest.fail("expected bounded, non-blocking exclusive attempts")
            if fd == owner or not os.path.sameopenfile(fd, owner):
                pytest.fail("expected another descriptor for the held operation")
            try:
                fcntl.flock(fd, flags)
            except BlockingIOError:
                blocked_at.append(clock.elapsed_ns)
                contenders.add(fd)
                raise
            pytest.fail("acquired the operation during a comparison")

        with (
            patch.object(llm_operation, "time", clock),
            patch.object(llm_operation, "fcntl", LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB, flock=flock),
            patch.object(llm_operation, "hold", wraps=llm_operation.hold) as hold,
        ):
            assert command(*args) == 2

        # A leaked contender never owned the lock, so reacquisition alone would miss it.
        for fd in contenders:
            try:
                assert not os.path.samestat(os.fstat(fd), operation)
            except OSError as exc:
                assert exc.errno == errno.EBADF
        os.close(updater.acquire_update_lock())
        hold.assert_called_once_with(wait_s=5)
        assert clock.error is None
        assert len(clock.sleeps) == polls
        assert all(delay == llm_operation.POLL_S for delay in clock.sleeps)
        assert clock.elapsed_ns == polls * poll_ns
        assert blocked_at == [step * poll_ns for step in range(polls + 1)]
        assert capsys.readouterr().out.count("llm_operation_busy") == 1
        assert Path(updater.STATE_PATH).read_bytes() == before and notices == []
        assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]

    held = llm_operation.hold()
    assert held is not None
    try:
        operation = (model_dir / "operation").stat()
        assert os.path.samestat(os.fstat(held), operation)
        check_refusal(held, updater.apply, "v1.1.0", picked["target_sha"], None)
        check_refusal(held, mcs_update.rollback)
    finally:
        os.close(held)
    with llm_operation.operation() as fd:
        assert fd is not None
        assert os.path.samestat(os.fstat(fd), operation)


def test_an_update_waits_out_the_look_an_approval_takes(installed, model_dir):
    _repo, _picked, _notices, journal = installed
    held = llm_operation.hold()
    release = threading.Timer(0.3, os.close, (held,))
    release.start()
    assert mcs_update.cmd_check() == 0
    release.join()
    assert journal()["executed"]["reserved"]["result"] == "rolled_back"


def test_an_undo_keeps_comparisons_out_until_it_ends(installed, model_dir, monkeypatch):
    seen = []
    monkeypatch.setattr(update_apply, "quiesce", lambda: seen.append(llm_operation.update_refusal()) or [])
    monkeypatch.setattr(update_apply, "restart_services", lambda *_a, **_k: seen.append(llm_operation.update_refusal()))
    assert mcs_update.cmd_check() == 0
    assert seen and set(seen) == {"llm_operation_busy"} and llm_operation.update_refusal() is None


def test_the_post_merge_child_is_handed_the_model_lock(world, model_dir, monkeypatch):
    repo, picked, _notices, _journal = world
    _before_the_update(repo, picked)
    monkeypatch.setattr(service_management, "retire_to_snapshot", lambda *_a, **_k: [])
    handed = []

    def post_merge(_sha, **_kwargs):
        fd = update_apply._POST_MERGE_LLM_FD.get()
        handed.append(os.fstat(fd).st_ino == (model_dir / "operation").stat().st_ino)
        raise update_apply.UpdateError("synthetic")
    monkeypatch.setattr(update_apply, "_run_post_merge", post_merge)
    assert mcs_update.cmd_check() != 0
    assert handed == [True] and llm_operation.update_refusal() is None
    assert update_apply._POST_MERGE_LLM_FD.get() is None
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == picked["base_sha"]


@pytest.mark.parametrize("trouble", _MODEL_TROUBLES)
def test_only_an_immediate_approval_is_refused_during_a_model_operation(intake, model_dir, trouble):
    morning = _schedule("morning")
    held = _occupy(model_dir, trouble)
    try:
        assert intake(_schedule())["error"] == trouble
        # Nothing was reserved, so tomorrow's start is free and can still be taken back.
        assert intake(morning)["outcome"] == "applied"
        assert intake(_cancel(morning["command_id"]))["outcome"] == "applied"
        update_journal.save_state(str(intake.state), _applied())
        assert intake(_undo())["error"] == trouble
    finally:
        if held is not None:
            os.close(held)
    assert (model_dir / "restore.json").exists() is (trouble == "llm_recovery_required")
    if held is not None:
        assert intake(_undo())["outcome"] == "applied"
