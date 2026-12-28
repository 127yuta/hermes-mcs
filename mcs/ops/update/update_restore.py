"""Restore prior source and data evidence without weakening rollback fences."""
from __future__ import annotations
import os
import shutil
import sqlite3
import stat
import tempfile
import time
from pathlib import Path
from contextlib import suppress
import service_management  # noqa: E402
import mcs_tenant  # noqa: E402
import mcs_util  # noqa: E402
import update_journal as journal_store  # noqa: E402
import restore_evidence  # noqa: E402
import homecare_store  # noqa: E402
import update_offer  # noqa: E402
import update_homecare  # noqa: E402
import ledger  # noqa: E402
import notify_spool  # noqa: E402
import notify_reconcile  # noqa: E402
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
import mcs_restore  # noqa: E402
import cloud_inference  # noqa: E402,F401 - rollback cloud-contract validation
from mcs_util import REPO, file_sha256 as _file_sha256  # noqa: E402
from safe_io import fsync_dir, fdopen_owned  # noqa: E402

from update_execution import (
    _record_attempt,
)
from update_lifecycle_context import (
    DATA,
    LEDGER,
    RESTORE_REPORT_PATH,
    RestoreConsentPending,
    STATE_PATH,
    UpdateError,
    _CARD_LAYOUT_RE,
    _STAGING_KEYS,
    _STAGING_NAME,
    _record_executed,
    _reinstall_review_steps,
    _report,
    _service_paths,
)
from update_preflight import (
    _fresh_rollback_state,
    _manual_reinstall_command,
    _provider_rollback_preflight,
    _standalone_sdk_rollback_error,
    _standalone_target_supported,
)
from update_repository import (
    _git,
    _git_out,
    _head_sha,
    _local_changes_outside,
    _tree_clean,
)
from update_runtime_migration import (
    _check_runtime_restore,
    _restore_runtime,
    _services_reconcile,
)

def _consent_hold_record(e, backup_path) -> dict:
    """The restore_consent hold record — the SAME report_id binds every
    later ops.restore_approve receipt, so all three hold sites build it
    identically."""
    return {"report_id": e.report["report_id"],
            "backup_path": backup_path,
            "backup_sha256": e.report["backup_sha256"],
            "backup_schema": e.report["backup_schema"],
            "intervening_messages": e.report["intervening_messages"],
            "external_effect_rows": e.report["external_effect_rows"],
            "at": time.time()}


def _consent_hold(state, e, backup_path) -> str:
    """Persist a consent hold (record + state save + operator-facing
    pending report). Returns the binding report_id."""
    rid = e.report["report_id"]
    state["restore_consent"] = _consent_hold_record(e, backup_path)
    journal_store.save_state(STATE_PATH, state)
    guidance = ("承認した人の登録を確認できないため、承認を残して復元を保留しています。"
                "設定と在宅台帳が読めるようになったら、mcs_update.py recover で再確認できます。"
                "損失報告を確認したうえで、Macの端末から mcs_update.py restore-approve で改めて承認することもできます。"
                if e.unverified else
                "restore_report.json を確認し、登録した開発者がチャットの /mcs で、または端末の "
                "mcs_update.py restore-approve で承認してください（ops.restore_approve）。")
    _report("restore_consent_pending", rid + " — " + guidance + restore_evidence.RESTORE_LOSS_NOTICE)
    return rid


