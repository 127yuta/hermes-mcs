"""run_check のローカル保全処理: 日次 backup、DB upkeep、prune、log rotation。

このモジュールは writer Ledger を開かない。開く sqlite3 connection は、取り下げた
在宅ケアの添付を片付けるための在宅ケア DB の読取り専用 connection と、期限を過ぎた訪問の録音を
消すための在宅ケア DB の短い connection だけである。
呼び出し元の run_check が run lock を保持したまま、既存の local_backup /
maintenance 処理へ対象パスと期限だけを渡す。
"""
from time import monotonic

import local_backup
import maintenance


def housekeeping(result, *, db, deadline):
    """Daily backups (ledger, then home-care records), attachment and
    pre-operation copy pruning and the daily database upkeep — each
    failure lands in errors without failing the run. Backup copies and
    their non-resumable verification start only when their own estimate fits
    the watchdog window (M7), keeping the finish snapshot's reserve; a
    skipped backup is recorded, not silently dropped."""
    if deadline is not None:
        import snapshots
        deadline = snapshots.snapshot_work_deadline(deadline, db)
    try:
        skipped = (local_backup.daily_backup(db) if deadline is None
                   else local_backup.daily_backup(db, deadline=deadline))
        if skipped == "skipped_disk_low":
            result["backup_skipped"] = "disk_low"
        elif skipped == "skipped_deadline":
            result["backup_skipped"] = "deadline"
        elif skipped == "staged":
            result["backup_staged"] = True
            result["backup_skipped"] = "deadline"
    except maintenance.MaintenanceError as e:
        result["errors"].append(f"backup: {e}")
    except Exception as e:
        result["errors"].append(f"backup: {type(e).__name__}")
    try:
        skipped = local_backup.daily_homecare_backup(deadline=deadline)
        if skipped:
            result["homecare_backup_skipped"] = skipped.removeprefix("skipped_")
    except maintenance.MaintenanceError as e:
        result["errors"].append(f"homecare_backup: {e}")
    except Exception as e:
        result["errors"].append(f"homecare_backup: {type(e).__name__}")
    try:
        import os
        import sqlite3

        import homecare_files

        if os.path.exists(local_backup.HOMECARE_DB):
            # read-only: pruning deletes files, never ledger rows, so the snapshot contract holds
            ledger = sqlite3.connect(f"file:{local_backup.HOMECARE_DB}?mode=ro", uri=True)
            ledger.row_factory = sqlite3.Row
            try:
                # raw SQL only: pruning predates any module schema and must not depend on the registry
                removed = homecare_files.prune_withdrawn(ledger, homecare_files.root_for(ledger))
                if removed:
                    result["homecare_files_pruned"] = removed
            finally:
                ledger.close()
    except Exception as e:
        result["errors"].append(f"homecare_files_prune: {type(e).__name__}")
    try:
        import os
        from contextlib import closing

        import homecare_audio_retention
        import homecare_store

        if os.path.exists(local_backup.HOMECARE_DB):
            # The care board removes expired visit sound every pass; this catches the days it does not run.
            # A bare connection (no migration, no module registry) only marks and removes what is due.
            with closing(homecare_store.connect(local_backup.HOMECARE_DB, (), migrate=False)) as ledger:
                counts = homecare_audio_retention.purge(ledger)
                if counts["expired"] or counts["removed"] or counts["orphans"]:
                    result["homecare_audio_purged"] = counts["removed"] + counts["orphans"]
                if counts["failed"]:
                    result["errors"].append("homecare_audio_purge: failed")
    except Exception as e:
        result["errors"].append(f"homecare_audio_purge: {type(e).__name__}")
    try:
        import recovery_postcheck
        verified = recovery_postcheck.verify_pending()
        if verified:
            result["recovery_postcheck"] = verified
    except Exception as e:
        result["errors"].append(f"recovery_postcheck: {type(e).__name__}")
    try:
        upkeep = maintenance.db_maintenance(db, deadline=deadline)
        if upkeep:
            result["db_maintenance"] = upkeep
    except maintenance.MaintenanceError as e:
        result["errors"].append(f"db_maintenance: {e}")
    except Exception as e:
        result["errors"].append(f"db_maintenance: {type(e).__name__}")
    if deadline is None or monotonic() < deadline:
        try:
            pruned = maintenance.prune_attachments(db)
            if pruned:
                result["attachments_pruned"] = pruned
        except Exception as e:
            result["errors"].append(f"prune: {type(e).__name__}")
    try:
        # every housekeeping pass, not only after a published daily copy:
        # a low disk skips that copy, and these old copies are what fills it
        pruned = local_backup.prune_operation_backups(db, deadline=deadline)
        if pruned:
            result["operation_backups_pruned"] = pruned
    except Exception as e:
        result["errors"].append(f"operation_backup_prune: {type(e).__name__}")
    try:
        # same decoupling: a low disk also stops the update preflight and the
        # apply, so the rotation must not wait for either to recover the room
        pruned = local_backup.prune_preupdate_backups()
        if pruned:
            result["preupdate_backups_pruned"] = pruned
    except Exception as e:
        result["errors"].append(f"preupdate_backup_prune: {type(e).__name__}")
    try:
        maintenance.prune_leftovers()
    except Exception as e:
        result["errors"].append(f"prune_leftovers: {type(e).__name__}")


def rotate_logs(result) -> None:
    """Every tick: housekeeping may be deferred for days by slow ticks,
    and rotation is one lstat per log unless a log is over the cap."""
    try:
        rotated = maintenance.rotate_log()
    except maintenance.MaintenanceError as e:
        result["errors"].append(f"log_rotate: {e}")  # fixed reason token
    except Exception as e:
        result["errors"].append(f"log_rotate: {type(e).__name__}")
    else:
        if isinstance(rotated, dict) and rotated.get("reason"):
            result["errors"].append(f"log_rotate: {rotated['reason']}")


def overdue_housekeeping(result, *, backup_overdue, run_housekeeping, rotate_logs) -> None:
    """Run the local-only housekeeping once its daily backup is overdue.

    An MCS failure or crash ends the tick before housekeeping; a long outage or
    manual re-login wait must not also stop the local daily backup. Once
    it is due (no backup yet, or the newest is overdue), run the local-only
    housekeeping — no MCS request, no send — and keep its errors."""
    rotate_logs(result)
    try:
        if backup_overdue():
            run_housekeeping(result)
    except Exception as e:
        result["errors"].append(f"housekeeping: {type(e).__name__}")
