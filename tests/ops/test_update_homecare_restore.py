"""Going back over a home-care migration also returns the ledger, and gives it up only by agreement.

Synthetic repository and ledger built from the shipped migration files; no names and no real records."""
from contextlib import closing, nullcontext, redirect_stdout
from dataclasses import replace
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock

import pytest

import homecare_audio
import homecare_catalog
import homecare_devices
import homecare_sessions
import homecare_store
import local_backup
import mcs_update
import mcs_util
import owned_process
import service_contract
import service_management
import update_homecare
import update_restore
import update_runtime_migration
from mcs_recover_testkit import rec as rec
from mcs_update_testkit import updater as updater
from ops_testkit import _git, _load, _make_repo, patch_lifecycle_lookup, patch_updater

SERVICES_RECONCILE = update_runtime_migration._services_reconcile
NEW = homecare_catalog.registry(["pharmacy"]).modules
NEWEST = max(int(path.name.split("_")[0]) for module in NEW if module.name == "core" for path in module.migrations.iterdir())


def _count(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]


def _core(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT MAX(number) FROM schema_migrations WHERE module='core'").fetchone()[0]


def _enter(path, *at):
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany("INSERT INTO audit_events(at,kind,entity_id) VALUES(?,'synthetic.note',1)", [(one,) for one in at])


@pytest.fixture(scope="module")
def _restore_inputs(tmp_path_factory):
    """Prepare the two local revisions and an empty ledger from the earlier revision."""
    root = tmp_path_factory.mktemp("homecare-history")
    repo, _ = _make_repo(root)
    _git(repo, "remote", "remove", "origin")
    for module in NEW:
        shutil.copytree(module.migrations, repo / "mcs/homecare" / module.name / "migrations")
    core = repo / "mcs/homecare/core/migrations"
    # The pharmacy's copy of the coverages needs the core's table, so it arrives with the later revision too (#1186).
    pharmacy = repo / "mcs/homecare/pharmacy/migrations"
    (moved,) = pharmacy.glob("*_coverages_to_core.sql")
    added = {path: path.read_bytes() for path in (max(core.iterdir()), *pharmacy.iterdir())
             if path.parent == core or path.name >= moved.name}
    for path in added:
        path.unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "before")
    prev = _git(repo, "rev-parse", "HEAD").stdout.strip()
    ledger = root / "previous.db"
    homecare_store.connect(ledger, [replace(module, migrations={"core": core, "pharmacy": pharmacy}[module.name])
                                    for module in NEW]).close()
    for path, body in added.items():
        path.write_bytes(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "after")
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return repo, ledger, prev, head


@pytest.fixture
def world(updater, tmp_path, monkeypatch, request, _restore_inputs):
    """v1.1.0 added a home-care migration; one operation predates it and two follow it."""
    source, previous, prev, head = _restore_inputs
    repo = shutil.copytree(source, tmp_path / "repo")
    data = tmp_path / "data"
    ledger = data / "homecare.db"
    for name, value in (("HOME", tmp_path), ("BACKUP_DIR", data / "backups"), ("HOMECARE_DB", ledger),
                        ("HOMECARE_FILES_DIR", data / "homecare_files"),
                        ("FILES_BACKUP_DIR", data / "backups/homecare_files")):
        monkeypatch.setattr(local_backup, name, str(value))
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(local_backup.shutil, "disk_usage", lambda _: type(usage)(usage.total, usage.used, 16 * 1024**3))
    shutil.copy2(previous, ledger)
    _enter(ledger, 100.0)
    if getattr(request, "param", None) == "recording":
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) "
                       "VALUES('core.audio.recording_enabled','core','true',1,1)")
    copy = update_homecare.take_copy()
    homecare_store.connect(ledger, NEW).close()
    _enter(ledger, 200.0, 300.0)

    entry = {"tag": "v1.1.0", "sha": head, "prev_sha": prev, "schema_bump": False, "at": 150.0, "homecare_backup": copy}
    world = SimpleNamespace(repo=repo, data=data, prev=prev, head=head, ledger=ledger, copy=copy, entry=entry, notices=[],
                            state=lambda: updater.journal_store.load_state(updater.STATE_PATH),
                            at=lambda: _git(repo, "rev-parse", "HEAD").stdout.strip())

    def save(**changes):
        entry.update(changes)
        updater.journal_store.save_state(updater.STATE_PATH, {**updater.journal_store.default_state(), "applied": [entry]})
    world.save = save
    save()
    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    monkeypatch.setattr(service_management, "retire_to_snapshot", lambda *_a, **_k: [])
    for name, value in (("quiesce", lambda: []), ("restart_agents", lambda **_k: []), ("_services_reconcile", lambda: None),
                        ("restart_services", lambda *_a, **_k: None),
                        ("_enqueue_notice", lambda text, **_k: world.notices.append(text) or True)):
        patch_updater(monkeypatch, name, value)
    return world


def _set_aside(world):
    return sorted((world.data / "backups").glob("homecare-rollback-*.db"))


def test_nothing_starts_until_somebody_agrees_to_the_loss(world, updater, monkeypatch, capsys):
    patch_updater(monkeypatch, "quiesce", lambda: pytest.fail("nothing may stop"))
    assert updater.rollback() == 2
    assert "更新後の操作2件" in capsys.readouterr().out
    assert world.state()["applying"] is None and world.state()["executed"] == {}
    assert updater.rollback("rb-1") == 1
    assert world.state()["executed"]["rb-1"]["detail"].count("homecare_loss_not_accepted") == 1
    assert world.at() == world.head and _count(world.ledger) == 3 and not _set_aside(world)


def test_the_ledger_goes_back_with_the_program_and_the_replaced_one_is_kept(world, updater):
    newest = _core(world.ledger)
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 0
    assert world.at() == world.prev and world.state()["applied"] == []
    assert (_core(world.ledger), _count(world.ledger)) == (newest - 1, 1)
    [kept] = _set_aside(world)
    assert (_core(kept), _count(kept)) == (newest, 3)
    assert "更新後の操作2件" in world.notices[-1] and kept.name in world.notices[-1]
    assert mcs_update._rollback_homecare_error(world.entry) is None      # the version before opens it


@pytest.mark.parametrize("damage, code", [
    ("absent", "homecare_copy_not_recorded"), ("bytes", "homecare_copy_changed"), ("version", "homecare_copy_wrong_version")])
def test_a_copy_that_cannot_be_used_refuses_before_anything_stops(world, updater, monkeypatch, damage, code):
    patch_updater(monkeypatch, "quiesce", lambda: pytest.fail("nothing may stop"))
    if damage == "absent":
        world.save(homecare_backup=None)
    elif damage == "bytes":
        _enter(world.copy["path"], 1.0)
    else:
        world.save(homecare_backup=update_homecare.take_copy())         # taken after the migration
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 1
    assert code in world.state()["executed"]["rb-1"]["detail"]
    assert world.at() == world.head and _count(world.ledger) == 3


def _reset_raises(monkeypatch, error):
    run = update_restore._git_out

    def git(args, *rest, **options):
        if args[:2] == ["reset", "--hard"]:
            raise error
        return run(args, *rest, **options)
    monkeypatch.setattr(update_restore, "_git_out", git)


def test_the_newer_program_keeps_its_records_when_the_rollback_fails(world, updater, monkeypatch):
    newest = _core(world.ledger)
    _reset_raises(monkeypatch, update_restore.UpdateError("synthetic reset failure"))
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 1
    assert world.at() == world.head and (_core(world.ledger), _count(world.ledger)) == (newest, 3)


@pytest.mark.parametrize("world", ["recording"], indirect=True)
def test_system_recording_hold_does_not_hide_the_newer_entries_when_reset_fails(world, updater, monkeypatch):
    _reset_raises(monkeypatch, update_restore.UpdateError("synthetic reset failure"))
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 1
    assert world.at() == world.head and _core(world.ledger) == NEWEST
    assert _count(world.ledger) == 3
    assert local_backup.last_homecare_entry(str(world.ledger))[1:] == [300.0, "synthetic.note"]
    assert mcs_util.file_sha256(world.copy["path"]) == world.copy["sha256"]


@pytest.mark.parametrize("world", ["recording"], indirect=True)
@pytest.mark.parametrize("fault", ["journal", "hold"])
def test_failed_preparation_keeps_live_ledger_and_audio_folder_untouched(world, updater, monkeypatch, fault):
    save = update_homecare._journal_set_aside
    reached = []

    def journal(record):
        if record and record["restored_last"][2] == "settings.update":
            reached.append("journal")
            raise OSError("synthetic journal failure")
        save(record)

    if fault == "journal":
        monkeypatch.setattr(update_homecare, "_journal_set_aside", journal)
    else:
        monkeypatch.setattr(homecare_audio, "hold_mark", lambda db: reached.append("hold") or False)
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 1
    assert reached == [fault]
    assert world.at() == world.head and _core(world.ledger) == NEWEST and _count(world.ledger) == 3
    assert mcs_util.file_sha256(world.copy["path"]) == world.copy["sha256"]
    assert not list(world.data.glob(".restore.*"))
    assert not (world.data / "homecare_audio").exists()
    with closing(homecare_store.connect(world.ledger, NEW)) as db:
        assert not homecare_audio.restored(db)
        assert db.execute("SELECT value_json FROM homecare_settings "
                          "WHERE key='core.audio.recording_enabled'").fetchone()[0] == "true"


def test_a_target_that_retains_audio_can_still_receive_its_ledger(world):
    directory = world.data / "homecare_audio"
    directory.mkdir()
    segment = directory / ("c" * 32)
    segment.write_bytes(b"synthetic")
    assert update_restore.rollback_outlook(world.entry)["audio_retention"] is True
    assert update_homecare.plan_restore(world.entry)["error"] is None
    assert segment.read_bytes() == b"synthetic"


def test_a_return_that_fails_too_keeps_and_tells_where_the_records_are(world, updater, monkeypatch):
    _reset_raises(monkeypatch, update_restore.UpdateError("synthetic reset failure"))
    read = local_backup.last_homecare_entry

    def unreadable(path, *, finished=False):
        if finished:
            return read(path, finished=True)
        raise sqlite3.OperationalError("synthetic")
    monkeypatch.setattr(local_backup, "last_homecare_entry", unreadable)
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 1
    [kept] = _set_aside(world)
    assert world.state()["applying"]["homecare_set_aside"]["path"] == str(kept) and kept.name in world.notices[-1]


def test_nobodys_entries_are_given_up_by_an_unattended_rollback(world):
    assert "戻せませんでした" in update_restore._restore_homecare(world.entry, False)
    assert _count(world.ledger) == 3 and not _set_aside(world)
    with pytest.raises(update_restore.UpdateError, match="homecare_loss_not_accepted"):
        update_homecare.restore({**world.entry, "homecare_loss": 1}, lambda *_a, **_k: pytest.fail("more than agreed"))