def _rollback_applying(entry, prev_sha, command_id) -> dict:
    """The rollback-shaped 'applying' journal record (mirrored by
    mcs_recover's rollback_shaped check): target is entry's prev_sha."""
    return {
        "tag": "rollback:" + (entry.get("tag") or "?"),
        "sha": entry["prev_sha"],
        "prev_sha": prev_sha,
        "rollback": True,
        # Every writer of this record persists restore_incomplete before any
        # tree, runtime or DB change; older records may not, so recovery must
        # not read a missing freeze as "nothing changed" without this flag.
        "hold_before_change": True,
        "plugin_changed": entry.get("plugin_changed"),
        "schema_bump": entry.get("schema_bump"),
        "backup_path": entry.get("backup_path"),
        **({"homecare_backup": entry["homecare_backup"]} if entry.get("homecare_backup") else {}),
        **({"homecare_loss": entry["homecare_loss"]} if "homecare_loss" in entry else {}),
        "manifest_snapshot": entry.get("manifest_snapshot"),
        **({"runtime_migration": entry["runtime_migration"]}
           if entry.get("runtime_migration") else {}),
        **({"reinstall_started": False}
           if entry.get("reinstall_started") is False and not entry.get("reinstall_done") else {}),
        **({"target_kind": "release"} if entry.get('target_kind') == 'release' else {}),
        **({"release_ref": entry["release_ref"]} if "release_ref" in entry else {}),
        "command_id": command_id,
        "at": time.time()}


def _hold_rollback_for_consent(state, e, tag, command_id,
                               reason) -> int:
    """Rollback reached the DB replace and is held on consent: keep
    drainers stopped, both markers up, and a rollback-shaped 'applying'
    record — the tree is already reset to prev_sha, so the next recover
    pass must see head == target and reach _restore_db again (an
    apply-shaped record would classify as head == prev and drop the
    consent hold without ever restoring)."""
    rid = e.report["report_id"]
    entry = state["applying"]
    if not entry.get("rollback"):
        state["applying"] = _rollback_applying(
            entry, entry.get("sha"), command_id or entry.get("command_id"))
    reason += " (rollback held: consent pending " + rid[:16] + "…)"
    if command_id:
        _record_executed(state, command_id, "failed", reason)
    _record_attempt(state, tag, "failed", reason)
    _consent_hold(state, e, state["applying"].get("backup_path"))
    return 2


def _rollback_backup_error(entry: dict) -> str | None:
    """A schema-bump rollback restores its preupdate backup.
    Maintenance retains actionable references, but a missing or invalid
    copy must still block rollback. rollback() checks it before journaling or resetting:
    old code must never be left running against the newer schema. (The
    apply bail path keeps reset-then-escalate: its backup is fresh and
    its journal must stay classifiable as a pending restore.)"""
    if not entry.get("schema_bump"):
        return None
    path = entry.get("backup_path")
    if not isinstance(path, str) or not path.strip():
        return "backup_invalid: missing or invalid backup path"
    if _adopted_marker():
        return "restore_marker_adopted"
    if ledger.valid_mcs_db(path):
        try:
            mcs_restore.verify_restore_tenant(Path(DATA).parent, path, "ledger", static=True)
        except mcs_restore.RestoreConsentError:
            return "restore_tenant_unverified"
        return None
    return "backup_invalid: " + path


def _adopted_marker() -> bool:
    """The backup-adoption marker stands. Its bytes and inode are bound by
    writers_resumed, so an update restore must never rewrite it."""
    marker = notify_spool.restore_pending(DATA)
    return bool(marker) and marker.get("by") == "mcs_backup_restore"


def _restore_entered(state: dict) -> bool:
    """A DB restore already began: a consent record, or a restore marker that is
    not the backup-adoption marker (an unreadable one counts, fail closed)."""
    marker = notify_spool.restore_pending(DATA)
    return bool(state.get("restore_consent")) or (
        marker is not None and marker.get("by") != "mcs_backup_restore")


def _target_card_layout(ref: str) -> int:
    """The card layout the code at ref renders; 1 before the constant existed."""
    path = "mcs/notify/notify_cards.py"
    r = _git(["show", f"{ref}:{path}"])
    if r.returncode != 0:
        # Only a successfully read tree can establish that this predates cards.
        # A listed but unreadable blob (or an unreadable tree) is not legacy.
        if not _git_out(["ls-tree", "-z", ref, "--", path]):
            return 1
        raise UpdateError("target_card_layout_unreadable")
    m = _CARD_LAYOUT_RE.search(r.stdout)
    return int(m.group(1)) if m else 1


