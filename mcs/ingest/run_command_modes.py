"""実行ロックを取った後の限定モード（復元同意・操作コマンドの取込み・閲覧用データの公開）を実行する。"""
import json
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import collection_diagnostics
import command_drain
import maintenance
import run_snapshot_gate
import snapshots
import writer_lock
from ledger import Ledger
from mcs_util import CONF_PATH, DB, HOME, load_config
from run_stage_budget import RUN_DEADLINE_S, _run_stage
from writer_lock import RUN_LOCK, UPDATE_MARKER_NAME

# canonical run-lock path lives in writer_lock; the command worker yields
# and retakes the same lock the entry point acquired
LOCKFILE = RUN_LOCK

# The independent publisher releases the writer for the copy and validation.
# A long copy must not consume the validator's budget, and a collection that
# started during verification can hold the writer for a full tick.
SNAPSHOT_REACQUIRE_S = RUN_DEADLINE_S
SNAPSHOT_PUBLISH_WINDOW_S = (snapshots.SNAPSHOT_COPY_LIMIT_S + snapshots.SNAPSHOT_VERIFY_TIMEOUT_S
                             + snapshots.SNAPSHOT_VERIFY_EXTRA_MAX_S + SNAPSHOT_REACQUIRE_S
                             + snapshots.SNAPSHOT_WORK_TAIL_S)


def commands_idle() -> bool:
    """Whether a commands-only run would find nothing to do, read before the run lock:
    no update marker, a ledger another process already holds open, no queued
    data/cmd or data/cmd_int file, no restore marker or writer hold, the
    published notification flags already current, and the periodic recovery (with
    the card GC and snapshot retry that ride on the same pass) run within
    RECOVER_INTERVAL_S. Any doubt answers False and the run takes the lock as before.
    Nothing is consumed here: a command queued after this read is drained by the
    next run (launchd starts one every few seconds and on each cmd_int change)."""
    import notify_spool
    root = os.path.join(HOME, "data")
    try:
        # An update or restore window owns the ledger files: the locked pass
        # stands down there, and a read without live sidecars would create them.
        if (os.path.lexists(os.path.join(root, UPDATE_MARKER_NAME))
                or not os.path.exists(DB + "-wal")):
            return False
        for directory in (command_drain.CMD_DIR, notify_spool.notify_dirs(root)["cmd_int"]):
            if any(name.endswith(".json") for name in os.listdir(directory)):
                return False
        if (notify_spool.restore_pending(root) is not None
                or notify_spool.restore_writer_hold(root) is not None
                or not notify_spool.notify_flags_current(load_config(CONF_PATH), root)):
            return False
        with closing(sqlite3.connect(Path(DB).resolve().as_uri() + "?mode=ro",
                                     uri=True, timeout=0)) as db:
            row = db.execute("SELECT last_run_at FROM notify_recovery_state "
                             "WHERE singleton=1").fetchone()
    except Exception:
        return False
    last = row[0] if row else None
    return (type(last) in (int, float)
            and 0 <= time.time() - last < notify_spool.RECOVER_INTERVAL_S)


def _consent_store():
    """The handle the consent drain writes its receipt through. A held
    rollback runs the OLD tree against the NEWER-schema DB, which Ledger
    refuses (preflight) and which must not be migrated while the loss
    report stands — so an existing DB is opened bare: the receipt only
    needs command_receipts (apply_command checks its schema floor)."""
    try:
        con = sqlite3.connect(Path(DB).resolve().as_uri() + "?mode=rw",
                              uri=True, timeout=30)
    except sqlite3.OperationalError:
        if os.path.lexists(DB):
            raise
        return Ledger(DB)   # no DB yet: nothing to protect from migration
    try:
        con.row_factory = sqlite3.Row
        for pragma in ("foreign_keys=ON", "busy_timeout=30000", "fullfsync=ON"):
            con.execute("PRAGMA " + pragma)
    except BaseException:
        con.close()
        raise
    # shortcut: assumes command_receipts keeps its 7 columns in newer schemas;
    # if that table ever changes, bind consent to a DB-external receipt.
    return SimpleNamespace(db=con, close=con.close)