@pytest.mark.parametrize("installed", ["older", "same"])
def test_an_older_recovery_tool_refuses_before_anything_stops(world, updater, monkeypatch, tmp_path, installed):
    shipped, folder = tmp_path / "shipped", tmp_path / "installed"
    (shipped / "deployment/recovery").mkdir(parents=True)
    folder.mkdir()
    (shipped / "deployment/recovery/mcs_recover.py").write_text("new")
    (folder / "mcs_recover.py").write_text("new" if installed == "same" else "old")
    monkeypatch.setattr(update_restore, "REPO", str(shipped))
    monkeypatch.setattr(update_restore, "_service_paths", lambda: SimpleNamespace(recovery_dir=str(folder)))
    if installed == "same":
        assert update_restore._recovery_tool_error() is None
        return
    patch_updater(monkeypatch, "quiesce", lambda: pytest.fail("nothing may stop"))
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 1
    detail = world.state()["executed"]["rb-1"]["detail"]
    assert "recovery_tool_outdated" in detail and _count(world.ledger) == 3
    assert "照合" in detail and "担当者" in detail and "install.sh" not in detail


def test_a_care_board_that_does_not_start_is_told_but_is_no_failed_rollback(world, updater, monkeypatch):
    patch_updater(monkeypatch, "restart_agents", lambda **_k: ["bootstrap_failed:ai.mcs.local-chat"])
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 0
    assert world.state()["executed"]["rb-1"]["result"] == "rolled_back" and "まちそいを起動できませんでした" in world.notices[-1]


class Died(BaseException):
    """The process ended here."""


def _interrupt(request, world, updater, monkeypatch, *, expected_count=1):
    with pytest.MonkeyPatch.context() as dying:
        _reset_raises(dying, Died())
        with pytest.raises(Died):
            updater.rollback("rb-1", accept_homecare_loss=True)
    assert world.at() == world.head and _count(world.ledger) == expected_count and _core(world.ledger) < NEWEST
    applying = world.state()["applying"]
    assert applying["homecare_set_aside"]["path"] == str(_set_aside(world)[0])
    world.recovery_kind = request.param
    if world.recovery_kind == "updater":
        world.recover = update_restore.put_back_homecare
    else:
        tool = _load()
        monkeypatch.setattr(tool.mcs_recovery_core, "DATA", str(world.data))
        monkeypatch.setattr(tool.mcs_recovery_core, "STATE_PATH", str(world.data / "update_state.json"))
        world.recover = lambda: tool.mcs_recovery_database._put_back_homecare(world.state()["applying"])
    return world


@pytest.fixture(params=["updater", "recovery tool"])
def interrupted(request, world, updater, monkeypatch):
    """The older copy is in place, the program never went back, and one of the two recoveries runs."""
    return _interrupt(request, world, updater, monkeypatch)


@pytest.fixture(params=["updater", "recovery tool"])
def interrupted_with_recording(request, world, updater, monkeypatch):
    return _interrupt(request, world, updater, monkeypatch, expected_count=2)


@pytest.mark.parametrize("world", ["recording"], indirect=True)
@pytest.mark.parametrize("entered", [False, True])
def test_interrupted_recording_hold_counts_only_later_input(world, interrupted_with_recording, entered):
    last = local_backup.last_homecare_entry(str(world.ledger))
    assert last[2] == "settings.update"
    assert world.state()["applying"]["homecare_set_aside"]["restored_last"] == last
    assert (world.data / "homecare_audio" / ".ledger-mark").read_text().strip() == "restored"
    assert mcs_util.file_sha256(world.copy["path"]) == world.copy["sha256"]
    with closing(sqlite3.connect(world.ledger)) as db:
        assert db.execute("SELECT value_json FROM homecare_settings "
                          "WHERE key='core.audio.recording_enabled'").fetchone()[0] == "false"
    assert not list(world.data.glob(".restore.*"))
    if entered:
        _enter(world.ledger, 400.0)
        assert _set_aside(world)[0].name in interrupted_with_recording.recover()
        assert local_backup.last_homecare_entry(str(world.ledger))[1:] == [400.0, "synthetic.note"]
    else:
        assert interrupted_with_recording.recover() == ""
        assert _core(world.ledger) == NEWEST and _count(world.ledger) == 3
        assert local_backup.last_homecare_entry(str(world.ledger))[1:] == [300.0, "synthetic.note"]


@pytest.fixture(params=["updater", "recovery tool"])
def interrupted_without_operations(request, world, updater, monkeypatch):
    """As ``interrupted``, but all that followed the update is a device, which leaves no operation."""
    os.unlink(world.ledger)
    shutil.copy(world.copy["path"], world.ledger)
    with closing(homecare_store.connect(world.ledger, NEW)) as db, homecare_store.transaction(db):
        db.execute("INSERT INTO staff_devices VALUES(?,?,'synthetic','shared',NULL,1,2)", ("9" * 64, "f" * 64))
    return _interrupt(request, world, updater, monkeypatch)