def _rollback_layout_error(entry: dict) -> str | None:
    """Refuse a rollback whose target code cannot read the stored card layout.

    Old code has no guard for cards of a newer layout: it reads them as
    drifted and re-renders/re-sends every one. Refuse before any side
    effect; the way back is the human-consent restore, not old code on a
    newer ledger. Checks the DB that will be live after the rollback and
    passes only on a readable MAX(layout) or a provably absent cards table —
    a DB that cannot be read is unverified, never safe."""
    path = (entry["backup_path"] if entry.get("schema_bump")
            and entry.get("backup_path") else LEDGER)
    if not os.path.isfile(path):
        return None
    try:
        con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro",
                              uri=True)
        try:
            columns = {row[1] for row in con.execute(
                "PRAGMA table_info(notification_cards)")}
            if "layout" not in columns:
                # no cards table, or a schema older than the layout column:
                # every card is layout 1 and nothing can be misread
                return None
            # Revoked/deleted cards remain sweep inputs and may owe a remote
            # revoke or a new render. Their stored layout is still a rollback
            # contract; delivery state alone cannot prove they are disposable.
            stored = con.execute(
                "SELECT COALESCE(MAX(layout),1) FROM notification_cards"
            ).fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as e:
        if path != LEDGER:
            # an unreadable backup already fails closed downstream:
            # rollback() rejects it in _rollback_backup_error and the bail
            # path's _restore_db escalates with writers stopped. Keep the
            # backup validation in those paths; recovery preserves an
            # incomplete restore until the bound target is restored.
            return None
        return f"rollback_layout_unverified: {e}"
    try:
        target = _target_card_layout(entry["prev_sha"])
    except UpdateError as e:
        return f"rollback_layout_unverified: {e}"
    if stored <= target:
        return None
    return (f"rollback_blocked_layout_floor: ledger layout {stored} > "
            f"target layout {target} ({entry['prev_sha'][:12]})")


def _rollback_reach(ref: str, schema_bump, back_to: str = "HEAD") -> str:
    """What returning from ``ref`` to ``back_to`` would need: ``program`` alone, also the
    ``homecare`` ledger, ``none`` (another ledger changes its form), or ``unverified``."""
    if schema_bump:
        return "none"
    return _homecare_rollback_support(ref, back_to)[0]


def _homecare_rollback_support(ref: str, back_to: str) -> tuple[str, bool]:
    """Record the destination's retention capability, not today's (changeable) presence of audio."""
    try:
        if not os.path.lexists(homecare_store.default_path(Path(DATA).parent)):
            return "program", False
        now, then = update_homecare.target_migrations(back_to), update_homecare.target_migrations(ref)
    except (UpdateError, OSError, ValueError):
        return "unverified", False
    needs_copy = any(len(steps) > len(now.get(module, ())) for module, steps in then.items())
    return ("homecare" if needs_copy else "program"), update_homecare.supports_audio_retention(now)


def _rollback_refusal(entry: dict) -> str | None:
    """Why the rollback of ``entry`` may not start, from the checks that need no home-care ledger."""
    return (_rollback_backup_error(entry) or _rollback_layout_error(entry)
            or _standalone_sdk_rollback_error(entry, mcs_util.load_config()))


def _recovery_tool_error() -> str | None:
    """Why the installed watchdog could not put the home-care records back after a rollback that died.

    An older one drops the journal that says where they are. Without a watchdog only this program recovers."""
    if not update_offer.recovery_tool_outdated(REPO, _service_paths().recovery_dir):
        return None
    return ("recovery_tool_outdated: 復旧ツールがこの版と異なります。設定と更新記録を保持し、"
            "担当者に導入設定の照合と復旧ツールの更新を依頼してから、もう一度戻してください。")


