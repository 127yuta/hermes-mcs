"""Run bounded update children and notices under the current lifecycle scope."""
from __future__ import annotations
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
import environment_diagnostics  # noqa: E402
import mcs_runtime  # noqa: E402
import service_management  # noqa: E402
import service_contract  # noqa: E402
import mcs_util  # noqa: E402
import settings_migration_receipt  # noqa: E402
import update_journal as journal_store  # noqa: E402
import update_developers  # noqa: E402
import update_policy  # noqa: E402
import update_reservation  # noqa: E402
import owned_process  # noqa: E402
import update_discovery  # noqa: E402
import update_launch  # noqa: E402
import run_log_install  # noqa: E402
import ledger  # noqa: E402
import notify_flush  # noqa: E402,F401 - restore text quarantine
import notify_digest  # noqa: E402,F401 - restored digest card reissue
import notify_urgent  # noqa: E402,F401 - restored alert settlement
import alert_view  # noqa: E402,F401 - restored alert card reissue
import extraction_progress  # noqa: E402,F401 - restored card presentation
import present_discord  # noqa: E402,F401 - restored card presentation
import present_slack  # noqa: E402,F401 - restored card presentation
import present_lineworks  # noqa: E402,F401 - restored card presentation
import llm_operation  # noqa: E402
import local_llm  # noqa: E402,F401 - postcheck model/admission diagnostics
import llm_admission  # noqa: E402,F401 - postcheck admission diagnostics
import mcs_restore  # noqa: E402,F401 - existing backup-adoption marker gate
import cloud_inference  # noqa: E402,F401 - rollback cloud-contract validation
from homecare_staff_login import verified_staff_login  # noqa: E402
from mcs_requests import read_scheduled_receipt  # noqa: E402
from mcs_util import HOME, REPO
from update_policy import REINSTALL_ERRORS  # noqa: E402

from update_lifecycle_context import (
    INSTALL_ARGS,
    LEDGER,
    MANIFEST_PATH,
    RUN_LOCK_FD_ENV,
    STATE_PATH,
    T_INSTALL,
    T_POST_MERGE,
    UPDATE_LOCK_FD_ENV,
    UpdateError,
    _POST_MERGE_LLM_FD,
    _POST_MERGE_UPDATE_FD,
    _UPDATE_PM_ENV,
    _bounded_timeout,
    _service_paths,
    _stop_update_child,
)
from update_planning import INSTALLED_REINSTALL_REPAIR_GUIDANCE
from update_preflight import (
    _candidate_args_valid,
    _check_environment,
    precheck_tag,
)
from update_repository import (
    _head_sha,
    _tree_clean,
)
from update_services import (
    _agent_pid,
    _standalone_drainer_problems,
    pending_restart,
)

def _commit_order(op: dict) -> tuple:
    """Receipt commit order (rowid); a row without processed_at, which the schema forbids, stays the oldest as before."""
    return op["at"] is not None, op["rowid"]