def _devices(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT COUNT(*) FROM staff_devices").fetchone()[0]


@pytest.mark.parametrize("opened", [False, True])
def test_recovery_returns_what_left_no_operation(interrupted_without_operations, opened):
    world = interrupted_without_operations
    assert _devices(world.ledger) == 0
    if opened:
        homecare_store.connect(world.ledger, NEW).close()
    for _ in range(2):                                          # a second pass changes nothing
        assert world.recover() == ""
        assert (_core(world.ledger), _count(world.ledger), _devices(world.ledger)) == (NEWEST, 1, 1)


def test_recovery_tells_where_what_left_no_operation_is_once_the_copy_was_used(interrupted_without_operations):
    world = interrupted_without_operations
    _enter(world.ledger, 400.0)
    assert _set_aside(world)[0].name in world.recover()
    assert _count(world.ledger) == 2 and _devices(world.ledger) == 0


def test_recovery_returns_the_records_of_the_program_that_stayed(interrupted):
    assert interrupted.recover() == "" and _count(interrupted.ledger) == 3
    assert interrupted.recover() == "" and _count(interrupted.ledger) == 3       # a second pass changes nothing


def test_opening_the_older_copy_is_no_entry_and_the_care_board_waits_for_the_return(interrupted, monkeypatch):
    import mcs_local_chat
    assert update_homecare.return_unfinished()
    with pytest.raises(SystemExit, match="まちそいを起動していません"):
        mcs_local_chat.main(["--resident"])
    homecare_store.connect(interrupted.ledger, NEW).close()         # a start before this version held itself
    assert interrupted.recover() == "" and _count(interrupted.ledger) == 3


def test_invalid_json_with_a_readable_backup_directory_holds_only_for_a_kept_ledger(world, updater, interrupted):
    import mcs_local_chat
    (world.data / "update_state.json").write_text("{")
    assert update_homecare.return_unfinished() and not update_homecare.return_unfinished(world.data / "elsewhere.db")
    with pytest.raises(SystemExit, match="自動では復旧しません"):
        mcs_local_chat.main(["--resident"])
    for kept in _set_aside(world):
        kept.unlink()
    assert not update_homecare.return_unfinished()


def test_a_care_board_started_by_hand_waits_for_the_return_but_a_copy_elsewhere_opens(
        interrupted, updater, monkeypatch, tmp_path):
    import mcs_local_chat
    opened = []

    def server(*_args, homecare=None, **_options):
        opened.append(homecare)
        raise ValueError("synthetic stop")
    monkeypatch.setattr(mcs_local_chat, "View", lambda _path: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(mcs_local_chat, "ChatServer", server)
    kept = tmp_path / "restored.db"
    shutil.copy(_set_aside(interrupted)[0], kept)
    alias = tmp_path / "alias.db"
    alias.symlink_to(interrupted.ledger)

    def start(ledger):
        with pytest.raises(SystemExit) as stopped:
            mcs_local_chat.main(["--snapshot", str(tmp_path / "snapshot.db"), "--all-patients",
                                 "--homecare-db", str(ledger), "--homecare-module", "pharmacy"])
        return str(stopped.value)
    for ledger in (interrupted.ledger, alias):
        assert "まちそいを起動していません" in start(ledger)
    assert opened == [] and _core(interrupted.ledger) < NEWEST          # neither opened nor migrated
    start(kept)
    assert opened == [kept]
    state = interrupted.state()                                         # recovery is done
    state["applying"] = None
    updater.journal_store.save_state(updater.STATE_PATH, state)
    start(interrupted.ledger)
    assert opened == [kept, interrupted.ledger]


def test_recovery_never_replaces_a_ledger_somebody_has_used_since(interrupted):
    _enter(interrupted.ledger, 400.0)
    before = hashlib.sha256(interrupted.ledger.read_bytes()).hexdigest()
    assert _set_aside(interrupted)[0].name in interrupted.recover()
    assert hashlib.sha256(interrupted.ledger.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("rollback, program", [(True, "newer"), (False, "newer"), (True, "older")])
def test_the_recovery_pass_puts_records_back_only_under_the_newer_program(world, updater, monkeypatch, rollback, program):
    calls, stayed = [], program == "newer"
    if not stayed:
        _git(world.repo, "reset", "-q", "--hard", world.prev)
    source, target = (world.head, world.prev) if rollback else (world.prev, world.head)
    state = world.state()
    state["applying"] = {"tag": "rollback:v1.1.0" if rollback else "v1.1.0", "sha": target,
                         "prev_sha": source, "at": 1.0, "homecare_set_aside": {"path": "x"},
                         **({"rollback": True, "schema_bump": False} if rollback else {})}
    state["stages"] = [{"stage": "rollback" if rollback else "merge", "at": 1.0}]
    updater.journal_store.save_state(updater.STATE_PATH, state)
    patch_updater(monkeypatch, "_postcheck", lambda *_a: [])
    patch_updater(monkeypatch, "put_back_homecare", lambda: calls.append("put_back") or "")
    patch_updater(monkeypatch, "start_care_board", lambda: calls.append("start") or [])
    updater.recover_interrupted()
    assert calls == (["put_back"] if stayed else []) + ["start"]


@pytest.fixture(params=["updater", "watchdog"])
def recovery_pass(request, updater, rec, monkeypatch):
    """Run either public recovery with the same journal and a finite sequence of Git observations."""
    main = request.param == "updater"
    heads, actions = [], []
    merge = Path(updater.REPO, ".git", "MERGE_HEAD")

    def head():
        value = heads.pop(0)
        if value is None and main:
            raise updater.UpdateError("synthetic unreadable HEAD")
        return value or ""

    def abort(args):
        assert args == ["merge", "--abort"]
        merge.unlink()
        return SimpleNamespace(returncode=0)

    def restart(**_kwargs):
        actions.append("restart")
        return []

    def notice(text, **_kwargs):
        actions.append(text)
        return True

    def unexpected(*_args, **_kwargs):
        pytest.fail("must not reach notice cancellation or service reconciliation")

    if main:
        for name, value in (("_head_sha", head), ("_git", abort), ("_tree_clean", lambda: True),
                            ("_cancel_unsent_notices", unexpected), ("_services_reconcile", unexpected),
                            ("_migrate_log_tail", lambda: None), ("start_care_board", lambda: []),
                            ("restart_agents", restart), ("_enqueue_notice", notice)):
            patch_updater(monkeypatch, name, value)
    else:
        core, services = rec.mcs_recovery_core, rec.mcs_recovery_services
        monkeypatch.setattr(core, "LEDGER", updater.LEDGER)
        monkeypatch.setattr(rec, "_cancel_unsent_notices", unexpected)
        monkeypatch.setattr(services, "_reconcile_membership", unexpected)
        monkeypatch.setattr(core, "_head", head)
        monkeypatch.setattr(core, "_git", abort)
        monkeypatch.setattr(core, "_clean", lambda: True)
        monkeypatch.setattr(services, "_start_care_board", lambda: [])
        monkeypatch.setattr(services, "_restart_drainers", restart)
        monkeypatch.setattr(services, "_restart_services", lambda *_a, **_k: 0)
        monkeypatch.setattr(services, "_notify", notice)
    return SimpleNamespace(recover=updater.recover_interrupted if main else rec.recover,
                           heads=heads, actions=actions, merge=merge, main=main)


@pytest.fixture
def recovery_ledgers(updater, _restore_inputs):
    live = Path(updater.DATA, "homecare.db")
    kept = Path(updater.DATA, "backups", "homecare-rollback-synthetic.db")
    kept.parent.mkdir(exist_ok=True)
    shutil.copyfile(_restore_inputs[1], live)
    _enter(live, 100, 200)
    shutil.copyfile(live, kept)
    homecare_store.connect(kept, NEW).close()
    _enter(kept, 300)
    record = {"path": str(kept), "sha256": mcs_util.file_sha256(kept),
              "restored_last": local_backup.last_homecare_entry(str(live))}
    return live, kept, record


@pytest.mark.parametrize("fault", [OSError, ValueError, None], ids=["read", "malformed", "no-operation"])
def test_failed_set_aside_selection_does_not_consume_the_return(updater, recovery_ledgers, monkeypatch, fault):
    import update_recovery

    live, kept, record = recovery_ledgers
    state = updater.journal_store.default_state()
    state["applying"] = {"sha": OLD_COMMIT, "prev_sha": NEW_COMMIT, "rollback": True,
                         "homecare_set_aside": record, "command_id": "undo"}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    patch_updater(monkeypatch, "_head_sha", lambda: NEW_COMMIT)
    before = Path(updater.STATE_PATH).read_bytes()
    applying = state["applying"].copy()
    with monkeypatch.context() as failed:
        # The journal was readable both at entry and when settling the staging file.
        settle = update_restore._settle_staging

        def settle_then_fail(directory):
            settle(directory)
            read = Mock(side_effect=fault, return_value={"v": 1})
            failed.setattr(updater.journal_store, "read_control_json", read)

        failed.setattr(update_restore, "_settle_staging", settle_then_fail)
        with pytest.raises(updater.UpdateError, match="rollback_journal_unverifiable"):
            update_recovery._put_back_records(applying)
    assert applying == state["applying"] and Path(updater.STATE_PATH).read_bytes() == before
    assert (_count(live), _count(kept)) == (2, 3)
    assert update_recovery._put_back_records(applying)
    assert "homecare_set_aside" not in applying
    assert "homecare_set_aside" not in updater.journal_store.load_state(updater.STATE_PATH)["applying"]
    assert _count(live) == 3 and mcs_util.file_sha256(kept) == record["sha256"]


@pytest.mark.parametrize("abort, final, entered", [
    (False, None, False), (False, "c" * 40, True),
    (True, None, True), (True, "a" * 40, False), (True, "b" * 40, False)])
def test_recovery_rechecks_the_version_before_finishing_with_a_set_aside(
        recovery_pass, updater, recovery_ledgers, capsys, abort, final, entered):
    case = recovery_pass
    live, kept, record = recovery_ledgers
    old, new = "a" * 40, "b" * 40
    state = updater.journal_store.default_state()
    state["applying"] = {"sha": old, "prev_sha": new, "rollback": True, "schema_bump": False,
                         "homecare_set_aside": record, "command_id": "undo"}
    state["executed"]["undo"] = {"result": "failed", "detail": "original"}
    state["attempts"]["v1.1.0"] = {"result": "failed", "at": 1}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    marker, journal = Path(updater.MARKER_PATH), Path(updater.STATE_PATH)
    marker.write_text("held")
    if abort:
        case.merge.parent.mkdir(parents=True, exist_ok=True)
        case.merge.write_text(new)
    if final != new:
        before = journal.read_bytes()
        case.heads.extend([None, new, final])
        assert case.recover() == 1
        assert not case.heads and not case.merge.exists() and not case.actions
        assert marker.read_text() == "held" and journal.read_bytes() == before
        assert not Path(updater.REPORT_PATH).exists()
        assert (_count(live), _count(kept)) == (2, 3)
        output = capsys.readouterr().out
        assert "復旧は完了していません" in output and "mcs_update.py recover" in output
        assert "synthetic" not in output and kept.name not in output
        if entered:
            _enter(live, 400)

    # On an immediate success after abort, or on retry, the final two observations agree.
    case.heads.extend([None, new, new, new])
    assert case.recover() == 0 and not case.heads and not marker.exists() and not case.merge.exists()
    assert updater.journal_store.load_state(journal)["applying"] is None
    assert _count(live) == 3 and mcs_util.file_sha256(kept) == record["sha256"]
    last = local_backup.last_homecare_entry(str(live))
    assert last is not None and last[1] == (400 if entered else 300)
    assert sum(kept.name in action for action in case.actions) == int(entered)
    assert case.actions.count("restart") == 1


OLD_COMMIT, NEW_COMMIT = "a" * 40, "b" * 40
EARLIER_COMMIT, OTHER_COMMIT = "c" * 40, "d" * 40


@pytest.mark.parametrize("fault", ["corrupt", "value"])
def test_unreadable_ledger_keeps_the_set_aside_and_explains_where(updater, recovery_ledgers, monkeypatch, fault):
    live, kept, record = recovery_ledgers
    state = updater.journal_store.default_state()
    state["applying"] = {"sha": OLD_COMMIT, "prev_sha": NEW_COMMIT, "rollback": True, "homecare_set_aside": record}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    if fault == "corrupt":
        live.write_bytes(b"synthetic invalid database")
    else:
        monkeypatch.setattr(homecare_store, "connect_readonly", Mock(side_effect=ValueError("private-failure")))
    paths = (live, kept, updater.STATE_PATH)
    before = [mcs_util.file_sha256(path) for path in paths]
    with pytest.raises(updater.UpdateError, match="^homecare_put_back_failed: .*に残っています") as caught:
        update_restore.put_back_homecare()
    assert kept.name in str(caught.value) and "private-failure" not in str(caught.value)
    assert [mcs_util.file_sha256(path) for path in paths] == before


@pytest.mark.parametrize("fault", ["unreadable", "tenant"])
@pytest.mark.parametrize("consent", [False, True])
def test_unverified_return_holds_the_receipt_without_restarting_or_sending(
        recovery_pass, updater, rec, recovery_ledgers, monkeypatch, capsys, fault, consent):
    live, kept, record = recovery_ledgers
    state = updater.journal_store.default_state()
    state["applying"] = {"sha": OLD_COMMIT, "prev_sha": NEW_COMMIT, "rollback": True, "schema_bump": False,
                         "homecare_set_aside": record, "command_id": "undo"}
    state["executed"]["undo"] = {"result": "failed", "detail": "original"}
    if consent:
        state["applying"].update(schema_bump=True, restore_incomplete=True, backup_path=str(kept))
        state["restore_consent"] = {"report_id": "synthetic"}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    marker = Path(updater.MARKER_PATH)
    marker.write_text("held")
    marker.chmod(0o600)  # The updater verifies the existing marker before retrying a held restore.
    if fault == "tenant":
        import tenant_record
        tenant_record.save(live.parent.parent / tenant_record.NAME, {
            "schema_version": 1, "tenant_id": "a" * 32, "profession": "pharmacy",
            "login_sha256": "e" * 64, "account_id": 42}, new=True)
    elif recovery_pass.main:
        monkeypatch.setattr(homecare_store, "connect_readonly", Mock(side_effect=ValueError("private-failure")))
    else:
        live.write_bytes(b"synthetic invalid database")
    paths = (live, kept, marker, updater.STATE_PATH)
    before = [mcs_util.file_sha256(path) for path in paths]
    recovery_pass.heads.extend([NEW_COMMIT] * 3)
    assert recovery_pass.recover() == 1
    assert not recovery_pass.heads and not recovery_pass.actions
    assert [mcs_util.file_sha256(path) for path in paths] == before
    output = capsys.readouterr().out
    if consent:
        report = updater._last_report()
        assert report["result"] == "restore_consent_blocked"
        assert ("restore_tenant_unverified" if fault == "tenant" else "homecare_put_back_") in report["detail"]
        output += report["detail"]
    else:
        assert ("同じ事業所" if fault == "tenant" else "data/backups/") in output
    assert "private-failure" not in output and kept.name not in output and "git unverifiable" not in output


@pytest.mark.parametrize("first,observed,final,abort,fault", [
    (NEW_COMMIT, None, NEW_COMMIT, False, "unreadable"),
    (NEW_COMMIT, OTHER_COMMIT, OTHER_COMMIT, False, "tenant"),
    (NEW_COMMIT, NEW_COMMIT, OLD_COMMIT, False, "tenant"),
    (NEW_COMMIT, None, NEW_COMMIT, True, "unreadable"),
    (NEW_COMMIT, NEW_COMMIT, NEW_COMMIT, False, "invalid"),
    (None, None, NEW_COMMIT, True, "checkout"),
    (OLD_COMMIT, None, NEW_COMMIT, True, "checkout"),
    (OTHER_COMMIT, None, NEW_COMMIT, True, "checkout"),
])
def test_recovery_keeps_a_failed_return_when_the_checkout_becomes_uncertain(
        recovery_pass, updater, rec, recovery_ledgers, monkeypatch, capsys, first, observed, final, abort, fault):
    live, kept, record = recovery_ledgers
    if fault == "invalid":
        record.pop("restored_last")
    state = updater.journal_store.default_state()
    state["applying"] = {"sha": OLD_COMMIT, "prev_sha": NEW_COMMIT, "rollback": True, "schema_bump": False,
                         "homecare_set_aside": record, "command_id": "undo"}
    state["executed"]["undo"] = {"result": "failed", "detail": "original"}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    marker = Path(updater.MARKER_PATH)
    marker.write_text("held")
    if fault == "tenant":
        import tenant_record
        tenant_record.save(live.parent.parent / tenant_record.NAME, {
            "schema_version": 1, "tenant_id": "a" * 32, "profession": "pharmacy",
            "login_sha256": "e" * 64, "account_id": 42}, new=True)
    elif fault == "unreadable":
        live.write_bytes(b"synthetic invalid database")
    if abort:
        recovery_pass.merge.parent.mkdir(parents=True, exist_ok=True)
        recovery_pass.merge.write_text(NEW_COMMIT)
    board = Mock(return_value=[])
    if recovery_pass.main:
        patch_updater(monkeypatch, "start_care_board", board)
    else:
        monkeypatch.setattr(rec.mcs_recovery_services, "_start_care_board", board)
    paths = (live, kept, marker, updater.STATE_PATH)
    before = [mcs_util.file_sha256(path) for path in paths]
    recovery_pass.heads.extend([first, observed])
    # The updater raises on an unreadable HEAD. The watchdog returns an empty string and reads again.
    if observed is not None or not recovery_pass.main:
        recovery_pass.heads.append(final)
    assert recovery_pass.recover() == 1
    assert not recovery_pass.heads and not recovery_pass.actions
    board.assert_called_once_with()
    assert [mcs_util.file_sha256(path) for path in paths] == before
    assert not Path(updater.REPORT_PATH).exists()
    output = capsys.readouterr().out
    assert output.count("同じ事業所") == int(fault == "tenant")
    assert output.count("data/backups/") == int(fault in ("unreadable", "invalid"))
    assert output.count("復旧は完了していません") == int(fault == "checkout")
    assert kept.name not in output and "synthetic" not in output


@pytest.mark.parametrize("rollback", [True, False])
@pytest.mark.parametrize("first", [NEW_COMMIT, None])
def test_recovery_resumes_when_a_failed_return_succeeds_or_is_no_longer_needed(
        recovery_pass, updater, rec, recovery_ledgers, monkeypatch, capsys, rollback, first):
    import update_recovery

    live, kept, record = recovery_ledgers
    previous, target = (NEW_COMMIT, OLD_COMMIT) if rollback else (OLD_COMMIT, NEW_COMMIT)
    state = updater.journal_store.default_state()
    state["applying"] = {"prev_sha": previous, "sha": target, "rollback": rollback, "schema_bump": False,
                         "homecare_set_aside": record}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    marker = Path(updater.MARKER_PATH)
    marker.write_text("held")
    if recovery_pass.main:
        module, name, error = update_recovery, "put_back_homecare", updater.UpdateError("homecare_put_back_failed")
    else:
        module, name, error = rec.mcs_recovery_database, "_put_back_homecare", OSError("synthetic read failure")
    put_back = Mock(wraps=getattr(module, name), side_effect=[error, DEFAULT] if first else None)
    monkeypatch.setattr(module, name, put_back)
    recovery_pass.heads.extend([first, previous, previous, previous])
    assert recovery_pass.recover() == 0 and not recovery_pass.heads
    assert put_back.call_count == int(first == NEW_COMMIT) + int(rollback)
    assert "復旧は完了していません" not in capsys.readouterr().out
    assert not marker.exists() and updater.journal_store.load_state(updater.STATE_PATH)["applying"] is None
    assert recovery_pass.actions.count("restart") == 1
    assert _count(live) == (3 if rollback else 2) and mcs_util.file_sha256(kept) == record["sha256"]


def _damage_table(path, name):
    """Damage only the selected b-tree so earlier version and audit reads still succeed."""
    with closing(sqlite3.connect(path)) as db:
        page, = db.execute("SELECT rootpage FROM sqlite_master WHERE name=? AND type='table'", (name,)).fetchone()
        size, = db.execute("PRAGMA page_size").fetchone()
    assert page > 1
    with path.open("r+b") as stream:
        stream.seek((page - 1) * size)
        stream.write(bytes(size))


@pytest.mark.parametrize("recovery_pass", ["watchdog"], indirect=True)
@pytest.mark.parametrize("layout,rollback,fault", [
    ("legacy", True, "hash"), ("legacy", True, "staging"),
    ("single", False, "tenant"), ("split", False, "unreadable"),
    ("single", True, "unreadable"), ("split", True, "tenant"), ("single", True, "checkout"),
])
def test_watchdog_preserves_the_return_and_names_the_ledger_problem(
        recovery_pass, updater, rec, recovery_ledgers, monkeypatch, capsys, layout, rollback, fault):
    import tenant_database
    import tenant_record

    live, kept, record = recovery_ledgers
    if fault == "tenant":
        tenant_record.save(live.parent.parent / tenant_record.NAME, {
            "schema_version": 1, "tenant_id": "a" * 32, "profession": "pharmacy",
            "login_sha256": "e" * 64, "account_id": 42}, new=True)
        for path, tenant in ((live, "a" * 32), (kept, "b" * 32)):
            with closing(sqlite3.connect(path)) as db:
                tenant_database.bind(db, "homecare", tenant, "pharmacy")
    elif fault == "unreadable":
        kept.write_bytes(b"synthetic invalid database")
    elif fault == "staging":
        with closing(sqlite3.connect(kept)) as db:
            db.execute("CREATE TABLE unrelated(value INTEGER)")
        _damage_table(kept, "unrelated")
        assert _count(kept) == 3
    record["sha256"] = "0" * 64 if fault == "hash" else mcs_util.file_sha256(kept)
    previous, target = (NEW_COMMIT, OLD_COMMIT) if rollback else (OLD_COMMIT, NEW_COMMIT)
    state = updater.journal_store.default_state()
    state["applying"] = {"prev_sha": previous, "sha": target, "rollback": rollback, "schema_bump": False,
                         "homecare_set_aside": record, "command_id": "job"}
    state["executed"]["job"] = {"result": "failed", "detail": "original"}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    marker = Path(updater.MARKER_PATH)
    marker.write_text("held")
    paths = (live, kept, marker)
    before = [mcs_util.file_sha256(path) for path in paths]
    core = rec.mcs_recovery_core
    monkeypatch.setattr(core, "_head", lambda: "" if fault == "checkout" else NEW_COMMIT)
    monkeypatch.setattr(rec, "_provider_settings_state", lambda **kwargs: layout)
    monkeypatch.setattr(core, "_local_changes_outside", lambda *_: [])
    monkeypatch.setattr(core, "_git", lambda args: SimpleNamespace(
        returncode=int(args[0] == "grep" and layout == "split"), stdout=""))
    assert recovery_pass.recover() == 1 and not recovery_pass.actions
    assert [mcs_util.file_sha256(path) for path in paths] == before
    assert updater.journal_store.load_state(updater.STATE_PATH) == state
    output = capsys.readouterr().out
    assert output.count("同じ事業所") == int(fault == "tenant")
    assert output.count("data/backups/") == int(fault not in ("tenant", "checkout"))
    assert "復旧は完了していません" not in output
    assert "変更なしの対応版" not in output and kept.name not in output and "e" * 64 not in output
    if rollback and layout != "legacy":
        assert core._last_report()["result"] == "provider_rollback_hold"
        assert output.count(rec._HOLD_TEXT["provider_rollback_hold"][0]) == 1
    else:
        assert not Path(updater.REPORT_PATH).exists()


def test_watchdog_distinguishes_an_unreadable_binding_table_from_a_foreign_ledger(rec, tmp_path, monkeypatch):
    live, backup = tmp_path / "data" / "ledger.db", tmp_path / "backup.db"
    for path in (live, backup):
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE artifacts(kind, content, project_id, message_id, model, meta, created_at)")
    _damage_table(backup, "artifacts")
    monkeypatch.setattr(rec.mcs_recovery_core, "LEDGER", str(live))
    error = rec.mcs_recovery_database._restore_db(str(backup))
    assert error == "restore_database_unverifiable"
    assert "読み取れません" in rec._recovery_explanation("rollback db restore: " + error)


@pytest.mark.parametrize("direction", [{}, {"rollback": False}])
def test_forward_recovery_keeps_the_older_ledger_before_merge(recovery_pass, updater, recovery_ledgers, direction):
    live, kept, record = recovery_ledgers
    state = updater.journal_store.default_state()
    state["applying"] = {"prev_sha": OLD_COMMIT, "sha": NEW_COMMIT, "homecare_set_aside": record, **direction}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    recovery_pass.heads.extend([OLD_COMMIT] * 4)
    assert recovery_pass.recover() == 0 and not recovery_pass.heads
    assert updater.journal_store.load_state(updater.STATE_PATH)["applying"] is None
    assert (_count(live), _count(kept)) == (2, 3)
    assert recovery_pass.actions.count("restart") == 1


@pytest.mark.parametrize("older, rollback", [
    (older, flag) for older in (NEW_COMMIT, None, " \t", 7, "abc", "g" * 40, "c" * 64) for flag in (False, True)
] + [(OLD_COMMIT, flag) for flag in ("false", 0, 1, 1.0, None, [], {})])
def test_ambiguous_versions_keep_both_ledgers_on_retry(recovery_pass, updater, recovery_ledgers, rollback, older):
    live, kept, record = recovery_ledgers
    state = updater.journal_store.default_state()
    applying = {"rollback": rollback, "homecare_set_aside": record, "command_id": "job"}
    applying["prev_sha" if rollback else "sha"] = NEW_COMMIT
    if older is not None:
        applying["sha" if rollback else "prev_sha"] = older
    state["applying"] = applying
    state["executed"]["job"] = {"result": "failed", "detail": "original"}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    marker = Path(updater.MARKER_PATH)
    marker.write_text("held")
    paths = (live, kept, marker, Path(updater.STATE_PATH))
    before = [mcs_util.file_sha256(path) for path in paths]
    # A failed first read must not become the classification read. Retry with and without a working terminal.
    for first, closed in [(None, False), (NEW_COMMIT, False), (NEW_COMMIT, True)]:
        output = StringIO()
        if closed:
            output.close()
        # A malformed direction must stop even before the first checkout read.
        valid_direction = type(rollback) is bool
        if valid_direction:
            recovery_pass.heads.extend([first, NEW_COMMIT, NEW_COMMIT])
        with redirect_stdout(output):
            assert recovery_pass.recover() == (1 if valid_direction else 2)
        assert not recovery_pass.heads and not recovery_pass.actions
        if valid_direction:
            assert not Path(updater.REPORT_PATH).exists()
        else:
            report = json.loads(Path(updater.REPORT_PATH).read_text())
            assert (report["result"], report["held"]) == ("rollback_direction_unverified", True)
        assert [mcs_util.file_sha256(path) for path in paths] == before
        if not closed:
            assert ("復旧は完了していません" if valid_direction else "復旧を保留しました") in output.getvalue()


@pytest.mark.parametrize("rollback, previous, target, observed, final", [
    (True, NEW_COMMIT, OLD_COMMIT, OLD_COMMIT, NEW_COMMIT), (True, NEW_COMMIT, OLD_COMMIT, NEW_COMMIT, OLD_COMMIT),
    (False, OLD_COMMIT, NEW_COMMIT, OLD_COMMIT, None), (False, OLD_COMMIT, NEW_COMMIT, OLD_COMMIT, NEW_COMMIT),
    (False, OLD_COMMIT, NEW_COMMIT, NEW_COMMIT, OLD_COMMIT), (False, OLD_COMMIT, OLD_COMMIT, OLD_COMMIT, OLD_COMMIT)])
def test_uncertain_checkout_keeps_the_receipt_and_the_pending_postcheck(
        recovery_pass, updater, rollback, previous, target, observed, final):
    state = updater.journal_store.default_state()
    state["applying"] = {"prev_sha": previous, "sha": target, "rollback": rollback,
                         "homecare_set_aside": {"path": "unused"}, "command_id": "job"}
    state["stages"] = [{"stage": "post_merge"}]
    state["applied"] = [{"sha": previous, "command_id": "prior"}]
    state["executed"] = {"prior": {"result": "applied", "postcheck": "pending"},
                         "job": {"result": "failed", "detail": "original"}}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    recovery_pass.heads.extend([None, observed, final])
    assert recovery_pass.recover() == 1 and not recovery_pass.heads
    assert not recovery_pass.actions and not Path(updater.MARKER_PATH).exists()
    assert not Path(updater.REPORT_PATH).exists()
    assert updater.journal_store.load_state(updater.STATE_PATH) == state


@pytest.mark.parametrize("consent", [False, True])
@pytest.mark.parametrize("merge_pending", [False, True])
def test_uncertain_checkout_preserves_the_restore_freeze(recovery_pass, updater, consent, merge_pending):
    state = updater.journal_store.default_state()
    state["applying"] = {"prev_sha": NEW_COMMIT, "sha": OLD_COMMIT, "rollback": True, "schema_bump": True,
                         "backup_path": str(Path(updater.DATA, "synthetic.db")), "restore_incomplete": True,
                         "homecare_set_aside": {"path": "unused"}, "command_id": "job"}
    state["executed"]["job"] = {"result": "failed", "detail": "original"}
    if consent:
        state["restore_consent"] = {"report_id": "synthetic"}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    if merge_pending:
        recovery_pass.merge.parent.mkdir(parents=True, exist_ok=True)
        recovery_pass.merge.write_text(NEW_COMMIT)
        recovery_pass.heads.append(None)  # A restore hold prohibits aborting the merge to recheck HEAD.
    else:
        recovery_pass.heads.extend([OLD_COMMIT, OLD_COMMIT, None])
    assert recovery_pass.recover() == 1 and not recovery_pass.heads
    assert recovery_pass.merge.exists() == merge_pending
    assert not recovery_pass.actions and Path(updater.MARKER_PATH).exists()
    assert updater.journal_store.load_state(updater.STATE_PATH) == state
    # The updater also treats an unfinished restore in its journal as a writer hold.
    expected = "restore_consent_blocked" if consent or recovery_pass.main else "escalate"
    assert updater._last_report()["result"] == expected


@pytest.mark.parametrize("why", ["healthy", "fresh"])
def test_a_recovery_pass_with_nothing_to_do_leaves_a_stopped_care_board_alone(world, updater, monkeypatch, why):
    if why == "fresh":
        state = world.state()
        state["applying"] = {"tag": "v1.1.0", "sha": world.head, "prev_sha": world.prev, "at": time.time()}
        state["stages"] = [{"stage": "merge", "at": time.time()}]
        updater.journal_store.save_state(updater.STATE_PATH, state)
    patch_updater(monkeypatch, "start_care_board", lambda: pytest.fail("stopped on purpose"))
    assert updater.recover_interrupted(if_stale=True) == 0


def test_the_copy_an_undo_still_needs_outlives_the_rotation(world):
    for _ in range(local_backup.BACKUP_KEEP + 1):
        update_homecare.take_copy()
    (world.data / "update_state.json").write_text("{damaged")
    local_backup.rotate_homecare_preupdate()
    assert len(local_backup._homecare_copies("preupdate")) == local_backup.BACKUP_KEEP + 2     # unknown: nothing removed
    world.save()
    os.rename(world.copy["path"], renamed := str(Path(world.copy["path"]).with_name("homecare-preupdate-20200101-000000-a.db")))
    world.save(homecare_backup={**world.copy, "path": renamed})
    local_backup.rotate_homecare_preupdate()
    kept = local_backup._homecare_copies("preupdate")
    assert kept[0] == renamed and len(kept) == local_backup.BACKUP_KEEP + 1


def test_attachments_the_older_ledger_names_come_back(world):
    body, sha = b"synthetic image", hashlib.sha256(b"synthetic image").hexdigest()
    store = world.data / "homecare_files"
    store.mkdir(mode=0o700)
    rows = [(sha, len(body)), ("0" * 64, 1)]
    archive = world.data / "backups/homecare_files"
    archive.mkdir(mode=0o700, exist_ok=True)
    (archive / sha).write_bytes(body)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(local_backup, "homecare_file_rows", lambda *_a, **_k: rows)
        assert local_backup.restore_homecare_files(world.copy["path"]) == 1          # one is nowhere
    assert (store / sha).read_bytes() == body and os.listdir(store) == [sha]


@pytest.mark.parametrize("record, detail", [
    ({"path": "x", "sha256": "0" * 64}, "homecare_set_aside_invalid"), ("lost", "にありません")])
def test_records_that_cannot_be_returned_say_why(interrupted, updater, record, detail):
    state = interrupted.state()
    via_updater = interrupted.recovery_kind == "updater"
    if record == "lost":
        os.unlink(state["applying"]["homecare_set_aside"]["path"])
        reason = f"^homecare_put_back_failed: .*{detail}" if via_updater else "^homecare_put_back_unverifiable$"
    else:
        state["applying"]["homecare_set_aside"] = record
        updater.journal_store.save_state(updater.STATE_PATH, state)
        reason = f"^{detail}$"

    def file_hashes():
        paths = [interrupted.ledger, updater.STATE_PATH, *_set_aside(interrupted)]
        return {path: mcs_util.file_sha256(path) for path in paths}

    before = file_hashes()
    with pytest.raises(update_restore.UpdateError if via_updater else OSError, match=reason):
        interrupted.recover()
    assert file_hashes() == before
    assert interrupted.state()["applying"]["homecare_set_aside"] == state["applying"]["homecare_set_aside"]
    assert _count(interrupted.ledger) == 1


@pytest.mark.parametrize("program", ["newer", "older"])
def test_the_recovery_tool_returns_the_records_only_under_the_newer_program(world, updater, monkeypatch, program):
    with pytest.MonkeyPatch.context() as dying:
        _reset_raises(dying, Died())
        with pytest.raises(Died):
            updater.rollback("rb-1", accept_homecare_loss=True)
    tool = _load()
    monkeypatch.setattr(tool.mcs_recovery_core, "DATA", str(world.data))
    monkeypatch.setattr(tool.mcs_recovery_core, "STATE_PATH", str(world.data / "update_state.json"))
    monkeypatch.setattr(tool.mcs_recovery_core, "_check_recovery_root", lambda: None)
    monkeypatch.setattr(tool.mcs_recovery_core, "_head", lambda: world.head if program == "newer" else world.prev)
    returned = tool._put_back_records(world.state())
    assert ("homecare_set_aside" not in returned["applying"]) is (program == "newer")
    assert returned == world.state() and _count(world.ledger) == (3 if program == "newer" else 1)


def test_an_older_view_saved_over_the_journal_keeps_where_the_records_are(world, updater):
    kept = {"path": "x", "sha256": "0" * 64, "restored_last": None}
    older = {**world.state(), "applying": {"rollback": True}}
    updater.journal_store.save_state(updater.STATE_PATH, {**older, "applying": {"rollback": True, "homecare_set_aside": kept}})
    update_homecare.keep_set_aside(older)
    assert older["applying"]["homecare_set_aside"] == kept
    updater.journal_store.save_state(updater.STATE_PATH, {**older, "applying": {"rollback": True}})
    update_homecare.keep_set_aside(older)
    assert "homecare_set_aside" not in older["applying"]


def test_a_care_board_that_does_not_start_never_keeps_a_recovery_unfinished(world, updater, monkeypatch):
    _git(world.repo, "reset", "-q", "--hard", world.prev)          # died before the merge moved the program
    state = {**world.state(), "applied": [], "stages": [{"stage": "quiesce", "at": 1.0}],
             "applying": {"tag": "v1.1.0", "sha": world.head, "prev_sha": world.prev, "at": 1.0}}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    patch_updater(monkeypatch, "restart_agents", lambda **_k: ["bootstrap_failed:ai.mcs.local-chat"])
    patch_updater(monkeypatch, "start_care_board", lambda: ["bootstrap_failed:ai.mcs.local-chat"])
    assert updater.recover_interrupted() == 0
    assert world.state()["applying"] is None and world.state()["stages"] == []
    assert "まちそいを起動できませんでした" in world.notices[-1]


@pytest.fixture
def board_down(updater, world, monkeypatch):
    """The care board is installed but launchd never starts it: ``services`` fails unless it is held."""
    runs, real = [], owned_process.run_owned

    def run(argv, *args, **kwargs):
        if argv[-1] != "services":
            return real(argv, *args, **kwargs)
        runs.append(bool(args[1].get(service_contract.CARE_BOARD_HOLD_ENV)))
        return SimpleNamespace(returncode=0 if runs[-1] else 1)
    monkeypatch.delenv(service_contract.CARE_BOARD_HOLD_ENV, raising=False)
    monkeypatch.setattr(owned_process, "run_owned", run)
    failure = ["bootstrap_failed:ai.mcs.local-chat"]
    for name, value in (("_services_reconcile", SERVICES_RECONCILE), ("_prepare_run_log", lambda: None),
                        ("_care_board_plist", lambda: "synthetic.plist"), ("stop_care_board", lambda: None),
                        ("start_care_board", lambda: list(failure)),
                        ("restart_agents", lambda **_k: list(failure))):
        patch_updater(monkeypatch, name, value)
    return runs


def test_services_that_fail_only_for_the_care_board_do_not_fail_the_rollback(world, updater, board_down):
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 0
    assert board_down == [False, True] and world.at() == world.prev and _count(world.ledger) == 1
    assert world.state()["applying"] is None and "まちそいを起動できませんでした" in world.notices[-1]


def test_services_that_fail_for_something_else_still_fail(world, monkeypatch, board_down):
    monkeypatch.setattr(owned_process, "run_owned", lambda *_a, **_k: SimpleNamespace(returncode=1))
    with pytest.raises(update_restore.UpdateError, match="services_failed: exit_1"):
        SERVICES_RECONCILE()
    assert service_contract.CARE_BOARD_HOLD_ENV not in os.environ


def test_a_resumed_update_is_finished_while_the_care_board_stays_down(world, updater, monkeypatch, board_down):
    state = {**world.state(), "applied": [],
             "applying": {"tag": "v1.1.0", "sha": world.head, "prev_sha": world.prev, "at": 1.0},
             "stages": [{"stage": name, "at": 1.0} for name in ("quiesce", "merge", "post_merge")]}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    patch_updater(monkeypatch, "_postcheck", lambda *_a: (
        [] if os.environ.get(service_contract.CARE_BOARD_HOLD_ENV) else ["new_env_error: ai.mcs.local-chat"]))
    updater.recover_interrupted()
    assert board_down == [False, True] and world.state()["applying"] is None
    assert any("まちそいを起動できませんでした" in text for text in world.notices)


def _access(path):
    with closing(sqlite3.connect(path)) as db:
        return (dict(db.execute("SELECT substr(device_key,1,1),mode FROM staff_devices")),
                *(db.execute(f"SELECT {column} FROM {table}").fetchone()[0] for table, column in (
                    ("staff_passkeys", "revoked_at"), ("staff_sessions", "revoked_at"), ("staff_enrollments", "used_at"))))


def test_access_ended_after_the_update_stays_ended_in_the_older_ledger(tmp_path):
    newer, older = tmp_path / "newer.db", tmp_path / "older.db"
    with closing(homecare_store.connect(newer, NEW)) as db, homecare_store.transaction(db):
        db.execute("INSERT INTO staff(staff_id,name,created_at,updated_at) VALUES(1,'合成',1,1)")
        for key in "ab":
            db.execute("INSERT INTO staff_devices(device_key,owner_key,label,mode,staff_id,changed_at)"
                       " VALUES(?,?,'synthetic','personal',1,1)", (key * 64, "f" * 64))
        db.execute("INSERT INTO staff_passkeys(credential_hash,staff_id,rp_id,user_handle,public_key,sign_count,"
                   "backup_eligible,created_at) VALUES(?,1,'rp','handle',?,0,0,1)", ("c" * 64, b"k" * 65))
        db.execute("INSERT INTO staff_sessions(session_hash,staff_id,tailscale_login,created_at,expires_at,device_key)"
                   " VALUES(?,1,'a@example.invalid',1,9e9,?)", ("d" * 64, "a" * 64))
        db.execute("INSERT INTO staff_enrollments(token_hash,staff_id,created_at,expires_at) VALUES(?,1,1,9e9)", ("e" * 64,))
    shutil.copy(newer, older)
    with closing(homecare_store.connect(newer, NEW)) as db:
        homecare_devices.revoke(db, "a" * 64)
        with homecare_store.transaction(db):
            db.execute("UPDATE staff_passkeys SET revoked_at=5")
            db.execute("UPDATE staff_enrollments SET used_at=6")
            db.execute("INSERT INTO staff_devices VALUES(?,?,'synthetic','revoked',NULL,2,7)", ("9" * 64, "f" * 64))
    assert _access(older) == ({"a": "personal", "b": "personal"}, None, None, None)
    update_homecare._carry_access_ends(str(older), str(newer))
    devices, passkey, session, code = _access(older)
    assert devices == {"a": "revoked", "b": "personal", "9": "revoked"}
    assert passkey == 5 and session and code == 6


def test_a_ledger_that_cannot_keep_access_ended_is_not_put_back(world, updater, monkeypatch):
    def fails(*_a):
        raise sqlite3.OperationalError("synthetic")
    monkeypatch.setattr(update_homecare, "_carry_access_ends", fails)
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 1
    assert world.at() == world.head and _count(world.ledger) == 3


@pytest.mark.parametrize("opened", [False, True])
def test_a_resumed_update_records_the_copy_its_older_updater_did_not(world, updater, monkeypatch, opened):
    """The updater before this version died after moving the program; recovery finishes that update."""
    os.unlink(world.ledger)
    shutil.copy(world.copy["path"], world.ledger)
    if opened:                                  # the care board of the new version was started by hand meanwhile
        homecare_store.connect(world.ledger, NEW).close()
    updater.journal_store.save_state(updater.STATE_PATH, {
        **updater.journal_store.default_state(), "stages": [{"stage": "post_merge", "at": 1.0}],
        "applying": {"tag": "v1.1.0", "sha": world.head, "prev_sha": world.prev, "at": 1.0}})
    patch_updater(monkeypatch, "_postcheck", lambda *_a: [])
    assert updater.recover_interrupted() == 0
    [applied] = world.state()["applied"]
    if opened:
        assert applied["homecare_backup"] is None
    else:
        assert update_homecare.copy_error(applied["homecare_backup"], world.prev) is None


def test_the_care_board_waits_while_an_unknown_program_is_checked_out(interrupted):
    (interrupted.repo / "synthetic.txt").write_text("synthetic")
    _git(interrupted.repo, "add", "-A")
    _git(interrupted.repo, "commit", "-qm", "somebody else's version")
    assert update_homecare.return_unfinished()
    assert not update_homecare.newer_program_runs(interrupted.state()["applying"])


def _staff(path, *rows):
    with closing(homecare_store.connect(path, NEW)) as db, homecare_store.transaction(db):
        db.executemany("INSERT INTO staff(staff_id,name,active,admin,tailscale_login,created_at,updated_at)"
                       " VALUES(?,'合成',?,?,?,1,1)", rows)


def _roles(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT staff_id,active,admin,tailscale_login FROM staff ORDER BY staff_id").fetchall()


def test_staff_who_left_or_lost_a_role_since_the_update_do_not_get_it_back(tmp_path):
    newer, older = tmp_path / "newer.db", tmp_path / "older.db"
    before = [(1, 1, 1, "a@example.invalid"), (2, 1, 1, "b@example.invalid"), (3, 1, 0, "c@example.invalid")]
    after = [(1, 1, 1, "b@example.invalid"), (2, 1, 0, "a@example.invalid"), (3, 0, 0, None), (4, 1, 0, "c@example.invalid")]
    _staff(older, *before)
    _staff(newer, *after)
    last = local_backup.last_homecare_entry(str(older))
    update_homecare._carry_access_ends(str(older), str(newer))
    assert _roles(older) == [*after[:3], (4, 0, 0, None)]           # the one who joined since only keeps the number
    assert local_backup.last_homecare_entry(str(older)) == last     # the copy still counts as untouched


def test_a_number_used_since_the_update_never_goes_to_another_person(tmp_path):
    newer, older = tmp_path / "newer.db", tmp_path / "older.db"
    _staff(older, (1, 1, 1, "a@example.invalid"), (2, 1, 0, "b@example.invalid"))
    with closing(homecare_store.connect(older, NEW)) as db, homecare_store.transaction(db):
        db.executemany("INSERT INTO staff_devices(device_key,owner_key,label,mode,staff_id,changed_at)"
                       " VALUES(?,?,'synthetic','personal',?,1)", [("a" * 64, "f" * 64, 1), ("b" * 64, "f" * 64, 2)])
    _enter(older, 100.0)
    shutil.copy(older, newer)
    _staff(newer, (3, 1, 1, "c@example.invalid"))
    with closing(homecare_store.connect(newer, NEW)) as db, homecare_store.transaction(db):
        db.execute("UPDATE staff SET name='合成の新人' WHERE staff_id=3")
        db.execute("UPDATE staff SET active=0 WHERE staff_id=2")
        db.execute("UPDATE staff_devices SET staff_id=3,changed_at=2 WHERE device_key=?", ("a" * 64,))
        db.execute("UPDATE staff_devices SET owner_key=?,changed_at=2 WHERE device_key=?", ("e" * 64, "b" * 64))
    last = local_backup.last_homecare_entry(str(older))
    update_homecare._carry_access_ends(str(older), str(newer))
    assert _roles(older) == [(1, 1, 1, "a@example.invalid"), (2, 0, 0, "b@example.invalid"), (3, 0, 0, None)]
    assert local_backup.last_homecare_entry(str(older)) == last
    with closing(homecare_store.connect(older, NEW)) as db, homecare_store.transaction(db):
        assert db.execute("SELECT name FROM staff WHERE staff_id=3").fetchone()[0] == "合成の新人"
        assert [tuple(row) for row in db.execute("SELECT mode,staff_id FROM staff_devices")] == [("revoked", None)] * 2
        assert db.execute("INSERT INTO staff(name,tailscale_login,created_at,updated_at)"
                          " VALUES('合成の別人','c@example.invalid',3,3)").lastrowid == 4


def test_a_copy_without_any_staff_still_accepts_its_first_administrator(tmp_path):
    newer, older = tmp_path / "newer.db", tmp_path / "older.db"
    _staff(older)
    _staff(newer, (1, 1, 1, "a@example.invalid"))
    update_homecare._carry_access_ends(str(older), str(newer))
    assert _roles(older) == []
    with closing(homecare_store.connect(older, NEW)) as db:
        assert homecare_sessions.issue_enrollment(db, first_admin=True)


def test_what_is_entered_until_the_care_board_stops_is_part_of_the_agreement(world, updater, monkeypatch):
    patch_updater(monkeypatch, "quiesce", lambda: _enter(world.ledger, 400.0))
    journaled, run = [], update_homecare.restore
    monkeypatch.setattr(update_homecare, "restore", lambda *args: (
        journaled.append(world.state()["applying"]["homecare_loss"]), run(*args))[1])
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 0
    assert journaled == [3] and world.at() == world.prev and _count(world.ledger) == 1
    assert "更新後の操作3件" in world.notices[-1] and _count(_set_aside(world)[0]) == 4


@pytest.mark.parametrize("why", ["entered later", "uncounted", "unexpected"])
def test_a_rollback_that_fails_after_the_stop_starts_everything_again(world, updater, monkeypatch, why):
    started = []
    patch_updater(monkeypatch, "restart_agents", lambda **_k: started.append(True) or [])
    if why == "entered later":
        count = update_homecare.count_loss
        monkeypatch.setattr(update_homecare, "count_loss", lambda entry: (count(entry), _enter(world.ledger, 400.0))[0])
    else:
        error = update_homecare.UpdateError("synthetic") if why == "uncounted" else OSError("synthetic")
        monkeypatch.setattr(update_homecare, "count_loss", lambda _entry: (_ for _ in ()).throw(error))
    assert updater.rollback("rb-1", accept_homecare_loss=True) == 1
    detail = world.state()["executed"]["rb-1"]["detail"]
    assert ("homecare_loss_not_accepted" if why == "entered later" else "synthetic") in detail
    assert started == [True] and world.at() == world.head and not _set_aside(world)
    assert _count(world.ledger) == (4 if why == "entered later" else 3)


def test_a_copy_that_would_leave_no_administrator_is_not_used(tmp_path):
    newer, older = tmp_path / "newer.db", tmp_path / "older.db"
    _staff(older, (1, 1, 1, None))
    _staff(newer, (1, 1, 0, None), (2, 1, 1, None))
    with pytest.raises(RuntimeError, match="homecare_no_administrator_left"):
        update_homecare._carry_access_ends(str(older), str(newer))
    assert _roles(older) == [(1, 1, 1, None)]


def test_a_resumed_update_finishes_without_a_copy_it_cannot_take(world, updater, monkeypatch):
    def full():
        raise local_backup.MaintenanceError("backup_disk_low")
    monkeypatch.setattr(local_backup, "preupdate_homecare_backup", full)
    updater.journal_store.save_state(updater.STATE_PATH, {
        **updater.journal_store.default_state(), "stages": [{"stage": "post_merge", "at": 1.0}],
        "applying": {"tag": "v1.1.0", "sha": world.head, "prev_sha": world.prev, "at": 1.0}})
    patch_updater(monkeypatch, "_postcheck", lambda *_a: [])
    assert updater.recover_interrupted() == 0
    assert world.state()["applied"][-1]["homecare_backup"] is None and world.state()["applying"] is None
    assert any("在宅台帳の更新前のコピーを残せませんでした" in text for text in world.notices)


def test_a_missing_attachment_refuses_the_rollback_before_anything_stops(world, monkeypatch):
    monkeypatch.setattr(local_backup, "homecare_file_rows", lambda *_a, **_k: [("0" * 64, 3)])
    assert update_homecare.plan_restore(world.entry)["error"].startswith("homecare_backup_files_failed")
    store = world.data / "homecare_files"
    store.mkdir(mode=0o700)
    (store / ("0" * 64)).write_bytes(b"abc")
    assert update_homecare.plan_restore(world.entry)["error"] is None


@pytest.mark.parametrize("rollback", [True, False])
@pytest.mark.parametrize("first, second, kept, head, held", [
    ("clear", "bad", False, NEW_COMMIT, False),
    ("clear", "bad", True, NEW_COMMIT, True),
    ("clear", "mixed", False, NEW_COMMIT, True),
    ("clear", "mixed", False, OLD_COMMIT, True),
    ("clear", "mixed", False, None, True),
    ("clear", "mixed", True, OLD_COMMIT, True),
    ("aside", "mixed", False, OLD_COMMIT, True),
    ("aside", "next", False, OLD_COMMIT, True),
    ("aside", "next", False, EARLIER_COMMIT, False),
    ("clear", "aside", False, OLD_COMMIT, False),
    ("clear", "aside", False, NEW_COMMIT, True),
    ("clear", "aside", False, "unknown", True),
    ("clear", "aside", False, None, True),
    ("clear", "conflict", False, None, True),
    ("clear", "corrupt_conflict", False, None, True),
])
def test_a_second_journal_read_keeps_the_latest_version_check(monkeypatch, rollback, first, second, kept, head, held):
    def aside(old, new):
        versions = {"rollback": True, "sha": old, "prev_sha": new} if rollback else {"sha": new, "prev_sha": old}
        return {"v": 1, "applying": {**versions, "homecare_set_aside": {"path": "x"}}}

    states = {"clear": {"v": 1}, "bad": {"v": 2}, "aside": aside(OLD_COMMIT, NEW_COMMIT),
              "mixed": {**aside(OLD_COMMIT, NEW_COMMIT), "_corrupt": True}, "next": aside(EARLIER_COMMIT, OLD_COMMIT)}
    conflict = {"tag": "v1.1.0" if rollback else "rollback:v1.1.0", "rollback": rollback}
    states["conflict"] = {"v": 1, "applying": conflict}
    states["corrupt_conflict"] = {**states["conflict"], "_corrupt": True}
    reads = [states[first], states[second]]
    scan = Mock(return_value=kept)
    checkout = Mock(return_value=head, side_effect=update_homecare.UpdateError("synthetic") if head is None else None)
    monkeypatch.setattr(update_homecare.journal_store, "read_control_json", lambda _path: reads.pop(0))
    monkeypatch.setattr(local_backup, "homecare_set_aside_kept", scan)
    monkeypatch.setattr(update_homecare, "_head_sha", checkout)
    assert update_homecare.return_unfinished() is held
    assert not reads
    assert scan.call_count == (1 if second == "bad" else 0)
    assert checkout.call_count == (1 if second in ("aside", "next") else 0)


@pytest.mark.parametrize("resident, unreadable", [(False, False), (False, True), (True, True)])
def test_a_return_lost_just_before_opening_waits_for_a_stable_start(
        updater, _restore_inputs, tmp_path, monkeypatch, resident, unreadable):
    import mcs_local_chat
    ledger = Path(updater.DATA) / "homecare.db"
    shutil.copy(_restore_inputs[1], ledger)
    _enter(ledger, 100.0)
    clear = {"v": 1}
    aside = {"v": 1, "applying": {"rollback": True, "sha": "old", "homecare_set_aside": {"path": "x"}}}
    # The resident checks once before reading its settings. The last read only explains the refusal.
    reads = ([clear, clear] if resident else []) + [aside, None if unreadable else clear, clear]

    def read(_path):
        state = reads.pop(0)
        if state is None:
            raise OSError("synthetic journal read failure")
        return state

    def server(*_args, **_kwargs):
        raise Died

    monkeypatch.setattr(updater.journal_store, "read_control_json", read)
    monkeypatch.setattr(local_backup, "homecare_set_aside_kept", lambda: pytest.fail("already saw the set-aside"))
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda **_kwargs: {})
    monkeypatch.setattr(mcs_local_chat, "remote_access", lambda _cfg: {"tailnet_host": "synthetic.ts.net"})
    monkeypatch.setattr(mcs_local_chat, "board_writable", lambda _cfg: False)
    monkeypatch.setattr(mcs_local_chat, "View", lambda _path: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(mcs_local_chat, "ChatServer", server)
    args = ["--resident"] if resident else ["--snapshot", str(tmp_path / "snapshot.db"), "--all-patients",
                                            "--homecare-db", str(ledger), "--homecare-module", "pharmacy"]
    with pytest.raises(SystemExit, match="元の版へ戻す処理"):
        mcs_local_chat.main(args)
    assert not reads and (_core(ledger), _count(ledger)) == (NEWEST - 1, 1)
    reads.extend([clear] * (4 if resident else 2))
    with pytest.raises(Died):
        mcs_local_chat.main(args)
    assert not reads


@pytest.mark.parametrize("marker, head, kept, held", [
    ({"path": "x"}, "old", False, True),
    ({"path": "x"}, "new", False, True),
    ("invalid", "old", False, True),
    ({}, "old", False, False),
    ({}, "old", True, True),
])
def test_a_corrupt_first_read_checks_the_directory_only_without_a_set_aside(monkeypatch, marker, head, kept, held):
    applying = {"rollback": True, "sha": "old", "prev_sha": "new", "homecare_set_aside": marker}
    read = Mock(return_value={"v": 1, "_corrupt": True, "applying": applying})
    scan = Mock(return_value=kept)
    checkout = Mock(return_value=head)
    monkeypatch.setattr(update_homecare.journal_store, "read_control_json", read)
    monkeypatch.setattr(local_backup, "homecare_set_aside_kept", scan)
    monkeypatch.setattr(update_homecare, "_head_sha", checkout)

    assert update_homecare.return_unfinished() is held
    read.assert_called_once_with(update_homecare.STATE_PATH)
    assert scan.call_count == (0 if marker else 1)
    checkout.assert_not_called()


@pytest.mark.parametrize("resident", [False, True])
@pytest.mark.parametrize("first, damaged, head", [
    (None, "lost_flag", "new"),                  # already corrupt on the first read
    ("rollback", "lost_flag", "new"),
    ("update", "added_flag", "new"),
    ("rollback", "added_flag", "new"),           # same direction, versions swapped
    ("update", "lost_flag", "new"),
    ("rollback", "rollback", "old"),             # even a plausible match cannot prove the version
    ("update", "update", "old"),
])
def test_a_corrupt_set_aside_blocks_opening_until_a_stable_retry(
        updater, _restore_inputs, tmp_path, monkeypatch, resident, first, damaged, head):
    import mcs_local_chat
    ledger, kept = Path(updater.DATA, "homecare.db"), tmp_path / "kept.db"
    for path in (ledger, kept):
        shutil.copyfile(_restore_inputs[1], path)
    _enter(kept, 100.0)
    versions = {"rollback": {"rollback": True, "sha": "old", "prev_sha": "new"},
                "update": {"sha": "new", "prev_sha": "old"},
                "lost_flag": {"sha": "old", "prev_sha": "new"},
                "added_flag": {"rollback": True, "sha": "new", "prev_sha": "old"}}
    applying = {**versions[damaged], "homecare_set_aside": {"path": str(kept)}}
    updater.journal_store.save_state(updater.STATE_PATH, {"v": 1, "_corrupt": True, "applying": applying})
    paths = (ledger, kept, updater.STATE_PATH)
    before = [mcs_util.file_sha256(path) for path in paths]

    # The resident passes its settings check. Read the damaged file for the decision and its explanation.
    clear = {"v": 1}
    earlier: list[dict] = [clear, clear] if resident else []
    if first:
        earlier.append({"v": 1, "applying": versions[first]})
    expected_reads = len(earlier) + 2
    read_file = updater.journal_store.read_control_json
    read = Mock(side_effect=lambda path: earlier.pop(0) if earlier else read_file(path))
    checkout = Mock(return_value=head)
    monkeypatch.setattr(updater.journal_store, "read_control_json", read)
    monkeypatch.setattr(local_backup, "homecare_set_aside_kept", lambda: pytest.fail("already saw the set-aside"))
    monkeypatch.setattr(update_homecare, "_head_sha", checkout)
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda **_kwargs: {})
    monkeypatch.setattr(mcs_local_chat, "remote_access", lambda _cfg: {"tailnet_host": "synthetic.ts.net"})
    monkeypatch.setattr(mcs_local_chat, "board_writable", lambda _cfg: False)
    monkeypatch.setattr(mcs_local_chat, "View", lambda _path: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(homecare_store, "connect", lambda *_a, **_k: pytest.fail("opened the ledger"))
    server = Mock(side_effect=Died)
    monkeypatch.setattr(mcs_local_chat, "ChatServer", server)
    args = ["--resident"] if resident else ["--snapshot", str(tmp_path / "snapshot.db"), "--all-patients",
                                            "--homecare-db", str(ledger), "--homecare-module", "pharmacy"]
    with pytest.raises(SystemExit, match="自動では復旧しません"):
        mcs_local_chat.main(args)
    server.assert_not_called()
    checkout.assert_not_called()
    assert read.call_count == expected_reads and not earlier
    assert [mcs_util.file_sha256(path) for path in paths] == before

    updater.journal_store.save_state(updater.STATE_PATH, clear)
    read.reset_mock()
    with pytest.raises(Died):
        mcs_local_chat.main(args)
    assert read.call_count == (4 if resident else 2)
    assert server.call_args.kwargs["homecare"] == ledger


@pytest.mark.parametrize("versions, head, held", [
    ({"prev_sha": OLD_COMMIT}, OLD_COMMIT, True),
    ({"prev_sha": OLD_COMMIT, "sha": "abc"}, OLD_COMMIT, True),
    ({"prev_sha": OLD_COMMIT, "sha": "z" * 40}, OLD_COMMIT, True),
    ({"prev_sha": OLD_COMMIT, "sha": "c" * 64}, OLD_COMMIT, True),
    ({"prev_sha": "a" * 64, "sha": "b" * 64}, "a" * 64, False),
    ({"rollback": True, "sha": OLD_COMMIT}, OLD_COMMIT, True),
    ({"prev_sha": OLD_COMMIT, "sha": OLD_COMMIT}, OLD_COMMIT, True),
    ({"prev_sha": OLD_COMMIT, "sha": " \t"}, OLD_COMMIT, True),
    ({"rollback": True, "prev_sha": 7, "sha": OLD_COMMIT}, OLD_COMMIT, True),
    ({"prev_sha": OLD_COMMIT, "sha": NEW_COMMIT}, OTHER_COMMIT, True),
    ({"prev_sha": OLD_COMMIT, "sha": NEW_COMMIT}, OLD_COMMIT, False),
    ({"rollback": False, "prev_sha": OLD_COMMIT, "sha": NEW_COMMIT}, OLD_COMMIT, False),
    ({"rollback": True, "prev_sha": NEW_COMMIT, "sha": OLD_COMMIT}, OLD_COMMIT, False),
] + [({"rollback": flag, "prev_sha": OLD_COMMIT, "sha": NEW_COMMIT}, NEW_COMMIT if flag else OLD_COMMIT, True)
     for flag in ("false", 0, 1, 1.0, None, [], {})])
def test_a_readable_set_aside_must_identify_the_older_program(monkeypatch, versions, head, held):
    state = {"v": 1, "applying": {**versions, "homecare_set_aside": {"path": "x"}}}
    calls = []
    monkeypatch.setattr(update_homecare.journal_store, "read_control_json", lambda _path: calls.append("read") or state)
    monkeypatch.setattr(update_homecare, "_head_sha", lambda: calls.append("HEAD") or head)
    monkeypatch.setattr(local_backup, "homecare_set_aside_kept", lambda: pytest.fail("already saw the set-aside"))
    assert update_homecare.return_unfinished() is held
    assert calls == (["read", "read", "HEAD"] if type(versions.get("rollback", False)) is bool else ["read"])


@pytest.mark.parametrize("mode, versions", [
    ("resident", {"prev_sha": NEW_COMMIT, "sha": OLD_COMMIT, "rollback": 0}),
    ("manual", {"prev_sha": NEW_COMMIT}),
    ("alias", {"prev_sha": OLD_COMMIT, "sha": NEW_COMMIT, "rollback": "false"}),
])
def test_a_deferred_recovery_also_stops_the_board_before_it_opens_the_ledger(
        recovery_pass, updater, recovery_ledgers, tmp_path, monkeypatch, mode, versions):
    import mcs_local_chat
    ledger, kept, record = recovery_ledgers
    state = {"v": 1, "applying": {**versions, "homecare_set_aside": record}}
    updater.journal_store.save_state(updater.STATE_PATH, state)
    paths = (ledger, kept, updater.STATE_PATH)
    before = [mcs_util.file_sha256(path) for path in paths]
    if mode == "manual":  # Missing version. The two other cases have invalid directions.
        recovery_pass.heads.extend([NEW_COMMIT] * 3)
    assert recovery_pass.recover() == (1 if mode == "manual" else 2)
    assert not recovery_pass.heads and not recovery_pass.actions

    # Let the resident pass its settings check. The last read only selects the refusal message.
    earlier = [{"v": 1}, {"v": 1}] if mode == "resident" else []
    read_file = updater.journal_store.read_control_json
    read = Mock(side_effect=lambda path: earlier.pop(0) if earlier else read_file(path))
    checkout = Mock(return_value=NEW_COMMIT)
    monkeypatch.setattr(updater.journal_store, "read_control_json", read)
    monkeypatch.setattr(update_homecare, "_head_sha", checkout)
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda **_kwargs: {})
    monkeypatch.setattr(mcs_local_chat, "remote_access", lambda _cfg: {"tailnet_host": "synthetic.ts.net"})
    monkeypatch.setattr(mcs_local_chat, "board_writable", lambda _cfg: False)
    monkeypatch.setattr(mcs_local_chat, "View", lambda _path: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(homecare_store, "connect", lambda *_a, **_k: pytest.fail("opened the ledger"))
    monkeypatch.setattr(mcs_local_chat, "ChatServer", Mock(side_effect=Died))
    if mode == "alias":
        alias = tmp_path / "alias.db"
        alias.symlink_to(ledger)
        ledger = alias
    args = ["--resident"] if mode == "resident" else [
        "--snapshot", str(tmp_path / "snapshot.db"), "--all-patients",
        "--homecare-db", str(ledger), "--homecare-module", "pharmacy"]
    with pytest.raises(SystemExit, match="元の版へ戻す処理"):
        mcs_local_chat.main(args)
    if mode == "manual":
        checkout.assert_called_once_with()
    else:
        checkout.assert_not_called()
    assert read.call_count == {"resident": 4, "manual": 3, "alias": 2}[mode]
    assert [mcs_util.file_sha256(path) for path in paths] == before


LOST = object()         # the journal no longer has the field


def _with(record, **fields):
    return {key: value for key, value in {**record, **fields}.items() if value is not LOST}


@pytest.mark.parametrize("tag, flag, older", [
    ("rollback:v1.1.0", True, "sha"), ("v1.1.0", True, None), (LOST, True, "sha"),
    ("candidate:" + NEW_COMMIT, True, None),
    ("v1.1.0", LOST, "prev_sha"), ("v1.1.0", False, "prev_sha"), (LOST, LOST, "prev_sha"),
    ("rollback:v1.1.0", LOST, None), ("rollback:v1.1.0", False, None),
    *[("v1.1.0", flag, None) for flag in ("false", 0, 1, None, [], {})],
])
def test_only_a_journal_that_agrees_with_itself_names_the_older_program(monkeypatch, tag, flag, older):
    applying = _with({"sha": OLD_COMMIT, "prev_sha": NEW_COMMIT, "homecare_set_aside": {"path": "x"}},
                     tag=tag, rollback=flag)
    monkeypatch.setattr(update_homecare.journal_store, "read_control_json", lambda _path: {"v": 1, "applying": applying})
    for name, other in (("sha", "prev_sha"), ("prev_sha", "sha")):
        monkeypatch.setattr(update_homecare, "_head_sha", lambda name=name: applying[name])
        assert update_homecare.return_unfinished() is (name != older)
        assert update_homecare.newer_program_runs(applying) is (other == older)
    assert _load()._direction_clear(applying) is update_homecare.journal_store.direction_clear(applying) is (older is not None)


@pytest.mark.parametrize("engine", ["updater", "watchdog"])
@pytest.mark.parametrize("flag, exchanged, program", [
    (LOST, True, "newer"), (False, True, "newer"), (0, True, "newer"), (LOST, True, "older"), (False, True, "older"),
    (LOST, False, "newer"), (False, False, "newer"),
    (True, True, "newer"), (True, True, "older"), (True, False, "older")])
def test_a_rollback_whose_direction_was_lost_is_left_alone_and_its_ledger_unopened(
        world, updater, tmp_path, monkeypatch, engine, flag, exchanged, program):
    import mcs_local_chat
    with pytest.MonkeyPatch.context() as dying:
        _reset_raises(dying, Died())
        with pytest.raises(Died):
            updater.rollback("rb-1", accept_homecare_loss=True)
    if program == "older":
        _git(world.repo, "reset", "-q", "--hard", world.prev)
    state = world.state()
    assert state["applying"]["tag"] == "rollback:v1.1.0" and state["applying"]["rollback"] is True
    if flag is True:  # The tag alone now claims the opposite direction.
        state["applying"]["tag"] = "v1.1.0"
    state["applying"] = _with(state["applying"], rollback=flag, **({} if exchanged else {"homecare_set_aside": LOST}))
    updater.journal_store.save_state(updater.STATE_PATH, state)
    Path(updater.MARKER_PATH).write_text("synthetic writer hold")
    Path(updater.MARKER_PATH).chmod(0o600)
    kept = [world.ledger, _set_aside(world)[0], Path(updater.STATE_PATH), Path(updater.MARKER_PATH)]
    before = [mcs_util.file_sha256(str(path)) for path in kept]
    checkout, notices, started = world.at(), list(world.notices), []

    def forbidden(*_args, **_kwargs):
        pytest.fail("the journal does not tell which operation to finish")
    if engine == "updater":
        recover = updater.recover_interrupted
        for name in ("put_back_homecare", "restart_agents", "_remove_marker"):
            patch_updater(monkeypatch, name, forbidden)
        patch_updater(monkeypatch, "start_care_board", lambda: started.append("board") or [])
    else:
        tool = _load()
        recover = tool.recover
        for name in ("DATA", "REPO", "LEDGER", "STATE_PATH", "UPDATE_LOCK", "RUN_LOCK", "MARKER_PATH", "REPORT_PATH"):
            patch_lifecycle_lookup(monkeypatch, tool, name, getattr(updater, name))
        patch_lifecycle_lookup(monkeypatch, tool, "_settings_migration_pending", lambda: False)
        patch_lifecycle_lookup(monkeypatch, tool, "_release_scope", lambda _path: nullcontext())
        for name in ("_put_back_homecare", "_restart_drainers", "_remove_marker", "_notify"):
            patch_lifecycle_lookup(monkeypatch, tool, name, forbidden)
        monkeypatch.setattr(tool.mcs_recovery_services, "_start_care_board", lambda: started.append("board"))
    for _ in range(2):
        assert recover() == 2
    report = json.loads(Path(updater.REPORT_PATH).read_text())
    assert (report["result"], report["held"]) == ("rollback_direction_unverified", True)
    assert not started
    assert [mcs_util.file_sha256(str(path)) for path in kept] == before
    assert world.at() == checkout and world.notices == notices
    assert update_homecare.return_unfinished()

    monkeypatch.setattr(mcs_local_chat, "View", lambda _path: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(mcs_local_chat, "ChatServer", forbidden)
    monkeypatch.setattr(homecare_store, "connect", forbidden)
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda **_kwargs: {})
    monkeypatch.setattr(mcs_local_chat, "remote_access", lambda _cfg: {"tailnet_host": "synthetic.ts.net"})
    alias = tmp_path / "alias.db"
    alias.symlink_to(world.ledger)
    by_hand = ["--snapshot", str(tmp_path / "snapshot.db"), "--all-patients", "--homecare-module", "pharmacy", "--homecare-db"]
    read_file, earlier = updater.journal_store.read_control_json, []
    monkeypatch.setattr(updater.journal_store, "read_control_json",
                        lambda path: earlier.pop(0) if earlier else read_file(path))
    for args, writable, clear in ((["--resident"], False, 0), (["--resident"], False, 2), (["--resident"], True, 2),
                                  ([*by_hand, str(world.ledger)], False, 0), ([*by_hand, str(alias)], False, 0)):
        monkeypatch.setattr(mcs_local_chat, "board_writable", lambda _cfg, writable=writable: writable)
        earlier.extend([{"v": 1}] * clear)      # the resident's first check, before it reads its settings
        with pytest.raises(SystemExit, match="元の版へ戻す処理"):
            mcs_local_chat.main(args)
        assert not earlier
    assert [mcs_util.file_sha256(str(path)) for path in kept] == before