def rollback_outlook(entry: dict) -> dict:
    """What undoing ``entry`` needs, judged by rollback()'s own checks before anything stops.

    The recovery tool is left to the reader: reinstalling it changes the answer without a new check."""
    prev = entry["prev_sha"]
    outlook = {"to_name": prev[:12], "gate": False, "reason": None, "homecare_copy": None}
    try:
        outlook["to_name"] = next(iter(_git_out(["tag", "--points-at", prev]).split()), prev[:12])
        outlook["gate"] = bool(_git_out(["ls-tree", prev, "--", "mcs/core/update_developers.py"]))
        if entry.get("schema_bump"):
            return {**outlook, "reach": "none", "reason": "ledger_schema"}
        _provider_rollback_preflight(prev)
        _check_runtime_restore(entry)
        refused = _rollback_refusal(entry)
        reach, outlook["audio_retention"] = _homecare_rollback_support(entry["sha"], prev)
        if refused is None and reach == "homecare":
            # The ledger may not have been opened by the new version yet, so ask about the copy itself.
            refused = update_homecare.copy_error(entry.get("homecare_backup"), prev)
        if refused:
            raise UpdateError(refused)
    except (UpdateError, OSError, ValueError) as error:
        return {**outlook, "reach": "none", "reason": str(error).split(":")[0][:80]}
    if reach == "homecare":
        outlook["homecare_copy"] = entry["homecare_backup"]["path"]
    return {**outlook, "reach": reach}


def _restore_homecare(entry: dict, required: bool) -> str:
    """The home-care half of a rollback; without a person's agreement (``required``) a copy that
    cannot be used never keeps the program, and with it the collection, from going back."""
    try:
        return update_homecare.restore(entry, _replace_database)
    except UpdateError as error:
        put_back_homecare()                 # a copy already in place never meets the older program half-restored
        # An optional copy can be unavailable. An unknown tenant always blocks rollback.
        if required or str(error).partition(":")[0] == "restore_tenant_unverified":
            raise
        return f"在宅の記録は更新前の状態に戻せませんでした（{str(error)[:120]}）"


def put_back_homecare() -> str:
    """After a rollback that stopped before the program returned: see update_homecare.put_back.

    Without a journaled attempt no copy was staged or put in place, so there is nothing to undo."""
    state = journal_store.load_state(STATE_PATH)
    if not state.get("_corrupt") and state.get("applying") is None:
        return ""
    try:
        _settle_staging(os.path.dirname(LEDGER))
        return update_homecare.put_back(_replace_database)
    except OSError as error:
        raise UpdateError(f"homecare_put_back_failed: {error}") from error


def _rollback_tree(entry: dict, on_hold=None, *, expected_rollback=None, homecare_required=False) -> str:
    """Restore tracked files to prev_sha — shared by rollback() and the
    post-merge failure path. Returns what to tell people about the
    home-care records. Caller holds both locks and drainers are
    already quiesced. Do not additionally delete untracked paths just
    because their names occur in the update diff; ownership is unproven."""
    prev = entry["prev_sha"]
    backup_path = entry.get("backup_path")
    if entry.get("schema_bump") and (not isinstance(backup_path, str) or not backup_path.strip()):
        raise UpdateError("backup_invalid: missing or invalid backup path")
    if entry.get("schema_bump") and _adopted_marker():
        raise UpdateError("restore_marker_adopted")   # before any tree change
    if expected_rollback is not None:
        _fresh_rollback_state(expected_rollback)
    _provider_rollback_preflight(prev)
    if mcs_util.load_config().get("runtime_mode") == "standalone" and not _standalone_target_supported(prev):
        raise UpdateError("standalone_runtime_missing_in_target")
    err = _rollback_layout_error(entry)
    if err:
        raise UpdateError(err)
    foreign = _local_changes_outside(entry.get("sha"), prev)
    if foreign:
        raise UpdateError("local changes outside update: " + ",".join(foreign)[:160])
    # runtime first: once the tree is back on prev, an older updater that
    # knows nothing of runtime_migration may run the next recovery
    _restore_runtime(entry)
    records = _restore_homecare(entry, homecare_required)
    try:
        _git_out(["reset", "--hard", prev])
        if _head_sha() != prev or not _tree_clean():
            raise UpdateError("rollback_verify_failed")
    except UpdateError:
        if _head_sha() != prev:         # the newer program stays: so do its records
            put_back_homecare()
        raise
    if entry.get("reinstall"):
        # install.sh may have replaced these even when it failed; only install.sh places them.
        # A closed or full stdout must not cut the rollback short before the DB restore.
        with suppress(OSError, ValueError):
            installer = _manual_reinstall_command(entry)
            print("再導入で入れ替えたローカルAIの起動設定と復旧ツールは元に戻していません。")
            if installer is None:
                print(*_reinstall_review_steps(), sep="\n")
            else:
                print("巻戻しの完了後、利用者の確認を得てから更新前の版で再導入してください。", installer, sep="\n")
    if entry.get("schema_bump") and entry.get("backup_path"):
        expected = expected_rollback
        _restore_db(entry["backup_path"], on_hold=on_hold)
        if expected is not None:
            _fresh_state, current = _fresh_rollback_state(expected)
            if "restore_staging" in current:
                raise UpdateError("rollback_restore_staging_unverified")
    _cancel_unsent_notices()
    problems = service_management.retire_to_snapshot(entry.get('manifest_snapshot') if 'manifest_snapshot' in entry else journal_store.load_state(STATE_PATH).get('manifest_snapshot'), cfg=mcs_util.load_config(), paths=_service_paths())
    _services_reconcile()
    if problems:
        raise UpdateError("membership: " + ",".join(problems))
    return records


