"""Recover interrupted update stages from retained journals and explicit readiness."""
from __future__ import annotations
from copy import deepcopy
import os
import re
import time
from contextlib import nullcontext, suppress
from pathlib import Path
import install_options  # noqa: E402
import service_management  # noqa: E402
import mcs_util  # noqa: E402
import update_migrations  # noqa: E402
import update_journal as journal_store  # noqa: E402
import update_policy  # noqa: E402
import update_homecare  # noqa: E402
import notify_flush  # noqa: E402,F401 - restore text quarantine
import notify_digest  # noqa: E402,F401 - restored digest card reissue
import notify_urgent  # noqa: E402,F401 - restored alert settlement
import alert_view  # noqa: E402,F401 - restored alert card reissue
import extraction_progress  # noqa: E402,F401 - restored card presentation
import present_discord  # noqa: E402,F401 - restored card presentation
import present_slack  # noqa: E402,F401 - restored card presentation
import present_lineworks  # noqa: E402,F401 - restored card presentation
import local_llm  # noqa: E402,F401 - postcheck model/admission diagnostics
import llm_admission  # noqa: E402,F401 - postcheck admission diagnostics
import mcs_restore  # noqa: E402,F401 - existing backup-adoption marker gate
import cloud_inference  # noqa: E402,F401 - rollback cloud-contract validation
from mcs_util import HOME, REPO

from update_execution import (
    _migrate_log_tail,
    _postcheck,
    _record_attempt,
)
from update_lifecycle_context import (
    DATA,
    MARKER_PATH,
    ProviderRollbackUnverified,
    RestoreConsentPending,
    STALE_S,
    STATE_PATH,
    UpdateError,
    _PROVIDER_SETTINGS_ONLY,
    _acquire_run_lock_wait,
    _alert_due,
    _alert_key,
    _awaiting_consent_marker,
    _drainers_key,
    _enqueue_notice,
    _ensure_recovery_marker,
    _last_report,
    _legacy_entry,
    _pin_recovery_marker,
    _record_executed,
    _release_legacy_hold,
    _remove_marker,
    _rollback_unconfirmed,
    _report,
    _restore_writer_hold_marker,
    _service_paths,
    _standalone_restart,
    acquire_update_lock,
    journal,
)
from update_preflight import (
    _freeze_schema_rollback,
    _fresh_rollback_state,
    _install_options_snapshot,
    _provider_migration_needed,
    _provider_rollback_preflight,
    _standalone_sdk_rollback_error,
)
from update_repository import (
    _git,
    _git_out,
    _head_sha,
    _local_changes_outside,
    _release_git_scope,
    _tree_clean,
)
from update_restore import (
    _adopted_marker,
    _consent_hold,
    _cancel_unsent_notices,
    _restore_db,
    _restore_entered,
    _rollback_applying,
    _rollback_tree,
    put_back_homecare,
)
from update_runtime_migration import (
    _check_runtime_restore,
    _legacy_provider_migration_guard,
    _restore_runtime,
    _services_reconcile,
    _use_migrated_runtime,
    record_homecare_copy,
)
from update_services import (
    _clean_stale_git_locks,
    _enable_log_rotation,
    _gateway_restart_if_needed,
    _quiesce_for_mode,
    _restart_runtime_mode,
    acknowledge_restart,
    care_board_held,
    pending_restart,
    quiesce,
    restart_agents,
    restart_services,
    resume_restart,
    start_care_board,
    take_care_board_failure,
)

@_legacy_entry
def reinstall_done() -> int:
    """Operator acknowledgement, after finishing install.sh by hand
    (docs/guides/UPGRADE_AGENT.md), that an interrupted --reinstall is
    complete: marks the journal — or the applied record a recovery
    already promoted — reinstall_done, then lets recover converge."""
    fd = acquire_update_lock()
    if fd is None:
        print("別の更新処理が終わるまで、再導入の完了を記録できません")
        return 1
    try:
        state = journal_store.load_state(STATE_PATH)
        if _release_legacy_hold(state):
            return 2
        if state.get("_corrupt"):
            return 2
        applying = state.get("applying")
        rec = applying or (state.get("applied") or [None])[-1]
        if not rec or not rec.get("reinstall") or rec.get("reinstall_done"):
            print("完了記録が必要な再導入はありません")
            return 2
        if _head_sha() != rec.get("sha"):
            print("現在の版が再導入した版と一致しないため、完了を記録できません")
            return 2
        rec["reinstall_done"] = True
        journal_store.save_state(STATE_PATH, state)
    finally:
        os.close(fd)
    return recover_interrupted(_resume_provider_migration=True) if applying else 0


def _journal_is_fresh(state: dict, applying: dict | None) -> bool:
    """True when the newest journal timestamp is younger than STALE_S."""
    last = max(
        [s.get("at", 0) for s in state.get("stages", [])]
        + [(applying or {}).get("at", 0)])
    return bool(last and abs(time.time() - last) < STALE_S)   # far future = clock moved back


def _rollback_not_started(state: dict, applying: dict) -> bool:
    """A rollback of the last applied version that stopped at or before
    quiesce: its writer freezes before any change (hold_before_change), no
    freeze or restore witness exists and the clean tree is still on that
    version, so the version and its DB are unchanged and consistent."""
    applied = state.get("applied") or []
    try:
        return bool(applying.get("hold_before_change") is True
                    and not applying.get("restore_incomplete")
                    and applied and applied[-1].get("sha") == applying.get("prev_sha")
                    and _restore_writer_hold_marker() is None
                    and not os.path.exists(os.path.join(REPO, ".git", "MERGE_HEAD"))
                    and _head_sha() == applying.get("prev_sha") and _tree_clean())
    except (UpdateError, OSError):
        return False