@dataclass
class _ModeLock:
    """Own the current run lock, including the gap when a queued tick can run."""

    fd: int | None

    def close(self):
        if self.fd is not None:
            fd, self.fd = self.fd, None
            os.close(fd)

    def yield_to_collector(self, budget, code_stamp):
        self.close()
        with writer_lock.capture_writer_refusal() as diagnostic:
            self.fd = writer_lock.wait_run_lock(
                LOCKFILE, wait_s=min(30.0, budget), expected_code_stamp=code_stamp,
                marker_path=os.path.join(HOME, "data", UPDATE_MARKER_NAME))
        if self.fd is None:
            return diagnostic.get("writer_reason", "run_lock_busy")
        return None


def _run_locked_mode(lock_fd, open_store, action, *args):
    """Close the store before the lock on every exit, including interrupted output."""
    with closing(_ModeLock(lock_fd)) as lock:
        try:
            ledger = open_store()
        except Exception:
            lock.close()
            print(json.dumps({"ok": False, "error": "ledger_init_failed"}))
            return 1
        with closing(ledger):
            try:
                result = action(ledger, lock, *args)
                output = json.dumps(result, ensure_ascii=False)
            except Exception as error:
                # Never expose exception text, which can contain paths or user data.
                result = {"ok": False, "error": f"crash:{type(error).__name__}",
                          "crash_site": collection_diagnostics.crash_site(error)}
                output = json.dumps(result)
            print(output)
            return 0 if result["ok"] else 1


def _consent_only(lock_fd, commands_only=False) -> int:
    """Tick while a schema-bump DB replace awaits human consent: drain
    ONLY the ops.restore_approve channel (drain_commands defers every
    other file while the marker stands). No adapter, no ingest, no
    reconcile — nothing may write a table the loss report counts."""
    # Call _consent_store here (not by reference): ci/gates.py writer_lock traces
    # the Ledger site to this caller, whose callers hold the run lock.
    return _run_locked_mode(lock_fd, lambda: _consent_store(), _drain_consent, commands_only)


def _drain_consent(ledger, _lock, commands_only):
    result = {"ok": True, "restore_consent_hold": True,
              "commands": 0, "errors": []}
    try:
        command_drain.drain_commands(ledger, result, consent_only=True)
        result["commands"] = result.get("command_commands", 0)
        # The receipt may predate this tick (an earlier spawn lost the
        # run.lock race). Re-check the bound consent directly — when a
        # matching receipt exists, relaunch the updater so the held
        # restore converges without waiting for the periodic check.
        import notify_spool
        marker = notify_spool.restore_awaiting_consent(
            os.path.join(HOME, "data"))
        if marker and marker.get("backup_path") and (result["commands"] or not commands_only):
            import restore_evidence
            try:
                report = restore_evidence.create_loss_report(
                    live_path=DB, backup_path=marker["backup_path"],
                    report_path=os.path.join(HOME, "data", "restore_report.json"))
                if restore_evidence.find_restore_consent(report, live_path=DB) is not None:
                    import update_launch
                    update_launch.spawn_detached(
                        root=HOME, data_dir=os.path.join(HOME, "data"),
                        hermes_wrapper=update_launch.HERMES_WRAPPER,
                        environment=os.environ)
            except restore_evidence.RestoreApproverUnverified:
                result["errors"].append("developer_unverified")
            except Exception:
                result["errors"].append("consent_respawn_failed")
    except Exception as e:
        result["ok"] = False
        result["errors"].append(f"cmd:{type(e).__name__}")
    return result