def _cancel_unsent_notices() -> int:
    """After a tree rollback, a queued never-attempted render still
    carries the newer renderer's spec (e.g. preview_text, post_actions),
    which the restored worker rejects forever while the runner counts it
    as live. Cancel it — the restored dispatch issues a fresh notice
    render for the same event, and the restored sweep a fresh card render
    for the unbound intents or drift, as for a moved route. Unverifiable queued work holds the restart."""
    if not os.path.isfile(LEDGER):
        return 0
    try:
        con = sqlite3.connect(Path(LEDGER).resolve().as_uri() + "?mode=rw",
                              uri=True, timeout=30)
        try:
            with con:
                con.execute("BEGIN IMMEDIATE")
                now = time.time()
                tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "notification_renders" not in tables:
                    if {"notification_delivery_attempts", "notification_intent_cards"} & tables:
                        raise sqlite3.DatabaseError("notice_renders_unverified")
                    return 0
                if not con.execute("SELECT 1 FROM notification_renders WHERE state='queued' LIMIT 1").fetchone():
                    return 0
                columns = {row[1] for row in con.execute("PRAGMA table_info(notification_renders)")}
                # Schema 7 predates outbox-linked notice renders. Only its card renders
                # have a verifiable reissue path without an intent_event_id.
                event_column = "intent_event_id"
                if "intent_event_id" not in columns and con.execute("PRAGMA user_version").fetchone()[0] == 7:
                    event_column = "NULL"
                rows = con.execute(
                    f"SELECT delivery_id,card_id,{event_column} "
                    "FROM notification_renders r WHERE state='queued' "
                    "AND NOT EXISTS ("
                    "SELECT 1 FROM notification_delivery_attempts a "
                    "WHERE a.delivery_id=r.delivery_id "
                    "AND a.state IN ('granted','unknown'))").fetchall()
                for delivery_id, card_id, event_id in rows:
                    if card_id is None and event_id is None:
                        raise sqlite3.DatabaseError("notice_event_unverified")
                    con.execute(
                        "UPDATE notification_renders SET state='cancelled',"
                        "updated_at=? WHERE delivery_id=? AND state='queued'",
                        (now, delivery_id))
                    if card_id is None:
                        con.execute(
                            "UPDATE notify_outbox SET next_try=?,updated_at=? "
                            "WHERE event_id=? AND state='pending'",
                            (now, now, event_id))
                    else:
                        con.execute(
                            "UPDATE notification_intent_cards SET "
                            "delivery_id=NULL,required_render_rev=0 "
                            "WHERE delivery_id=?", (delivery_id,))
            return len(rows)
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise UpdateError("notice_cancel_failed") from exc