def _journal_consent_from_marker(state: dict, applying: dict) -> None:
    """Journal a restore-consent hold known only from its marker."""
    marker = _awaiting_consent_marker()
    if marker is not None:
        # A hold without its journal record: entered before
        # holds were journaled (older watchdog) or a crash
        # between the awaiting_consent marker and
        # _consent_hold. Record it so this and every later pass
        # (either tool) keeps the freeze; the head==target pass
        # rewrites it from a fresh loss report.
        state["restore_consent"] = {
            "report_id": marker.get("report_id"),
            "backup_path": applying["backup_path"],
            "from_marker": True, "at": time.time()}
        journal_store.save_state(STATE_PATH, state)


def _provider_recovery_ready(target=_PROVIDER_SETTINGS_ONLY) -> bool:
    try:
        _provider_rollback_preflight(target)
    except ProviderRollbackUnverified as error:
        _report("provider_rollback_blocked", str(error))
        return False
    return True


def _rotate_homecare_copies() -> None:
    """A recovered apply is a success too: trim the home-care pre-update
    copies to the newest generations, as a completed apply does."""
    import local_backup
    local_backup.rotate_homecare_preupdate()


def _unspent(state, cid):
    """Manual operations have no command. A recorded outcome belongs to its original command."""
    return cid is None or (isinstance(cid, str) and cid not in state.get("executed", {}))


def _failed_restore(state, applying):
    """A failed command cannot finish again. Only the already frozen DB restore may resume."""
    cid = applying.get("command_id")
    backup = applying.get("backup_path")
    if not (update_homecare._versions_clear(applying)
            and applying.get("rollback") is True and applying.get("schema_bump") is True
            and applying.get("restore_incomplete") is True and isinstance(backup, str) and backup.strip()
            and isinstance(cid, str) and cid.strip()):
        return False
    receipt = state.get("executed", {}).get(cid)
    return isinstance(receipt, dict) and receipt.get("result") == "failed"


def _complete_done_bookkeeping(state: dict, *, locks) -> int:
    """Finish the parent's bookkeeping after the child journaled 'done'."""
    return _finish_resumed(state, None, locks)


def _verify_consolidation_source(applying):
    """Check before adopting an old journal and again inside the settings writer lock."""
    legacy = os.path.join(DATA, "install_options.json")
    install_options.require_unretired_legacy(legacy)
    if "install_options_base" in applying:
        install_options.consolidated_base(mcs_util.CONF_PATH, legacy, applying["install_options_base"])


def _recovery_options_ready(applying):
    """Use the same proof before migrating budgets and before the terminal journal write."""
    if not applying or applying.get("rollback") or "install_options_base" not in applying:
        return True
    try:
        expected = applying["install_options_base"]
        current = _install_options_snapshot()[0]
        if current != expected and applying.get("provider_settings_migration_required") is True:
            expected = install_options.consolidated_base(
                mcs_util.CONF_PATH, os.path.join(DATA, "install_options.json"), expected, retired=True)
        if not os.path.lexists(mcs_util.CONF_PATH) or current != expected:
            raise ValueError("install_options_changed")
        return True
    except (OSError, ValueError, TypeError, KeyError, RecursionError, ImportError):
        print("導入設定を照合できないため、更新の確定を保留しました。記録を残し、管理者に確認してください。")
        return False