def _spawn_snapshot_publish() -> bool:
    """Start the independent snapshot publisher without tying it to this interactive pass."""
    try:
        import subprocess
        import sys
        import update_launch
        from run_log_install import current_helper, helper_path
        data_dir = os.path.join(HOME, "data")
        helper = current_helper(HOME, installed=helper_path)
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_check.py")
        env = update_launch.launch_environment(os.environ, detached=True)
        subprocess.Popen(
            [sys.executable, "-I", helper, "exec", "--data-dir", data_dir, "--",
             sys.executable, script, "--json", "--snapshot-only"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=env, close_fds=True, start_new_session=True)
        return True
    except Exception:
        return False


def _snapshot_result(ledger, result, state, dirty):
    import notify_cards
    result["snapshot"] = state is not None and state != "retry_deferred"
    result["snapshot_state"] = state
    if state == "retry_deferred":
        timing = snapshots.last_timing()
        result["snapshot_retry_reason"] = timing.get("retry_reason")
        result["snapshot_retry_after_s"] = timing.get("retry_after_s")
    elif state == "published":
        result["snapshot_timing"] = snapshots.last_timing()
        if dirty:
            notify_cards.clear_snapshot_dirty(ledger, dirty)
    elif state is None:
        result["snapshot_failure"] = snapshots.last_failure()
        result["ok"] = False
        result["errors"].append("snapshot_publish_failed")


def _snapshot_only(lock_fd, deadline) -> int:
    """Publish a commands snapshot in a process independent of interactive command intake."""
    return _run_locked_mode(lock_fd, lambda: Ledger(DB), _publish_snapshot, deadline)


def _publish_snapshot(ledger, lock, deadline):
    import notify_cards
    result = {"ok": True, "errors": []}
    gate_state = {"allowed": False, "attempted": False}
    try:
        db_baseline = run_snapshot_gate._db_identity(ledger)
        dirty = notify_cards.snapshot_dirty(ledger)
        state = maintenance.refresh_snapshot(
            DB, dirty=bool(dirty), deadline=deadline, commands_retry=True,
            verification_context=run_snapshot_gate._verification_context_factory(
                ledger, lock.fd, gate_state, db_baseline, reacquire_s=SNAPSHOT_REACQUIRE_S))
        _snapshot_result(ledger, result, state, dirty)
        if state == "published" and "reacquire_s" in gate_state:
            result["snapshot_timing"]["reacquire_s"] = gate_state["reacquire_s"]
    except run_snapshot_gate._SnapshotGateUnverified as error:
        run_snapshot_gate._record_gate_failure(result, gate_state)
        failure = snapshots.last_failure()
        if (gate_state.get("reason") == "run_lock_timeout"
                and isinstance(error.__cause__, writer_lock.RunLockLost)
                and failure.get("reason") is None):
            result["snapshot_state"] = "deferred"
            result["snapshot_deferred"] = "run_lock_contention"
            return result
        if failure:
            result["snapshot_failure"] = failure
        result["ok"] = False
        result["errors"].append("snapshot_gate_unverified")
    return result


def _commands_only(lock_fd, deadline, code_stamp) -> int:
    """Interactive-notification command worker: drains data/cmd (shared
    queue — operator card_resolve lives there) and data/cmd_int, repairs
    published state, and starts the independent snapshot publisher when it
    would copy now (maintenance.commands_publish_due).
    Deliberately no adapter, no auth, no
    ingest, no derive, no notify_flush run, no health write — it exists so
    a card interaction never waits a whole tick (RC05/RC20).

    ``code_stamp`` is the source identity the entry point stamped before
    its imports; the housekeeping reacquire refuses any other generation."""
    return _run_locked_mode(lock_fd, lambda: Ledger(DB), _run_commands, deadline, code_stamp)


def _run_commands(ledger, lock, deadline, code_stamp):
    import notify_spool
    result = {"ok": True, "commands": 0, "errors": []}
    root = os.path.join(HOME, "data")
    cfg = load_config(CONF_PATH)
    db_baseline = run_snapshot_gate._db_identity(ledger)
    notify_spool.ensure_dirs(root)
    if notify_spool.restore_awaiting_consent(root) is not None:
        # schema-bump DB replace held for human consent — freeze
        # every writer except the consent drain so the approved
        # loss report cannot drift (drain_commands itself is
        # consent-only even if the marker changes during the drain)
        command_drain.drain_commands(ledger, result, consent_only=True)
        result["restore_consent_hold"] = True
        return result
    _drain_command_queues(ledger, result, cfg, root, deadline)

    # Command priority ends here: the rest is housekeeping (flag
    # republish, GC, snapshot) that a queued tick may safely precede.
    # Yield the run lock once so such a tick is not starved by the
    # frequent commands passes; the reacquire wait is bounded and a
    # busy lock only defers idempotent cleanup to the next pass.
    yield_budget = deadline - time.monotonic()
    if yield_budget > 0:
        reason = lock.yield_to_collector(yield_budget, code_stamp)
        if lock.fd is None:
            result["housekeeping_deferred"] = reason
            return result
        if run_snapshot_gate._db_identity(ledger) != db_baseline or notify_spool.restore_writer_hold(root) is not None:
            result["housekeeping_deferred"] = "writer_state_changed"
            return result
    _command_housekeeping(ledger, result, cfg, root, deadline)
    return result


def _drain_command_queues(ledger, result, cfg, root, deadline):
    """Apply regular commands before interactive receipts and their follow-ups."""
    import notify_card_maintenance
    import notify_cmds
    import notify_spool
    # startup/periodic recovery: missing spec files, flags,
    # stale-claim visibility — before any command is applied
    _run_stage(result, "cmd_recover", deadline, notify_spool.recover, ledger, cfg, result, required=True)
    # a DB restore holds all send grants until the journal-vs-DB
    # reconcile finishes — run it before draining new commands
    if notify_spool.restore_pending(root) is not None:
        try:
            import notify_reconcile
            rep = notify_reconcile.reconcile_after_restore(
                ledger, cfg)
            result["restore_reconcile"] = rep["counts"]
        except Exception as e:
            result["errors"].append(
                f"restore_reconcile:{type(e).__name__}")
    # dependency order: existing data/cmd traffic first (a resolve
    # may settle an attempt a receipt then reports), then cmd_int
    cmds_before = result.get("command_commands", 0)
    _run_stage(result, "cmd_drain", deadline, command_drain.drain_commands, ledger, result, required=True)
    if result.get("command_commands", 0) > cmds_before:
        # drain_int sweeps after its own applies; data/cmd applies
        # (card_resolve, request.create) drift cards the same way —
        # re-render here or the change waits for the next tick
        notify_card_maintenance.sweep_after_commands(ledger, cfg, result, stage="cmd_sweep")
    _run_stage(result, "cmd_int_drain", deadline, lambda: notify_cmds.drain_int_commands(
        ledger, result, cfg, root,
        deadline=min(deadline, time.monotonic() + min(120, max(
            5, deadline - time.monotonic() - 10)))), required=True)
    # a second drain: commands queued by the first pass's receipts
    _run_stage(result, "cmd_int_drain_again", deadline, lambda: notify_cmds.drain_int_commands(
        ledger, result, cfg, root, deadline=min(deadline, time.monotonic() + 30)), required=True)


def _command_housekeeping(ledger, result, cfg, root, deadline):
    """Refresh flags, collect old cards and launch an independent publisher if due."""
    import notify_card_maintenance
    import notify_cards
    import notify_spool
    notify_spool.publish_flags(cfg, root)
    notify_spool.publish_restore_holds(ledger, root)
    _run_stage(result, "cmd_card_gc", deadline, notify_card_maintenance.gc, ledger, cfg, required=True)
    # Only when the publisher would copy now: a dirty mark or change it
    # would defer (or one a running publisher already holds) spawns nothing.
    if maintenance.commands_publish_due(DB, dirty=bool(notify_cards.snapshot_dirty(ledger)),
                                        deadline=deadline):
        if _spawn_snapshot_publish():
            result["snapshot_state"] = "spawned"
        else:
            result["snapshot_state"] = "spawn_failed"
            result["ok"] = False
            result["errors"].append("snapshot_publish_spawn_failed")