def _reconcile_restored() -> None:
    """Post-swap journal-vs-DB reconcile while writers stay quiesced —
    on failure the restore_pending marker stays up (send grants keep
    denying) and the caller escalates for the next pass to retry."""
    # The captured writer belongs to the newer generation. Opening a restored
    # older DB through it would migrate it before the old tree resumes. Keep
    # the restored marker and the existing incomplete-restore journal instead.
    version = restore_evidence.database_version(LEDGER)
    if version != ledger.SCHEMA_VERSION:
        state = journal_store.load_state(STATE_PATH)
        applying = state.get("applying")
        if isinstance(applying, dict):
            applying["restore_incomplete"] = True
            journal_store.save_state(STATE_PATH, state)
        raise UpdateError("restore_reconcile_schema_blocked")
    restored = ledger.Ledger(LEDGER)
    try:
        report = notify_reconcile.reconcile_after_restore(restored, mcs_util.load_config())
        if report.get("journal_incomplete"):
            raise ValueError("restore_journal_incomplete")
    except Exception as e:
        raise UpdateError(
            f"restore_reconcile_failed: {type(e).__name__}") from e
    finally:
        restored.close()


def _staging_record(state):
    """(state, applying, record) of a usable journal — OSError otherwise."""
    if state.get("_corrupt"):
        raise OSError("restore_staging_journal_corrupt")
    applying = state.get("applying")
    if not isinstance(applying, dict):
        raise OSError("restore_staging_unjournaled")
    record = applying.get("restore_staging")
    if record is not None and not (
            isinstance(record, dict) and set(record) == {"name", *_STAGING_KEYS}
            and isinstance(record["name"], str) and _STAGING_NAME.fullmatch(record["name"])
            and all(type(record[key]) is int for key in _STAGING_KEYS)):
        raise OSError("restore_staging_record_invalid")
    return applying, record


def _staging_matches(dfd, record) -> bool | None:
    """None when the recorded name is gone; whether it is provably ours."""
    try:
        st = os.stat(record["name"], dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1
            and st.st_uid == os.getuid() == record["uid"]
            and (st.st_dev, st.st_ino) == (record["dev"], record["ino"]))


def _remove_staging_if_ours(directory, record) -> bool | None:
    """Unlink the recorded copy only when it is provably ours; the result of
    _staging_matches tells the caller what was found."""
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        matches = _staging_matches(dfd, record)
        if matches:
            os.unlink(record["name"], dir_fd=dfd)
            os.fsync(dfd)
    finally:
        os.close(dfd)
    return matches


def _settle_staging(directory) -> None:
    """Under both locks, before a new copy: remove the recorded copy of an
    interrupted restore, or keep everything and refuse when it cannot be
    proven to be that copy."""
    state = journal_store.load_state(STATE_PATH)
    applying, record = _staging_record(state)
    if record is None:
        return
    if _remove_staging_if_ours(directory, record) is False:
        raise OSError("restore_staging_identity_changed")
    applying.pop("restore_staging")
    journal_store.save_state(STATE_PATH, state)


def _release_staging(directory, record, journaled=True) -> None:
    """After this attempt: remove our copy if it is still exactly ours and
    drop its record; a mismatch keeps both for a human."""
    if _remove_staging_if_ours(directory, record) is False:
        return
    if not journaled:
        return
    state = journal_store.load_state(STATE_PATH)
    applying, current = _staging_record(state)
    if current == record:
        applying.pop("restore_staging")
        journal_store.save_state(STATE_PATH, state)