def _finish_resumed(previous, applying, locks):
    """Commit one verified transition before lifting the marker or announcing recovery."""
    if not _provider_recovery_ready():
        return 1
    applied = previous.get("applied") or []
    operation = applying if applying is not None else (applied[-1] if applied else {})
    target = operation.get("sha")
    cid = operation.get("command_id")
    if ("standalone_restart" in previous or previous.get("applying") != applying
            or not _unspent(previous, cid)):
        print("更新の完了記録と承認結果を照合できないため、復旧を保留しました。記録を保持し、管理者に確認してください。")
        return 2
    try:
        head = _head_sha() if target else None
    except (UpdateError, OSError):
        # The generic Git escalation would lift the marker on a mismatched checkout.
        head = None
    if not isinstance(target, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", target) or head != target:
        print("適用履歴と現在の版を照合できません。更新記録を残し、管理者に確認してください。")
        return 2

    if not _recovery_options_ready(applying):
        return 2

    def publish(before, after):
        if hasattr(_standalone_restart, "save_verified") and _standalone_restart.save_verified(
                before, after, Path(STATE_PATH).parent, locks,
                lambda: journal_store.load_state(STATE_PATH), lambda value: journal_store.save_state(STATE_PATH, value)):
            return True
        print("更新履歴の保存を確認できません。記録を残し、管理者に確認してください。")
        return False

    state = deepcopy(previous)
    result, rollback_tag = "applied", None
    if applying is not None:
        if applying.get("rollback"):
            rollback_tag = _drop_reverted(state, applying) or ""
            result = "rolled_back"
        else:
            state.setdefault("applied", []).append(applying)
        state["applying"] = None
        state.pop("restore_consent", None)
    if cid:
        _record_executed(state, cid, result)
    pending_restart(state, target, rollback_tag)
    if not publish(previous, state):
        return 2
    if result == "applied":
        _rotate_homecare_copies()
    _remove_marker()

    def restart():
        requested = (_gateway_restart_if_needed(state) if applying is None else
                     restart_services(mcs_util.load_config(), applying.get("plugin_changed"), notice_handoff=True))
        return acknowledge_restart(state, STATE_PATH, requested, publish=publish)

    pending = "standalone_restart" in state
    code = restart() if pending else 0
    if code:
        if code != 1 or applying is None:
            return code
        if not publish(state, state):
            return 2
    elif applying is None:
        _report("resumed_done", "completed bookkeeping after crash")
    else:
        _report("resumed", "post-merge completed after crash")
    text = ("[MCS] 中断された更新の後処理を完了しました" if applying is None else
            "[MCS] 更新の中断を検出し、post-merge を完了しました")
    _enqueue_notice(text, notice_code="recovery_completed")
    return code if pending else restart()


def _drop_reverted(state: dict, rollback: dict) -> str | None:
    """A finished rollback removes the version it reverted from applied."""
    applied = state.get("applied") or []
    if applied and applied[-1].get("sha") == rollback.get("prev_sha"):
        journal_store.record_reverted(state, applied, time.time())
        return applied[-1].get("tag") or "?"
    return None


def _provider_migration_recovery_hold(*, allow_resume=False, expected_mode=None) -> int | str:
    stopped = False
    failure = None
    try:
        marker = _ensure_recovery_marker()
        with _pin_recovery_marker(marker):
            config_path = Path(DATA).parent / "config.json"
            if not os.path.lexists(config_path):
                raise ValueError("runtime_mode_unverifiable")
            mode = _restart_runtime_mode()
            if (mode is None or _restart_runtime_mode() != mode
                    or expected_mode is not None and mode != expected_mode):
                raise ValueError("runtime_mode_unverifiable")
            _quiesce_for_mode(mode)
            stopped = True
            if (_restart_runtime_mode() != mode or not os.path.lexists(config_path)
                    or _ensure_recovery_marker() != marker):
                raise ValueError("runtime_mode_or_marker_changed")
    except Exception as exc:
        failure = (type(exc).__name__, str(exc)[:120])
    if stopped and allow_resume and failure is None:
        return mode
    extra = {"writers_stopped": stopped}
    if failure is not None:
        extra["failure_type"], extra["failure_detail"] = failure
    _report("provider_migration_recovery_blocked", "provider migration is not verified",
            **extra)
    return 1


def _put_back_records(applying, *, classified_head: str | None = None) -> bool:
    """True only after returning the records or confirming that the older program needs no return."""
    if not isinstance(applying, dict) or not applying.get("homecare_set_aside"):
        return True
    previous, target = applying.get("prev_sha"), applying.get("sha")
    if classified_head is None:
        newer = update_homecare.newer_program_runs(applying)
    else:
        try:
            head = _head_sha()
        except UpdateError:
            head = ""
        if not classified_head or classified_head not in (previous, target) or head != classified_head:
            return False
        newer = head == (previous if applying.get("rollback") else target)
    if not update_homecare._versions_clear(applying):
        return False
    if not newer:
        return classified_head is not None  # The first read alone cannot establish that the older program runs.
    kept = put_back_homecare()
    applying.pop("homecare_set_aside", None)
    applying.pop("restore_staging", None)
    if kept:
        _enqueue_notice("[MCS] " + kept, notice_code="homecare_attention")
    return True


@_legacy_entry
def recover_interrupted(if_stale: bool = False, *, _resume_provider_migration: bool = False) -> int:
    """Journal-driven recovery (⑤). Safe to call any time.

    Classification is by MEASUREMENT (MERGE_HEAD / HEAD / tree), never
    by stage labels alone — 'merge' is journaled BEFORE the merge runs,
    so a stage name cannot distinguish pre-merge from mid-merge
    crashes. Lock discipline: update.lock first (a free lock proves no
    updater is alive), run.lock second; if run.lock stays busy we
    defer and touch NOTHING (H1/F7)."""
    state = journal_store.load_state(STATE_PATH)
    if state.get("_corrupt"):
        _report("corrupt_state", "update_state.json unreadable — escalate")
        return 2
    upd_fd = acquire_update_lock()
    if upd_fd is None:
        return 0                       # apply alive — leave it alone
    run_fd = None
    unfinished = False                 # a dead update may have left the care board stopped
    try:
        state = journal_store.load_state(STATE_PATH)
        if _release_legacy_hold(state):
            return 2
        run_fd = _acquire_run_lock_wait(tries=2)
        if run_fd is None:
            return 0                   # a tick is running — retry next
        state = journal_store.load_state(STATE_PATH)           # fresh view under both locks
        if state.get("_corrupt"):
            _report("corrupt_state", "update_state.json unreadable under lock")
            return 2
        applying = state.get("applying")
        stages = [s.get("stage") for s in state.get("stages", [])]
        if if_stale and _journal_is_fresh(state, applying):
            return 0                   # fresh journal — leave it alone
        if not applying and "done" in stages:
            # Old H5 records have either no id (manual) or an unspent id.
            # An existing receipt cannot be attributed to this exact operation.
            cid = (state.get("applied") or [{}])[-1].get("command_id")
            if not _unspent(state, cid):
                print("更新の完了記録と承認結果を照合できないため、復旧を保留しました。記録を保持し、管理者に確認してください。")
                return 2
        if applying and not journal_store.direction_clear(applying):
            # Do not consume the receipt or request a restart, even if the set-aside reference is gone.
            with suppress(OSError, ValueError):
                print("更新記録の操作名と巻戻しの指定が一致しないため、復旧を保留しました。"
                      "data/ の中は変えずに、管理担当者に確認してください。")
            _report("rollback_direction_unverified", "journal tag and rollback flag disagree or are invalid",
                    held=True, writers_stopped=False)
            return 2
        unfinished = bool(applying or stages or os.path.lexists(MARKER_PATH))
        homecare_failure = None

        def confirm_homecare(classified_head: str | None = None) -> bool:
            nonlocal homecare_failure
            try:
                if _put_back_records(applying, classified_head=classified_head):
                    homecare_failure = None
                    return True
            except UpdateError as error:
                # Never copy a private path or a database error into a report or notice.
                reason = str(error).partition(":")[0]
                homecare_failure = reason if reason == "restore_tenant_unverified" else "homecare_put_back_failed"
            homecare_failure = homecare_failure or "homecare checkout unverified"
            return False

        confirm_homecare()  # Try before other holds, then retry after classifying HEAD.
        provider_recovery_needs_migration = False
        provider_recovery_mode = None
        try:
            split = _provider_rollback_preflight(_PROVIDER_SETTINGS_ONLY)
        except UpdateError as error:
            if isinstance(applying, dict) and "provider_settings_migration_required" in applying:
                return _provider_migration_recovery_hold()
            _report("provider_rollback_blocked", str(error))
            return 1
        if (isinstance(applying, dict) and not applying.get("rollback")
                and ("provider_settings_migration_required" in applying or split)):
            try:
                if ("provider_settings_migration_required" in applying
                        and applying["provider_settings_migration_required"] is not True):
                    raise ValueError("provider_migration_requirement_invalid")
                target, previous = applying.get("sha"), applying.get("prev_sha")
                if (not isinstance(target, str) or not isinstance(previous, str)
                        or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", target) is None
                        or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", previous) is None
                        or target == previous or len(target) != len(previous)):
                    raise ValueError("provider_migration_target_invalid")
                with _release_git_scope():
                    head = _head_sha()
                if head not in (target, previous):
                    raise ValueError("provider_migration_head_unverified")
                if head == target:
                    provider_recovery_needs_migration = _provider_migration_needed()
                    if provider_recovery_needs_migration:
                        _verify_consolidation_source(applying)
            except (UpdateError, OSError, ValueError, TypeError, KeyError, RecursionError, ImportError):
                return _provider_migration_recovery_hold()
            if provider_recovery_needs_migration:
                if if_stale or _resume_provider_migration is not True:
                    return _provider_migration_recovery_hold()
                provider_recovery_mode = _provider_migration_recovery_hold(allow_resume=True)
                if provider_recovery_mode not in ("hermes", "standalone"):
                    return 1
        try:
            if split and (applying or stages):
                # Recovery normally continues on the current tree. A switch
                # to another tree is separately checked at that operation.
                _provider_rollback_preflight(_head_sha())
        except UpdateError as error:
            _report("provider_rollback_blocked", str(error))
            return 1
        schema_rollback = (isinstance(applying, dict) and applying.get("rollback")
                           and applying.get("schema_bump") is not False
                           and (applying.get("schema_bump") is not None
                                or applying.get("backup_path")))
        if schema_rollback and not _rollback_not_started(state, applying):
            # Older journals can lack both the durable freeze and its launcher
            # marker. Neither is proof that already-running writers stopped.
            try:
                _ensure_recovery_marker()
                # Do not manufacture retry eligibility on the next pass for a spent command.
                if applying.get("restore_incomplete") is not True and not _unspent(state, applying.get("command_id")):
                    _report("restore_consent_blocked", "spent command without a prior restore hold")
                    return 2
                applying["restore_incomplete"] = True
                journal_store.save_state(STATE_PATH, state)
                state, applying = _fresh_rollback_state(applying)
            except Exception as e:
                _report("restore_consent_blocked", f"recovery hold unverified: {type(e).__name__}")
                return 1
            backup_path = applying.get("backup_path")
            if not isinstance(backup_path, str) or not backup_path.strip():
                _report("restore_consent_blocked", "rollback backup path is missing or invalid")
                return 1
        if not applying and not stages:
            if _restore_writer_hold_marker() is not None:
                _report("restore_reconcile_blocked",
                        "restore witness without update journal — keep writers stopped",
                        writers_stopped=True)
                return 1
        try:
            _migrate_log_tail()
        except UpdateError as error:
            # The legacy-log import keeps its originals and never re-imports an
            # uncertain record; it gates no writer, so a source that changed or
            # vanished must not stop recovery. A later report may replace this.
            _report("run_log_tail_unverified", str(error) + " — recovery continues")
        if not applying and not stages:
            if not _provider_recovery_ready():
                return 1
            if "standalone_restart" in state:
                try:
                    head = _head_sha()
                except (UpdateError, OSError):
                    head = None  # Keep the request pending until the checkout can be measured.
                return resume_restart(state, head, STATE_PATH, locks=(upd_fd, run_fd))
            _remove_marker()           # orphan marker — writer is dead
            return 0
        try:
            _check_runtime_restore(applying or {})
        except UpdateError as e:
            _report("runtime_restore_blocked", str(e))
            return 1                   # no journal, source, venv or drainer changes
        removed = _clean_stale_git_locks()
        prev = (applying or {}).get("prev_sha")
        target = (applying or {}).get("sha")
        rollback_shaped = bool(applying and applying.get("rollback")
                               and applying.get("backup_path"))
        if not state.get("restore_consent") and rollback_shaped:
            _journal_consent_from_marker(state, applying)
        prior_drainers = _last_report().get("drainers_key")
        head = None                    # measured below (restart identity)
        tree_reset = False
        restarted = False

        def held() -> bool:
            """Restore-consent hold: the journal record, or (fail
            closed — a hold whose record is missing) the awaiting/unreadable
            marker or updater-owned unfinished restore witness. Adopted
            backup restoration keeps its writer/delivery separation."""
            return bool(state.get("restore_consent")) \
                or _restore_writer_hold_marker() is not None

        def drainers(dkey: str) -> list:
            """Bounce drainers once per journal + HEAD (or after this
            pass reset the tree); a later pass of the same unresolved
            condition only ensures they run — H4 without bouncing
            healthy drainers on every check / consent respawn."""
            nonlocal restarted
            bounce = not restarted and (tree_reset
                                        or prior_drainers != dkey)
            restarted = True
            return restart_agents() if bounce \
                else restart_agents(bounce=False)

        def homecare_hold() -> int:
            if provider_recovery_needs_migration:
                return _provider_migration_recovery_hold()
            if held():
                _report("restore_consent_blocked", homecare_failure + " — hold kept, retried next pass")
            elif applying.get("restore_incomplete"):
                _report("escalate", homecare_failure, alert_key=_alert_key(state, homecare_failure))
            else:
                if homecare_failure == "restore_tenant_unverified":
                    explanation = ("台帳と復元先が同じ事業所のものか確認できません。"
                                   "保留を維持し、導入先の登録情報とバックアップの取得元を確認してください。")
                elif homecare_failure == "homecare_put_back_failed":
                    explanation = ("在宅台帳を巻戻し前の状態に復旧できません。"
                                   "現在の台帳と data/backups/ の内容を確認してから、mcs_update.py recover を実行してください。")
                else:
                    explanation = ("在宅台帳に対応するプログラムの版を確認できず、復旧は完了していません。"
                                   "導入先の版を更新記録と照らし合わせてから、mcs_update.py recover を実行してください。")
                with suppress(OSError, ValueError):
                    print(explanation)
            return 1

        def escalate(detail: str) -> int:
            """Fail closed on the journal but keep the rest of the
            system alive: drainers back up, marker gone, human told.
            Inside a restore-consent hold every escalation keeps the
            freeze instead (canonical; mcs_recover.py mirrors it): the
            tree is on prev_sha while the DB may still be the newer
            schema, so drainers stay down, both markers, 'applying' and
            the receipt stay, and the human is told via the report only
            — an outbox notice would change notify_outbox, i.e. the
            loss report's content digest, voiding the consent it
            awaits. An invalid hold record (wrong journal shape) is
            held the same way: only a human can repair it. The journal
            stays, so the next check / consent respawn retries. A schema
            rollback apply could not finish (applying.restore_incomplete)
            keeps the same report-only freeze until a pass restores."""
            # A Git error can bypass the second check, including while aborting a merge.
            if homecare_failure:
                return homecare_hold()
            if provider_recovery_needs_migration:
                return _provider_migration_recovery_hold()
            if held():
                _report("restore_consent_blocked",
                        detail[:240] + " — hold kept, retried next pass")
                return 1
            cid = (applying or {}).get("command_id")
            if cid:
                update_homecare.keep_set_aside(state)
                _record_executed(state, cid, "escalated", detail)
                journal_store.save_state(STATE_PATH, state)
            key = _alert_key(state, detail)
            if (applying or {}).get("restore_incomplete"):
                # apply's schema rollback failed before the DB restore
                # finished: same freeze as a consent hold (drainers down,
                # marker kept, report only) — an outbox notice would write
                # the newer-schema DB under the old code and join the later
                # restore's loss report
                _report("escalate", detail, alert_key=key)
                return 1
            notify, notified_at = _alert_due("escalate", key, time.time())
            dkey = _drainers_key(state, head)
            _report("escalate", detail, alert_key=key,
                    notified_at=notified_at, drainers_key=dkey)
            if not _provider_recovery_ready():
                return 1
            problems = drainers(dkey)
            _remove_marker()
            # every pass (daily check, consent respawn) re-escalates the
            # same stuck journal — notify once per condition (dedup)
            if notify and not _enqueue_notice(
                    f"[MCS] 更新の中断復旧ができません（要手動対応）: {detail}"
                    + ((" restart:" + ",".join(problems))
                       if problems else ""), notice_code="recovery_required"):
                _report("escalate", detail, alert_key=key,
                        drainers_key=dkey)          # retry next
            return 1

        if held() and not rollback_shaped:
            # A held schema-bump DB replace must reach _restore_db again
            # via the head==target rollback branch — any other journal
            # shape is corruption; fail closed rather than 'finish' into
            # a wedge that keeps every send denied forever.
            return escalate("restore_consent without a rollback "
                            "journal — refusing to classify")
        if (applying or {}).get("restore_incomplete") and not rollback_shaped:
            return escalate("restore_incomplete without a rollback "
                            "journal — refusing to classify")
        if os.path.exists(os.path.join(REPO, ".git", "MERGE_HEAD")):
            if provider_recovery_needs_migration:
                return _provider_migration_recovery_hold()
            if (applying or {}).get("restore_incomplete"):
                return escalate("restore_incomplete with MERGE_HEAD — "
                                "refusing to classify")
            if held():
                # the rollback tree reset already completed before the
                # consent hold began — a MERGE_HEAD here is drift
                return escalate("restore_consent with MERGE_HEAD — "
                                "refusing to classify")
            if not prev:
                return escalate("MERGE_HEAD without known prev_sha")
            if not _provider_recovery_ready(prev):
                return 1
            r = _git(["merge", "--abort"])
            if r.returncode != 0 or _head_sha() != prev:
                return escalate("merge --abort failed")
            if not confirm_homecare(prev):
                return homecare_hold()
            return _finish_recovery(state, "merge_aborted", removed)
        journal_route = update_policy.classify_recovery_journal_position(
            has_applying=bool(applying), has_done="done" in stages)
        if journal_route == "complete_done_bookkeeping":
            if provider_recovery_needs_migration:
                return _provider_migration_recovery_hold()
            # child wrote 'done' then died before the parent finished
            # bookkeeping — complete it
            return _complete_done_bookkeeping(state, locks=(upd_fd, run_fd))
        if journal_route == "finish_pre_merge":
            # pre-'applying' remnant: nothing was ever mutated — safe
            # to clean (previously wedged all updates, F10)
            return _finish_recovery(state, "interrupted_pre_merge", removed)

        head = _head_sha()
        if not confirm_homecare(head):
            return homecare_hold()
        head_route = update_policy.classify_recovery_head_position(
            head=head, previous_sha=prev, target_sha=target,
            restore_incomplete=bool(applying.get("restore_incomplete")))
        if head_route == "restore_incomplete_wrong_head":
            # A pre-reset rollback failure may leave HEAD at prev. It is
            # not an interrupted forward merge and must keep writers frozen.
            return escalate("restore_incomplete has not reached rollback "
                            "target — refusing to classify")
        restore_only = head_route == "target" and _failed_restore(state, applying)
        if head_route == "target" and not restore_only and not _unspent(state, applying.get("command_id")):
            print("更新の完了記録と承認結果を照合できないため、復旧を保留しました。記録を保持し、管理者に確認してください。")
            return 2
        clean = _tree_clean()
        if restore_only and not clean:
            _report("restore_consent_blocked", "rollback checkout is not clean")
            return 2
        if head_route == "target":
            if not clean:
                if provider_recovery_needs_migration:
                    return _provider_migration_recovery_hold()
                # crash during the target checkout — converge to target
                foreign = _local_changes_outside(prev, target)
                if foreign:
                    return escalate("local changes outside update: "
                                    + ",".join(foreign)[:160])
                if not _provider_recovery_ready(target):
                    return 1
                tree_reset = True
                _git_out(["reset", "--hard", target])
                if not _tree_clean():
                    return escalate("target tree could not be cleaned")
            if provider_recovery_needs_migration:
                try:
                    with _legacy_provider_migration_guard(
                            state, recovery_fds=(upd_fd, run_fd), expected_mode=provider_recovery_mode):
                        pass
                except (update_migrations.MigrationError, UpdateError):
                    return _provider_migration_recovery_hold()
            if rollback_shaped and not schema_rollback and not _restore_entered(state):
                # Like _rollback_tree, a rollback without a schema change never
                # restores its backup (maintenance may have pruned it). Drop a
                # hold an earlier recovery set for that unneeded restore.
                if applying.pop("restore_incomplete", None):
                    journal_store.save_state(STATE_PATH, state)
            elif rollback_shaped:
                # Old rollback journals may predate the durable freeze.
                # Persist it before entering any DB restore operation.
                applying["restore_incomplete"] = True
                try:
                    journal_store.save_state(STATE_PATH, state)
                except Exception as e:
                    _report("restore_consent_blocked", f"restore journal: {type(e).__name__}")
                    return 1
                expected = dict(applying)

                def record_restore_hold(report):
                    current_state, current_applying = _fresh_rollback_state(expected)
                    _consent_hold(current_state, RestoreConsentPending(report),
                                  current_applying["backup_path"])

                try:
                    _restore_db(applying["backup_path"], record_restore_hold)
                except RestoreConsentPending as e:
                    # held, not escalated: drainers stay stopped, both
                    # markers stay up, the receipt and 'applying' stay —
                    # each later recover pass re-checks the consent
                    # receipt against a fresh loss report.
                    try:
                        state, applying = _fresh_rollback_state(expected)
                    except UpdateError as err:
                        _report("restore_consent_blocked", str(err))
                        return 1
                    _consent_hold(state, e, applying.get("backup_path"))
                    return 0
                except Exception as e:
                    try:
                        state, applying = _fresh_rollback_state(expected)
                    except UpdateError as err:
                        _report("restore_consent_blocked", str(err))
                        return 1
                    return escalate("rollback db restore: " + str(e))
                try:
                    state, applying = _fresh_rollback_state(expected)
                except UpdateError as err:
                    _report("restore_consent_blocked", str(err))
                    return 1
                if "restore_staging" in applying:
                    _report("restore_consent_blocked", "rollback restore staging remains unverified")
                    return 1
                if restore_only:
                    _report("restore_consent_blocked", "database verified but the failed update needs review")
                    return 2
                # the DB is at the backup schema and the marker left
                # awaiting_consent: the hold is over — later failures
                # escalate normally (drainers up on a consistent DB)
                held_before = state.pop("restore_consent", None) is not None
                if applying.pop("restore_incomplete", None) or held_before:
                    journal_store.save_state(STATE_PATH, state)
            try:
                if applying.get("rollback"):
                    _cancel_unsent_notices()
            except UpdateError:
                _report("notice_cancel_failed", "rollback notice cancellation unverified — restart held")
                return 1
            try:
                continuation = update_policy.classify_recovery_target_continuation(
                    rollback=bool(applying.get("rollback")),
                    runtime_migration=bool(applying.get("runtime_migration")),
                    reinstall=bool(applying.get("reinstall")),
                    reinstall_done=bool(applying.get("reinstall_done")))
                if continuation in ("rollback", "rollback_runtime"):
                    if continuation == "rollback_runtime":
                        quiesce()       # drainers may have been restarted since
                    _restore_runtime(applying)
                    problems = service_management.retire_to_snapshot(applying.get('manifest_snapshot'), cfg=mcs_util.load_config(), paths=_service_paths())
                    if problems:
                        return escalate("membership: " + ",".join(problems))
                elif continuation == "undo_interrupted_migration":
                    if provider_recovery_needs_migration:
                        return _provider_migration_recovery_hold()
                    return _undo_interrupted_migration(state, applying, drainers, escalate)
                elif continuation == "manual_reinstall_required":
                    # an interrupted install.sh is never re-run unattended
                    # (operator-only) — a human finishes the upgrade
                    return escalate("reinstall_incomplete")
                if continuation == "forward_runtime":
                    try:
                        _use_migrated_runtime(applying["runtime_migration"])
                    except UpdateError as e:
                        return escalate(str(e))
                if provider_recovery_needs_migration:
                    try:
                        with _legacy_provider_migration_guard(
                                state, recovery_fds=(upd_fd, run_fd),
                                expected_mode=provider_recovery_mode) as before_publication:
                            update_migrations.migrate_provider_settings(
                                HOME, before_publication=before_publication,
                                before_effect=lambda: _verify_consolidation_source(applying),
                                allow_legacy_retire=applying.get("provider_settings_migration_required") is True)
                        if _provider_migration_needed():
                            raise ValueError("provider_migration_incomplete")
                    except (update_migrations.MigrationError, UpdateError, OSError, ValueError, TypeError, KeyError, RecursionError, ImportError):
                        return _provider_migration_recovery_hold()
                if not applying.get("rollback"):
                    if not _recovery_options_ready(applying):
                        return 2
                    try:
                        update_migrations.migrate_cloud_budget_defaults(HOME)
                    except update_migrations.MigrationError as error:
                        return escalate("resume cloud budget migration: " + str(error))
                    if "homecare_backup" not in applying:   # died before the child could: the board starts below
                        try:
                            record_homecare_copy(state)
                        except UpdateError as error:        # never keeps the update, and the collection, unfinished
                            applying["homecare_backup"] = None
                            journal_store.save_state(STATE_PATH, state)
                            _enqueue_notice("[MCS] 中断した更新の復旧は続けていますが、在宅台帳の更新前のコピーを残せませんでした。"
                                            f"この更新を元に戻すとき、在宅台帳は戻せないことがあります（{str(error)[:120]}）",
                                            notice_code="homecare_attention")
                _services_reconcile()
                if not _provider_recovery_ready():
                    return 1
                problems = drainers(_drainers_key(state, head))
                board_down = take_care_board_failure(problems)
                with care_board_held() if board_down else nullcontext():     # told below, no failed check
                    errors = _postcheck(state, target)
                if problems or errors:
                    return escalate("resume postcheck: "
                                    + ",".join(problems + errors))
                _enable_log_rotation()
                if board_down:
                    _enqueue_notice("[MCS] 中断した更新の復旧は続けています。" + board_down, notice_code="care_board_down")
                return _finish_resumed(state, applying, (upd_fd, run_fd))
            except UpdateError as e:
                return escalate("resume failed: " + str(e))
        if head_route == "previous":
            continuation = update_policy.classify_recovery_previous_continuation(
                held=held(), rollback=bool(applying.get("rollback")),
                runtime_migration=bool(applying.get("runtime_migration")), clean=clean)
            if continuation == "held_lost_rollback_target":
                # a held restore resolves ONLY through the head==target
                # rollback branch; landing here means the journal
                # drifted — escalate, never 'finish' into a wedge
                return escalate("restore_consent hold lost its "
                                "rollback target — refusing to classify")
            if continuation == "undo_interrupted_migration":
                # journaled the migration undo, then died before the reset
                return _undo_interrupted_migration(state, applying, drainers, escalate)
            result = "interrupted_pre_merge"
            if continuation == "reset_previous_tree":
                # crash mid-merge checkout without MERGE_HEAD — the
                # mixed-tree case stage-gating could never reach (F1)
                foreign = _local_changes_outside(target, prev)
                if foreign:
                    return escalate("local changes outside update: "
                                    + ",".join(foreign)[:160])
                if not _provider_recovery_ready(prev):
                    return 1
                _git_out(["reset", "--hard", prev])
                if _head_sha() != prev or not _tree_clean():
                    return escalate("prev tree could not be cleaned")
                result = "mixed_tree_reset"
            if not applying.get("rollback") and "post_merge" in stages:
                # The new code ran and its failed rollback reset the tree but
                # may not have re-rendered services: redo them, as _rollback_tree.
                try:
                    _cancel_unsent_notices()
                except UpdateError:
                    _report("notice_cancel_failed", "rollback notice cancellation unverified — restart held")
                    return 1
                try:
                    problems = service_management.retire_to_snapshot(
                        applying["manifest_snapshot"] if "manifest_snapshot" in applying
                        else state.get("manifest_snapshot"),
                        cfg=mcs_util.load_config(), paths=_service_paths())
                    _services_reconcile()
                except UpdateError as e:
                    return escalate("rollback services: " + str(e))
                if problems:
                    return escalate("membership: " + ",".join(problems))
                result = "post_merge_reverted"
            return _finish_recovery(state, result, removed)
        return escalate("unclassifiable repo state — "
                        f"HEAD={head[:12]} prev={str(prev)[:12]} "
                        f"target={str(target)[:12]} clean={clean}")
    except UpdateError as e:
        # A content hold is distinct from a Git measurement/operation failure.
        detail = str(e)
        return escalate(detail if detail.startswith("local changes outside update:")
                        else f"git unverifiable: {detail}")
    finally:
        if unfinished:
            start_care_board()          # whatever this pass decided, people can use their records
        for fd in (run_fd, upd_fd):
            if fd is not None:
                os.close(fd)


def _undo_interrupted_migration(state, applying, drainers, escalate) -> int:
    """An interrupted runtime migration is undone, never re-run unattended.
    Same order as rollback(): journal a rollback-shaped record, quiesce,
    then restore tree, venv and Hermes checkout; a pending restore consent
    holds with drainers stopped."""
    if applying.get("schema_bump") and applying.get("backup_path") and _adopted_marker():
        # before any journal rewrite, like the apply bail: writers stay stopped, a human decides
        quiesce()
        _report("runtime_restore_blocked", "restore_marker_adopted")
        return 1
    # Like rollback(): the venv keeps the new SDK pins, so refuse before any change.
    sdk_error = _standalone_sdk_rollback_error(
        {**applying, "prev_sha": applying["sha"]} if applying.get("rollback") else applying,
        mcs_util.load_config())
    if sdk_error:
        return escalate(sdk_error)
    if applying.get("rollback"):
        record, entry = applying, {**applying, "sha": applying["prev_sha"],
                                   "prev_sha": applying["sha"]}
    else:
        record, entry = _rollback_applying(applying, applying["sha"],
                                           applying.get("command_id")), applying
        state["applying"] = record
        journal(state, "rollback")      # crash-visible before quiesce
    attempt = journal_store.RollbackAttempt(state)
    quiesce()
    try:
        _freeze_schema_rollback(state, entry)
        expected_rollback = dict(state["applying"])
        records = _rollback_tree(entry, lambda report: _consent_hold(
            _fresh_rollback_state(expected_rollback)[0],
            RestoreConsentPending(report), entry.get("backup_path")),
            **({"expected_rollback": expected_rollback}
               if entry.get("schema_bump") and entry.get("backup_path") else {}))
        if entry.get("schema_bump") and entry.get("backup_path"):
            state, _current = _fresh_rollback_state(expected_rollback)
        _provider_rollback_preflight(_PROVIDER_SETTINGS_ONLY)
    except RestoreConsentPending as e:
        if entry.get("schema_bump") and entry.get("backup_path"):
            try:
                state, _current = _fresh_rollback_state(expected_rollback)
            except UpdateError as err:
                _report("restore_consent_blocked", str(err))
                return 1
        else:
            state = attempt.terminal_state(STATE_PATH, state)
            if state is None:
                return _rollback_unconfirmed()
        _consent_hold(state, e, entry.get("backup_path"))
        return 0
    except ProviderRollbackUnverified as e:
        _report("provider_rollback_blocked", str(e))
        return 1
    except Exception as e:
        try:
            _provider_rollback_preflight(_PROVIDER_SETTINGS_ONLY)
        except ProviderRollbackUnverified as error:
            _report("provider_rollback_blocked", str(error))
            return 1
        if entry.get("schema_bump") and entry.get("backup_path"):
            _report("restore_writer_state_unverified", str(e))
            return 1
        raise
    problems = drainers(_drainers_key(state, _head_sha()))
    board_down = take_care_board_failure(problems)
    if problems:
        return escalate("runtime migration rollback: " + ",".join(problems))
    state = attempt.terminal_state(STATE_PATH, state)
    if state is None:
        return _rollback_unconfirmed(board_down=board_down)
    if applying.get("rollback"):
        _drop_reverted(state, applying)
    state.setdefault("attempts", {})[applying.get("tag") or "?"] = {
        "result": "rolled_back", "at": time.time()}
    cid = record.get("command_id")
    if cid:
        _record_executed(state, cid, "rolled_back")
    state["applying"] = None
    state["stages"] = []
    state.pop("restore_consent", None)
    journal_store.save_state(STATE_PATH, state)
    _remove_marker()
    _report("rolled_back", "interrupted runtime migration undone")
    _enqueue_notice("[MCS] 中断されたPython 3.14への移行を元に戻しました。"
                    "scripts/mcs_upgrade.py で再度更新してください" + (f"\n{records}" if records else "") + board_down, notice_code="runtime_rolled_back")
    return 0


def _finish_recovery(state: dict, result: str, removed: list) -> int:
    if not _provider_recovery_ready():
        return 1
    # Keep the journal until workers are verified live; retry healthy workers
    # without bouncing them again for the same journal and checkout.
    _remove_marker()
    applying = state.get("applying") or {}
    dkey = _drainers_key(state, _head_sha())
    if _last_report().get("drainers_key") == dkey:
        problems = restart_agents(bounce=False)
    else:
        problems = restart_agents()
    board_down = take_care_board_failure(problems)
    if problems:
        _report("recovery_incomplete", "restart:" + ",".join(problems),
                drainers_key=dkey)
        return 1
    cid = applying.get("command_id")
    if cid:
        # consume the receipt — without this the next check would
        # re-apply the tag and loop crash→recover→apply (S9 followup)
        _record_executed(state, cid, "interrupted_recovered")
    _record_attempt(state, applying.get("tag"), result)
    state["applying"] = None
    state["stages"] = []
    state.pop("restore_consent", None)
    journal_store.save_state(STATE_PATH, state)
    _report(result, "removed locks: " + ",".join(removed))
    _enqueue_notice(f"[MCS] 更新が中断され復旧しました: {result}{board_down}",
                    notice_code="care_board_down" if board_down else "recovery_completed")
    return 0