def approval_refused(command_id) -> str | None:
    """Whether an update or rollback lost its permission since the receipt was read, or None.

    Asked again right before anything stops: waiting for the locks and the backup takes minutes."""
    if not command_id or not os.path.isfile(LEDGER):
        return None
    try:
        with closing(sqlite3.connect(Path(LEDGER).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='command_receipts'").fetchone() is None:
                return None
            row = db.execute("SELECT receipt_json,processed_at FROM command_receipts WHERE command_id=? AND outcome='applied'",
                             (command_id,)).fetchone()
    except sqlite3.Error:                       # not known is no removal
        return update_developers.UNVERIFIED
    if not row:
        return None
    receipt = read_scheduled_receipt(row[0], command_id)
    if receipt is None:
        return update_developers.UNVERIFIED
    cfg = update_developers.approval_config()
    refused = update_developers.approval_refusal(receipt, cfg, row[1], login_of=verified_staff_login)
    if not refused and receipt.get("cmd") in ("ops.update_apply", update_reservation.SCHEDULE,
                                             "ops.update_rollback", update_reservation.UNDO) \
            and update_policy.update_mode(cfg) == "off":
        return "update_disabled"
    return refused


class _ApproverUnverified(Exception):
    """Nobody can say now whether the person behind an approval is still registered."""


def _spend(applies, consumed, result, matches) -> None:
    """Move the matching pending applies to ``consumed`` with ``result``."""
    consumed.extend((p["command_id"], result) for p in applies if matches(p))
    applies[:] = [p for p in applies if not matches(p)]


def _scan_receipt(executed, applies, rollbacks, consumed, cid, rj, at, rowid, cfg, now) -> None:
    """One receipt row of scan_pending_approvals, in _commit_order."""
    if cid in executed:
        return
    if at is not None and (type(at) not in (int, float) or not 0 <= at < 1e12):
        return
    rec = read_scheduled_receipt(rj, cid)
    if rec is None:
        return
    cmd = rec.get("cmd")
    refused = update_developers.approval_refusal(rec, cfg, at, login_of=verified_staff_login) if cmd in (
        "ops.update_apply", update_reservation.SCHEDULE, update_reservation.UNDO, "ops.update_rollback") else None
    if refused == update_developers.UNVERIFIED:
        raise _ApproverUnverified
    if refused:
        # approved by someone who is not (or no longer) a developer: spent, so a later
        # registration or an older version cannot start it
        consumed.append((cid, refused))
        return
    if cmd == update_reservation.CANCEL:
        # Honored whoever sent it: the intake checked the sender, and stopping is the safe side.
        if update_reservation.receipt_error(rec, at) is None:
            for pending in (applies, rollbacks):
                _spend(pending, consumed, "cancelled", lambda p: p["command_id"] == rec["reservation_id"])
            consumed.append((cid, "cancelled"))
        return
    if cmd == update_reservation.UNDO:
        if update_reservation.receipt_error(rec, at) is not None:
            return
        if now > rec["not_after"]:
            consumed.append((cid, "expired"))
            return
        _spend(applies, consumed, "vetoed", lambda _p: True)
        rollbacks.append({"command_id": cid, "rollback": True, "at": at, "rowid": rowid,
                          **{key: rec[key] for key in ("tag", "target_sha", "base_sha", "not_after")},
                          "homecare_loss": rec.get("homecare_loss") is True})
    elif cmd == update_reservation.SCHEDULE:
        if update_reservation.receipt_error(rec, at) is None:
            _spend(applies, consumed, "superseded", lambda p: p.get("not_before", 0) > now)
            applies.append({"command_id": cid, "at": at, "rowid": rowid,
                            **{key: rec[key] for key in ("tag", "target_sha", "base_sha", "not_before", "not_after")}})
    elif cmd == "ops.update_apply":
        base = rec.get("base_sha")
        if update_policy.version_key(rec.get("tag")) is None \
                or not isinstance(rec.get("target_sha"), str) \
                or not update_discovery.COMMIT_SHA_RE.fullmatch(rec["target_sha"]) \
                or (base is not None and (not isinstance(base, str)
                                          or not update_discovery.COMMIT_SHA_RE.fullmatch(base))):
            return
        # A later approval replaces one still waiting for its morning.
        _spend(applies, consumed, "superseded", lambda p: p.get("not_before", 0) > now)
        applies.append({"command_id": cid, "tag": rec.get("tag"),
                        "target_sha": rec.get("target_sha"),
                        "base_sha": base,
                        "at": at, "rowid": rowid})
    elif cmd == "ops.update_rollback":
        _spend(applies, consumed, "vetoed", lambda _p: True)
        rollbacks.append({"command_id": cid, "rollback": True,
                          "at": at, "rowid": rowid})


def scan_pending_approvals(state: dict
                           ) -> tuple[list[dict], list[str]]:
    """Read command_receipts read-only (no Ledger init — R16).

    Returns (candidates, consumed):
      candidates — unexecuted ops in receipt commit order: among pending
        applies only the newest tag is eligible (older ones are
        superseded); each ops.update_rollback is its own op AND vetoes
        every apply receipt that arrived before it, as does a finished
        rollback the journal knows without a receipt (the terminal's). A care-board approval
        is eligible only inside its window; before it the receipt stays
        pending and unrecorded.
      "Before" and "newest" are _commit_order, the rowid of
      command_receipts (the code only appends to it, never deletes or
      replaces a row, and writers are serialized), not processed_at: a
      clock that moved backward must not let an earlier apply escape a
      later rollback's veto.
      consumed — (command_id, result) pairs to record as executed
        without running (superseded / vetoed / cancelled / expired applies,
        or an approver who is no longer a registered developer).
    While an approver cannot be verified the whole scan stays dormant: another
    approval must not run past a rollback or a cancellation still unread."""
    try:
        con = sqlite3.connect(
            Path(LEDGER).resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:
        return [], []
    executed = state.get("executed", {})
    now = time.time()
    applies: list[dict] = []
    rollbacks: list[dict] = []
    consumed: list[tuple[str, str]] = []
    try:
        cfg = update_developers.approval_config()
        # streamed in the same order; any unreadable row still fails the
        # whole scan closed, exactly like the former fetchall()
        rows = con.execute(
            "SELECT command_id, receipt_json, processed_at, rowid"
            " FROM command_receipts WHERE outcome='applied'"
            " ORDER BY processed_at IS NOT NULL, rowid")
        for cid, rj, at, rowid in rows:
            _scan_receipt(executed, applies, rollbacks, consumed,
                          cid, rj, at, rowid, cfg, now)
    except (sqlite3.Error, _ApproverUnverified):
        return [], []
    finally:
        con.close()
    _spend(applies, consumed, "vetoed", lambda p: update_reservation.returned_since(state, p["at"]))
    _spend(applies, consumed, "expired", lambda p: now > p.get("not_after", now))
    applies = [p for p in applies if p.get("not_before", now) <= now]
    # same-tag duplicates: the NEWEST receipt wins (it carries the
    # freshest sha pin / review context) — older ones are superseded
    by_tag: dict[str, dict] = {}
    for p in applies:
        cur = by_tag.get(p["tag"])
        if cur is None or _commit_order(p) > _commit_order(cur):
            by_tag[p["tag"]] = p
    keep = {id(p) for p in by_tag.values()}
    consumed.extend((p["command_id"], "superseded")
                    for p in applies if id(p) not in keep)
    # among surviving tags the highest version wins; the rest are
    # superseded and must not fire later
    ordered = sorted(
        by_tag.values(),
        key=lambda p: update_policy.version_key(p["tag"]),   # _scan_receipt kept valid tags only
        reverse=True)
    consumed.extend((p["command_id"], "superseded")
                    for p in ordered[1:])
    candidates = ordered[:1] + rollbacks
    candidates.sort(key=_commit_order)
    return candidates, consumed


def _record_attempt(state: dict, tag: str | None, result: str,
                    detail: str = "") -> None:
    if tag:
        attempts = state.setdefault("attempts", {})
        returned = update_reservation.returned_at(attempts.get(tag))
        attempts[tag] = {"result": result, "at": time.time(), "detail": detail,
                         **({"returned_at": returned} if returned is not None else {})}


def _migrate_log_tail() -> None:
    try:
        run_log_install.migrate_installed(HOME, _service_paths().recovery_dir)
    except run_log_install.LogInstallError as error:
        raise UpdateError('run_log_tail_unverified' + (
            ': ' + error.helper_code if error.helper_code else '')) from None


def _live_ledger_compatible(path: str) -> bool:
    """Read live WAL state without creating or migrating an unrelated database."""
    try:
        probe = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            if probe.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                return False
            version = probe.execute("PRAGMA user_version").fetchone()[0]
            if not 1 <= version <= ledger.SCHEMA_VERSION:
                return False
            tables = {row[0] for row in probe.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            import ledger_schema
            if ({"attachments_v1", "read_marks_v1"} & tables
                    or not ledger_schema.static_required_tables(version) <= tables):
                return False
            for table in ledger_schema.static_required_tables(version):
                columns = {row[1] for row in probe.execute(f'PRAGMA table_info("{table}")')}
                if not ledger_schema.static_required_columns(table, columns, version=version) <= columns:
                    return False
            return True
        finally:
            probe.close()
    except (OSError, sqlite3.DatabaseError, ValueError):
        return False


def _postcheck(state: dict, expect_sha: str) -> list[str]:
    """Positive verification — 'no new error' alone is never success."""
    errors = _postcheck_core(state, expect_sha, lambda: [])
    if "ledger_missing" not in errors and "ledger_invalid" not in errors:
        # the write-mode open happens only after the ledger's stat checks pass,
        # exactly as before: a missing or zero-byte ledger is never adopted
        write_err = []
        try:
            db = ledger.Ledger(LEDGER)
            db.db.close()
        except Exception:
            write_err = ["ledger_open_failed"]
        if write_err:
            idx = 0
            for entry in errors:
                if entry in ("head_mismatch", "tree_dirty_after_merge"):
                    idx += 1
                else:
                    break
            errors[idx:idx] = write_err
    return errors


def _postcheck_core(state: dict, expect_sha: str, open_ledger) -> list[str]:
    """Shared postcheck body. ``open_ledger`` is the zero-argument open probe the
    caller chooses; it runs only after the ledger's stat checks pass. The recovery
    path passes its read-only probe here. The update path passes a no-op instead
    and opens the ledger write-mode in ``_postcheck`` itself — the static
    writer-lock and snapshot gates can only prove the write-mode open when it
    stays inside ``_postcheck``, not in a helper anyone could call."""
    errors = []
    if _head_sha() != expect_sha:
        errors.append("head_mismatch")
    if not _tree_clean():
        errors.append("tree_dirty_after_merge")
    try:
        stat_result = os.stat(LEDGER)
    except OSError:
        errors.append("ledger_missing")
    else:
        # A zero-byte file is not a valid empty ledger: it is what a failed
        # creation leaves behind, and SQLite would silently adopt it.
        if not os.path.isfile(LEDGER) or stat_result.st_size == 0:
            errors.append("ledger_invalid")
        elif not _live_ledger_compatible(LEDGER):
            errors.append("ledger_invalid")
        else:
            errors.extend(open_ledger())
    cfg = None
    try:
        cfg = mcs_util.load_config()
        errs, _ = _check_environment(cfg)
        baseline = {update_policy.environment_error_identity(e)
                    for e in (state.get("baseline_check") or [])}
        # Stopping workers mid-request closes the admission epoch; the health watch
        # reopens it later, so a held epoch never rolls an update back.
        # The care board is held stopped until this very check has passed.
        held = service_contract.REMOTE_ACCESS_LABEL if os.environ.get(service_contract.CARE_BOARD_HOLD_ENV) else None
        new = [e for e in errs if update_policy.environment_error_identity(e) not in baseline
               and e not in environment_diagnostics.ADMISSION_HELD_ERRORS and not (held and held in e)]
        errors.extend("new_env_error: " + e for e in new)
    except Exception:
        errors.append("postcheck_unverifiable")
    if cfg is not None:
        if cfg.get("runtime_mode") == "standalone":
            errors.extend(_standalone_drainer_problems())
        else:
            errors.extend(f"drainer_not_running:{label}"
                          for label in service_contract.RESIDENT_LABELS if _agent_pid(label) is None)
    return errors


def _run_post_merge(sha: str, *, run_lock_fd: int | None, _release_entry=None) -> None:
    """Spawn the post-merge child under the NEW code while the parent
    keeps both locks held — start_new_session so a timeout can killpg()
    grandchildren too. Raises UpdateError unless the child either exits
    cleanly or proves it already wrote 'done' (H5)."""
    env = update_launch.launch_environment(os.environ, detached=False)
    env.pop('MCS_INSTALL_UPDATE_LOCK_FD', None)
    env.pop(settings_migration_receipt.NOTICE_ENV, None)
    notice_owner = settings_migration_receipt.NOTICE_OPERATION.get()
    if notice_owner is not None:
        env[settings_migration_receipt.NOTICE_ENV] = notice_owner
    if _release_entry is not None:
        import release_apply_owner
        if (type(_release_entry) is not release_apply_owner._StartedEffect
                or sha != _release_entry.reference.get('target_commit')
                or len(_release_entry.locks) != 3 or run_lock_fd != _release_entry.locks[2]):
            raise release_apply_owner.ReleaseApplyError('CHILD_HOLD')
        return release_apply_owner._run_effect_post_merge(_release_entry, environment=env, timeout=T_POST_MERGE)
    env[_UPDATE_PM_ENV] = sha       # child handshake token (L17)
    env.pop(RUN_LOCK_FD_ENV, None)
    env.pop(UPDATE_LOCK_FD_ENV, None)
    env.pop(llm_operation.FD_ENV, None)
    run_fd = run_lock_fd
    update_fd = _POST_MERGE_UPDATE_FD.get()
    llm_fd = _POST_MERGE_LLM_FD.get()
    # the merged checkout's updater, not __file__: scripts/mcs_upgrade.py
    # runs this module from a temp copy of the target tag
    with owned_process._inherited_fds(tuple(fd for fd in (run_fd, update_fd, llm_fd) if fd is not None)) as inherited:
        if run_fd is not None:
            env[RUN_LOCK_FD_ENV] = str(inherited[run_fd])
        if update_fd is not None:
            env[UPDATE_LOCK_FD_ENV] = str(inherited[update_fd])
        if llm_fd is not None:
            env[llm_operation.FD_ENV] = str(inherited[llm_fd])
        child = subprocess.Popen(
            [sys.executable, os.path.join(REPO, "mcs", "ops", "mcs_update.py"),
             "--post-merge"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, pass_fds=tuple(inherited.values()),
            start_new_session=True)
    try:
        cout, cerr = child.communicate(
            timeout=T_POST_MERGE + (T_INSTALL if (journal_store.load_state(STATE_PATH).get(
                "applying") or {}).get("reinstall") else 0))
        reaped = child.returncode is not None
    except subprocess.TimeoutExpired:
        _stop_update_child(child)
        reaped = child.returncode is not None
        cout, cerr = "", "post_merge_timeout"
        child.returncode = -9
    except BaseException:
        _stop_update_child(child)
        raise
    if reaped:
        # This owned child is gone; other legacy FDs (including this old
        # updater's own output) may remain. Import only a verified prefix.
        _migrate_log_tail()
    if child.returncode != 0:
        state = journal_store.load_state(STATE_PATH)
        stages = [s.get("stage") for s in state.get("stages", [])]
        if not ("done" in stages
                and state.get("applying") is None):
            # the child may have already written 'done' and died
            # between save and exit — that IS a success (H5)
            raise UpdateError(
                "post_merge_failed: "
                + (cerr or cout or "").strip()[-300:])


def _apply_validate_args(tag: str | None, sha: str | None,
                         command_id: str | None, reinstall: bool,
                         install_args: tuple, *, candidate_sha: str | None = None,
                         base_sha: str | None = None, confirm_human: bool = False,
                         reason: str | None = None) -> int | None:
    """Reject malformed apply arguments before any state is read."""
    if candidate_sha is not None:
        if (tag is not None or sha is not None or command_id is not None
                or not _candidate_args_valid(candidate_sha, base_sha)
                or confirm_human is not True or not isinstance(reason, str)
                or not reason.strip() or len(reason) > 200
                or any(ord(char) < 32 or ord(char) == 127 for char in reason)):
            print("未公開候補の適用には40桁の候補SHA・更新前SHA・--confirm-human・200字以内の理由が必要です。タグ・--sha・操作IDとは併用できません")
            return 2
    elif confirm_human or reason is not None:
        print("--confirm-human と --reason は未公開候補の適用時だけ指定できます")
        return 2
    elif not update_policy.release_tag(tag):
        print("更新する版の指定が正しくありません（例: v1.0.23）:", tag)
        return 2
    if sha is not None and not update_discovery.COMMIT_SHA_RE.fullmatch(sha):
        print("更新先のコミット識別子が正しくありません:", sha)
        return 2
    if (os.environ.get("MCS_UPDATE_REPO") and mcs_runtime.standalone(mcs_util.load_config())
            and os.environ.get("MCS_UPDATE_TARGET_STANDALONE") != "1"):
        # the launcher's temp copy cannot drive the standalone host's
        # cooperative quiesce — standalone updates go through the host
        print("独立動作中のため、この方法では更新できません。UPGRADE_AGENT.mdの独立動作向け手順を確認してください（standalone_external_apply）")
        return 2
    # reinstall is an operator-only CLI option: receipt applies never
    # carry it, and cmd_check's auto path never passes it
    if (reinstall and command_id) or (install_args and not reinstall) \
            or any(a not in INSTALL_ARGS for a in install_args):
        print("再導入のオプションが正しくありません。apply --help を確認してください")
        return 2
    return None


def _apply_runtime_gate_errors(cfg: dict, reinstall: bool,
                               install_args: tuple) -> list:
    """Return the runtime gate errors that block apply before any mutation."""
    # the old interpreter is allowed here: post-merge migrates it (1.0.18)
    paths = _service_paths()
    runtime_errors = service_management.runtime_gate_errors(
        cfg, repair_recovery=True, update_repo=REPO, allow_runtime_migration=True, paths=paths)
    if reinstall and service_management.recovery_repair_pending(cfg, paths=paths):
        # Recheck at apply time. Only the external standalone updater can defer
        # an existing watchdog's repair to post-merge services with --no-recovery.
        if cfg.get("runtime_mode") == "standalone" and not os.environ.get("MCS_UPDATE_REPO"):
            runtime_errors.append("recovery_runtime: " + INSTALLED_REINSTALL_REPAIR_GUIDANCE)
        elif "--no-recovery" not in install_args:
            runtime_errors.append("recovery_runtime: selection repair pending — "
                                  "add --install-arg=--no-recovery")
    return runtime_errors


def _apply_tag_gate(tag: str, cfg: dict, command_id: str | None,
                    reinstall: bool) -> tuple[str | None, list]:
    """Run the tag pre-checks; return (bail reason or None, schema_bump errors)."""
    errors = precheck_tag(tag)
    bump = [e for e in errors if e.startswith("schema_bump:")]
    errors = [e for e in errors if not e.startswith("schema_bump:")
              and not (reinstall and e in REINSTALL_ERRORS)]
    if errors:
        return "tag_checks: " + ",".join(errors), bump
    return None, bump


def _read_manifest_snapshot(*, deadline=None):
    """Read the pre-update manifest snapshot, or None when unreadable."""
    if deadline is not None:
        _bounded_timeout(None, deadline)
    snap = None
    try:
        snap = journal_store.read_control_json(MANIFEST_PATH)
    except (OSError, ValueError, RecursionError):
        pass
    if deadline is not None:
        _bounded_timeout(None, deadline)
    return snap


def _apply_record_success(tag: str, sha: str, command_id: str | None, started: dict | None,
                          completion=None) -> dict:
    """Settle only the matching child's done record, never a missing or stale journal."""
    state = journal_store.load_state(STATE_PATH, retry_eio=True)
    if (state.get("_corrupt") or state.get("applying") is not None
            or state.get("restore_consent") or "standalone_restart" in state
            or not state.get("stages") or state["stages"][-1]["stage"] != "done"
            or not state.get("applied") or (command_id and command_id in state["executed"])):
        raise UpdateError("apply_completion_unverified")
    latest = state["applied"][-1]
    if (latest.get("rollback", False) is not False
            or (latest.get("tag"), latest.get("sha"), latest.get("command_id")) != (tag, sha, command_id)):
        raise UpdateError("apply_completion_mismatch")
    if started is not None:
        # The child appends one entry and may add migration details. It cannot
        # change earlier history, spend another approval or switch release owners.
        operation = started["applying"]
        expected = completion.start_digest if completion is not None else journal_store.completion_digest(started)
        if (state.get("release_ref") != operation.get("release_ref")
                or journal_store.completion_digest(state, done=True, stage_count=len(started["stages"]))
                != expected):
            raise UpdateError("apply_completion_mismatch")
    if command_id:
        state["executed"][command_id] = {"result": "applied",
                                         "at": time.time()}
    _record_attempt(state, tag, "applied")
    pending_restart(state, sha)
    if completion is not None:
        completion.check()
    journal_store.save_state(STATE_PATH, state)
    return state