def _replace_database(backup_path, expected_sha, before_replace, *, database=None, prepare_homecare=None):
    """Stage and verify the backup before checkpointing and replacing the live DB.
    The staging copy is journaled (applying.restore_staging) before any byte
    of the backup is copied; there is no unjournaled fallback. ``database``
    is the file to replace: the home-care ledger, or LEDGER when None. Only a home-care
    copy may need access ends carried across after its hash is checked, before the swap."""
    if prepare_homecare is not None and database is None:
        raise OSError("unexpected_homecare_prepare")
    kind = "ledger" if database is None else "homecare"
    database = LEDGER if database is None else database
    directory = os.path.dirname(database)
    _settle_staging(directory)
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".restore.", suffix=".db")
    try:
        created = os.fstat(fd)
    except BaseException:
        with suppress(OSError):
            os.close(fd)
        # Without the inode witness this path cannot be safely removed.
        raise
    own = {"name": os.path.basename(temporary), "dev": created.st_dev,
           "ino": created.st_ino, "uid": created.st_uid}
    journaled = False
    try:
        with fdopen_owned(fd, "wb") as dst:
            state = journal_store.load_state(STATE_PATH)
            applying, _ = _staging_record(state)
            applying["restore_staging"] = own
            journal_store.save_state(STATE_PATH, state)
            journaled = True
            with open(backup_path, "rb") as src:
                shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        if _file_sha256(temporary) != expected_sha:
            raise OSError("backup_changed_during_restore")
        if prepare_homecare is not None:
            prepare_homecare(temporary)
            if any(os.path.lexists(temporary + suffix) for suffix in ("-wal", "-shm", "-journal")):
                raise OSError("staging_sidecars_remaining")
            with open(temporary, "rb") as prepared:
                os.fsync(prepared.fileno())
        candidate = sqlite3.connect(
            Path(temporary).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            if candidate.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise OSError("backup_integrity_failed")
            mcs_tenant.verify_database(Path(DATA).parent, candidate, kind)
        finally:
            candidate.close()
        # Preserve committed WAL contents even if the subsequent replace fails.
        # SQLite owns journal removal; never unlink a live WAL by hand.
        live = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw",
                               uri=True, timeout=5)
        try:
            mcs_tenant.verify_database(Path(DATA).parent, live, kind)
            if live.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
                raise OSError("live_checkpoint_busy")
            if live.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise OSError("live_journal_busy")
        finally:
            live.close()
        # = deployment/recovery/mcs_recover._replace_database: same lexists
        # sidecar rule, kept as an independent copy (recovery must run
        # without the repo's modules)
        if any(os.path.lexists(database + suffix)
               for suffix in ("-wal", "-shm", "-journal")):
            raise OSError("live_sidecars_remaining")
        before_replace()
        os.replace(temporary, database)
        fsync_dir(directory, require_dir=False)
    except mcs_tenant.TenantError:
        raise UpdateError("restore_tenant_unverified") from None
    except sqlite3.Error as exc:
        raise OSError("restore_database_unverifiable") from exc
    finally:
        with suppress(OSError):          # never mask the restore's own failure
            _release_staging(directory, own, journaled)


def _restore_db(backup_path: str, on_hold=None) -> None:
    """Verified restore — validate the backup before touching the live
    DB. Skips when the live schema already matches the backup (a failed
    apply may never have migrated). Stages the private copy, verifies its
    approved hash, then checkpoints the live DB before replacement so a
    failed copy cannot erase committed WAL data. Callers quiesce every writer.
    A real replace requires a per-restore human consent receipt bound
    to the exact backup bytes/schema/loss report (R2 — an earlier
    update or rollback approval does not substitute): missing consent
    raises RestoreConsentPending and callers must HOLD, not unwind.
    Loses records written between apply and restore; Discord posts
    already sent cannot be retracted (design R2)."""
    marker = notify_spool.restore_pending(DATA)
    if marker and marker.get("unreadable"):
        raise UpdateError("restore_marker_unreadable")
    if marker and marker.get("by") == "mcs_backup_restore":
        # Rewriting the adoption marker would revoke writers_resumed for good
        # (it binds the marker's bytes and inode); a human decides instead.
        raise UpdateError("restore_marker_adopted")
    if not ledger.valid_mcs_db(backup_path):
        raise UpdateError("backup_invalid: " + backup_path)
    live_ver = restore_evidence.database_version(LEDGER)
    if live_ver is None:
        raise UpdateError("live_db_unreadable")
    back_ver = restore_evidence.database_version(backup_path)
    try:
        # Even an equal-version retry may release a delivery hold.
        mcs_restore.verify_restore_tenant(Path(DATA).parent, LEDGER, "ledger", static=False)
        mcs_restore.verify_restore_tenant(Path(DATA).parent, backup_path, "ledger", static=True)
    except mcs_restore.RestoreConsentError:
        raise UpdateError("restore_tenant_unverified") from None
    if live_ver == back_ver:
        # A remaining restore marker still requires reconciliation. A prior
        # swap may already have restored the backup version; version equality
        # alone must not finish a schema-blocked or interrupted reconcile.
        if marker is not None:
            if notify_spool.restore_awaiting_consent(DATA) is not None:
                try:
                    notify_spool.mark_restored(DATA, backup_path=backup_path,
                                               by="mcs_update")
                except OSError as e:
                    raise UpdateError(
                        f"restore_marker_failed: {e}") from e
            _reconcile_restored()
        return
    # Sender hold BEFORE measuring the loss — a grant slipping between
    # the count and the swap would lose its record silently.
    try:
        notify_spool.mark_restored(DATA, backup_path=backup_path,
                                   by="mcs_update",
                                   phase="awaiting_consent")
    except OSError as e:
        raise UpdateError(f"restore_marker_failed: {e}") from e
    try:
        report = restore_evidence.create_loss_report(
            live_path=LEDGER, backup_path=backup_path, report_path=RESTORE_REPORT_PATH)
    except restore_evidence.RestoreEvidenceError as exc:
        raise UpdateError(str(exc)) from exc
    try:
        # re-pin the hold with the report identity so operators and the
        # watchdog can correlate marker <-> restore_report.json
        notify_spool.mark_restored(DATA, backup_path=backup_path,
                                   by="mcs_update",
                                   phase="awaiting_consent",
                                   report_id=report["report_id"])
    except OSError as e:
        raise UpdateError(f"restore_marker_failed: {e}") from e
    if on_hold is not None:
        on_hold(report)  # Persist the freeze before even an approved swap can fail.

    def require_consent():
        try:
            if restore_evidence.find_restore_consent(report, live_path=LEDGER) is None:
                raise RestoreConsentPending(report)
        except restore_evidence.RestoreApproverUnverified:
            raise RestoreConsentPending(report, unverified=True) from None

    def before_replace():
        # Staging a large backup takes time. Nothing has been replaced yet.
        require_consent()
        notify_spool.mark_restored(DATA, backup_path=backup_path, by="mcs_update",
                                   report_id=report["report_id"])

    require_consent()
    # Mark BEFORE the file swap: a crash after the replace but before
    # the marker write must not leave senders running against a rewound
    # DB. A stale marker is harmless — the next tick's reconcile finds
    # nothing to hold and clears it.
    try:
        _replace_database(backup_path, report["backup_sha256"], before_replace)
    except OSError as e:
        # A failed swap after the restored marker was written must still
        # hold writers on the live newer schema. Callers honor this marker.
        try:
            notify_spool.mark_restored(
                DATA, backup_path=backup_path, by="mcs_update",
                phase="awaiting_consent", report_id=report["report_id"])
        except OSError as marker_error:
            _consent_hold(journal_store.load_state(STATE_PATH), RestoreConsentPending(report), backup_path)
            raise UpdateError(f"restore_marker_failed: {marker_error}") from e
        raise UpdateError(f"restore_failed: {e}") from e
    if not ledger.valid_mcs_db(LEDGER):
        raise UpdateError("restore_verify_failed")
    # The DB just rewound — records of sends between the backup and now
    # are gone while the remote messages/journal survive. Reconcile
    # journal vs restored DB here, while drainers are still quiesced;
    # if it fails the restore_pending marker stays up (send grants keep
    # denying) and the escalate path reports it for the next tick to
    # retry.
    _reconcile_restored()
