"""Carry the home-care records through an update and back: one copy taken while nothing writes them, and its return."""
from __future__ import annotations
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import homecare_audio  # noqa: E402
import homecare_audio_retention  # noqa: E402
import homecare_sessions  # noqa: E402
import homecare_store  # noqa: E402
import local_backup  # noqa: E402
import mcs_tenant  # noqa: E402
import update_journal as journal_store  # noqa: E402
from mcs_util import file_sha256 as _file_sha256  # noqa: E402

from update_lifecycle_context import (
    DATA,
    STATE_PATH,
    UpdateError,
)
from update_repository import (
    _git_out,
    _head_sha,
)

_BLOCKED = "rollback_blocked_homecare_schema"
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _ledger() -> Path:
    return homecare_store.default_path(Path(DATA).parent)


def take_copy() -> dict | None:
    """A verified copy and what identifies it, or None without a ledger. The caller stopped every writer first."""
    path = local_backup.preupdate_homecare_backup()
    if path is None:
        return None
    with closing(_static(path)) as db:
        return {"path": path, "sha256": _file_sha256(path),
                "migrations": dict(db.execute("SELECT module,MAX(number) FROM schema_migrations GROUP BY module"))}


def copy_for(prev) -> dict | None:
    """``take_copy`` for an update whose own copy was never recorded. None also when the ledger
    has moved past what the code at ``prev`` reads: that is no copy from before the update."""
    copy = take_copy()
    if copy is not None and copy_error(copy, prev) is not None:
        local_backup.discard_homecare_preupdate(copy["path"])
        return None
    return copy


def _static(path) -> sqlite3.Connection:
    """A finished copy, read without creating SQLite's side files next to it."""
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def target_migrations(ref: str) -> dict:
    """The home-care migrations the code at ref ships per module; empty before the feature existed."""
    listed = _git_out(["ls-tree", "-r", "-l", "-z", ref, "--", "mcs/homecare"])
    if not listed:
        return {}
    rows = [row.split("\t", 1) for row in listed.split("\0") if "/migrations/" in row]
    if not rows:
        raise UpdateError("target_homecare_migrations_missing")
    blobs = [(path, *meta.split()[2:4]) for meta, path in rows]
    # One git call for all the files: the listed sizes split its output, and the total proves nothing was altered.
    content = _git_out(["show", *(oid for _path, oid, _size in blobs)]).encode()
    if len(content) != sum(int(size) for _path, _oid, size in blobs):
        raise UpdateError("target_homecare_migrations_unreadable")
    files, start = [], 0
    for path, _oid, size in blobs:
        files.append((path, content[start:start + int(size)]))
        start += int(size)
    return homecare_store.shipped_migrations(files)


def _unopenable(db, prev) -> str | None:
    """Why the code at ``prev`` could not open this home-care database, or None."""
    shipped = target_migrations(prev)
    if not shipped:                     # from before the feature: it never opens the file
        return None
    newer = [f"{module} {stored} > {len(shipped.get(module, ()))}" for module, stored in
             db.execute("SELECT module,MAX(number) FROM schema_migrations GROUP BY module ORDER BY module")
             if type(stored) is int and stored > len(shipped.get(module, ()))]
    if newer:
        return f"{_BLOCKED}: ledger {', '.join(newer)} ({prev[:12]})"
    if homecare_store.recorded_versions(db, shipped) is None:
        return "rollback_homecare_unverified: migration record does not match the target"
    return None


def _rollback_homecare_error(entry: dict) -> str | None:
    """Why the code this rollback returns to could not open the home-care ledger as it is now.

    A missing ledger passes; a ledger or target that cannot be read is unverified, never safe."""
    path = _ledger()
    if not os.path.lexists(path):
        return None
    try:
        with closing(homecare_store.connect_readonly(path)) as db:
            mcs_tenant.verify_database(Path(DATA).parent, db, "homecare")
            return _unopenable(db, entry["prev_sha"])
    except mcs_tenant.TenantError:
        return "restore_tenant_unverified"
    except (UpdateError, sqlite3.Error, OSError, ValueError) as e:
        return f"rollback_homecare_unverified: {e}"


def copy_error(copy, prev) -> str | None:
    """Why the copy recorded by the update cannot replace the ledger for the code at ``prev``."""
    if not isinstance(copy, dict) or not isinstance(copy.get("path"), str) \
            or not isinstance(copy.get("sha256"), str) or not _SHA256.fullmatch(copy["sha256"]):
        return "homecare_copy_not_recorded"
    try:
        if os.path.islink(copy["path"]) or _file_sha256(copy["path"]) != copy["sha256"]:
            return "homecare_copy_changed"
        if not local_backup.valid_homecare_copy(copy["path"]):
            return "homecare_copy_invalid"
        with closing(_static(copy["path"])) as db:
            mcs_tenant.verify_database(Path(DATA).parent, db, "homecare")
            return "homecare_copy_wrong_version" if _unopenable(db, prev) else None
    except mcs_tenant.TenantError:
        return "restore_tenant_unverified"
    except (UpdateError, sqlite3.Error, OSError, ValueError):
        return "homecare_copy_unreadable"


def supports_audio_retention(migrations: dict) -> bool:
    """A rollback to code before the consent and sound tables would abandon the files."""
    core = {name for _, name, _ in migrations.get("core", ())}
    return {"0064_audio_consent.sql", "0065_visit_audio.sql"} <= core


def audio_rollback_error(prev: str) -> str | None:
    """Losing later entries and deleting private audio are separate decisions. Never delete it here."""
    blocked = homecare_audio_retention.legacy_rollback_blocker(DATA)
    if not blocked:
        return None
    try:
        if supports_audio_retention(target_migrations(prev)):
            return None
    except (UpdateError, ValueError, OSError):
        blocked = "rollback_audio_unverified"
    if blocked == "rollback_audio_retained":
        return f"{blocked}: 訪問の録音が残っています。前の版では期限を過ぎても音声を削除できません。管理者が利用者の了承を得て対処してください"
    return f"{blocked}: 訪問の録音の保管状況か、前の版での削除機能を確認できません。管理者に確認してください"


def plan_restore(entry: dict) -> dict:
    """Whether returning to ``entry``'s previous version also needs its home-care copy, why that is
    impossible (``error``), and how much was entered since (``lost``, no names or contents)."""
    error = audio_rollback_error(entry["prev_sha"]) or _rollback_homecare_error(entry)
    if error is None:
        return {"needed": False, "error": None, "lost": None}
    if error.startswith(_BLOCKED):
        unusable = copy_error(entry.get("homecare_backup"), entry["prev_sha"])
        if unusable is None:
            try:
                if local_backup.missing_homecare_files(str(_ledger())):
                    return {"needed": True, "error": f"homecare_backup_files_failed: {error}", "lost": None}
                return {"needed": True, "error": None,
                        "lost": local_backup.homecare_entries_since(entry["homecare_backup"]["path"], str(_ledger()))}
            except (sqlite3.Error, OSError):
                unusable = "homecare_entries_uncounted"
        error = f"{unusable}: {error}"
    return {"needed": True, "error": error, "lost": None}


def count_loss(entry: dict) -> int:
    """How many operations returning ``entry``'s copy gives up as the ledger is now. The caller holds a
    person's agreement and has stopped the care board, so ``restore`` finds no more than this."""
    plan = plan_restore(entry)
    if plan["error"]:
        raise UpdateError(plan["error"])
    return plan["lost"]["events"] if plan["needed"] else 0


def restore(entry: dict, replace) -> str:
    """Put the copy from before the update back when the previous version needs it; the sentence to tell people.

    Runs just before the program returns, so older code never meets a newer ledger: whenever a
    later step is interrupted with the older program checked out, its ledger is already in place.
    The ledger being replaced is kept under its own name, which no rotation removes. A person
    agrees to give up everything entered until the rollback starts; ``homecare_loss`` in the entry is that
    number, counted right after the care board stopped. Without a person it is 0 and nothing is given up."""
    plan = plan_restore(entry)
    if not plan["needed"]:
        return ""
    if plan["error"]:
        raise UpdateError(plan["error"])
    if plan["lost"]["events"] > entry.get("homecare_loss", 0):
        raise UpdateError(f"homecare_loss_not_accepted: 更新後の操作{plan['lost']['events']}件が残っています")
    copy, path = entry["homecare_backup"], str(_ledger())
    try:
        aside = local_backup.set_aside_homecare(path)
        record = {"path": aside, "sha256": _file_sha256(aside),
                  "restored_last": local_backup.last_homecare_entry(copy["path"], finished=True)}
        _journal_set_aside(record)
        needs_hold = False

        def prepare(staged):
            # Revocations and the recording hold can add their own audit entries. Both recovery
            # paths need the exact last one *before* this file can become the live ledger.
            nonlocal needs_hold
            needs_hold = _carry_access_ends(staged, aside)
            last = local_backup.last_homecare_entry(staged, finished=True)
            if last != record["restored_last"]:
                record["restored_last"] = last
                _journal_set_aside(record)

        def before_replace():
            # The audio folder is shared with the live ledger. Never touch it during staging.
            if needs_hold:
                with closing(_static(path)) as db:
                    db.row_factory = sqlite3.Row
                    if not homecare_audio.hold_mark(db):
                        raise OSError("homecare_audio_hold_failed")

        replace(copy["path"], copy["sha256"], before_replace, database=path, prepare_homecare=prepare)
        missing = local_backup.restore_homecare_files(copy["path"])
    except mcs_tenant.TenantError:
        raise UpdateError("restore_tenant_unverified") from None
    except local_backup.MaintenanceError as error:
        raise UpdateError(f"homecare_{error}") from error
    except (sqlite3.Error, OSError, RuntimeError) as error:
        raise UpdateError(f"homecare_restore_failed: {error}") from error
    return (f"在宅の記録は更新前の状態に戻りました（更新後の操作{plan['lost']['events']}件は含まれません）。"
            f"戻す直前の台帳: data/backups/{os.path.basename(aside)}"
            + (f"。見つからない添付ファイル: {missing}件" if missing else ""))


def _carry_access_ends(path, aside) -> bool:
    """Sign-ins, passkeys and devices ended since the update stay ended in the staged copy, and so do
    recording consents taken back and visits refused; recording is turned off until a person turns it on again."""
    with closing(homecare_store.connect(path, (), migrate=False)) as db, closing(_static(aside)) as newer:
        # Never merge credentials or revoked consents across installations,
        # even into a temporary copy that has yet to be accepted.
        for candidate in (db, newer):
            mcs_tenant.verify_database(Path(DATA).parent, candidate, "homecare")
        # Only the staging file is journaled by the updater. A crash must not leave a private
        # SQLite journal beside it. The verified backup and live database are still untouched.
        if db.execute("PRAGMA journal_mode=MEMORY").fetchone()[0] != "memory":
            raise RuntimeError("homecare_staging_journal")
        with homecare_store.transaction(db):
            homecare_sessions.carry_access_ends(db, newer)
            return homecare_audio_retention.after_rollback(db, newer, staged=True)


def _versions_clear(applying: dict) -> bool:
    """Two distinct versions and a known direction identify the older ledger. A rollback tag requires a matching flag."""
    previous, target = applying.get("prev_sha"), applying.get("sha")
    return (isinstance(previous, str) and isinstance(target, str)
            and all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha) for sha in (previous, target))
            and len(previous) == len(target) and previous != target and journal_store.direction_clear(applying))


def _older_program(applying) -> str | None:
    """The version the older ledger belongs to in this journal: a rollback moves to it, an update leaves it."""
    if not _versions_clear(applying):
        return None
    return applying.get("sha" if applying.get("rollback") else "prev_sha")


def newer_program_runs(applying) -> bool:
    """Whether the version with the newer ledger in this journal is checked out: a rollback leaves it, an
    update moves to it. False when the checkout or the direction is uncertain."""
    if not journal_store.direction_clear(applying):
        return False
    try:
        return _head_sha() == applying.get("prev_sha" if applying.get("rollback") else "sha")
    except UpdateError:
        return False


def _is_ledger(path) -> bool:
    try:
        return os.path.samefile(path, _ledger())
    except OSError:
        return os.path.realpath(path) == os.path.realpath(_ledger())


def _return_journal() -> tuple[bool, dict]:
    """Read the error flag and the operation in progress from the same journal snapshot."""
    state = journal_store.load_state(STATE_PATH)
    return bool(state.get("_corrupt")), state.get("applying") or {}


def journal_unreadable() -> bool:
    """Whether the journal is marked corrupt, including when the read itself failed."""
    return _return_journal()[0]


def return_unfinished(ledger=None) -> bool:
    """Hold a start that could migrate the older ledger before recovery can put the records back.

    A corrupt journal can still name a set-aside on either read, but cannot prove its direction
    or version. Without a recorded set-aside, hold on corruption only if a kept copy remains or
    its absence cannot be confirmed. For a clean return, only the matching older program may
    open the ledger. A separate restored copy is never held."""
    if ledger is not None and not _is_ledger(ledger):
        return False
    saw_aside = False
    unreadable, applying = _return_journal()
    # The set-aside reference itself may have been lost along with the direction.
    if applying and not journal_store.direction_clear(applying):
        return True
    if not unreadable:
        # A second rollback may have started. Use its version, but wait if the marker vanished.
        saw_aside = bool(applying.get("homecare_set_aside"))
        del applying
        unreadable, applying = _return_journal()
        if applying and not journal_store.direction_clear(applying):
            return True
    has_aside = bool(applying.get("homecare_set_aside"))
    if unreadable:
        del applying
        return saw_aside or has_aside or local_backup.homecare_set_aside_kept()
    if not has_aside:
        return saw_aside
    try:
        head = _head_sha()
        older = _older_program(applying)
        return older is None or head != older
    except UpdateError:
        return True


def _set_aside_state() -> dict:
    """After staging starts, an unreadable journal is never evidence that nothing needs returning."""
    state = journal_store.load_state(STATE_PATH)
    if state.get("_corrupt") or not isinstance(state.get("applying"), dict):
        raise UpdateError("rollback_journal_unverifiable")
    return state


def _journal_set_aside(record) -> None:
    state = _set_aside_state()
    if record is None:
        state["applying"].pop("homecare_set_aside", None)
    else:
        state["applying"]["homecare_set_aside"] = record
    journal_store.save_state(STATE_PATH, state)


def keep_set_aside(state) -> None:
    """Carry the journaled place of the records into ``state``, an older view about to be saved over it."""
    fresh = journal_store.load_state(STATE_PATH)
    if fresh.get("_corrupt") or not isinstance(fresh.get("applying"), dict) or not isinstance(state.get("applying"), dict):
        return
    state["applying"].pop("homecare_set_aside", None)
    if fresh["applying"].get("homecare_set_aside"):
        state["applying"]["homecare_set_aside"] = fresh["applying"]["homecare_set_aside"]


def put_back(replace) -> str:
    """Undo ``restore`` when the rollback stopped while the newer program is still checked out.

    Only a copy nobody has entered anything into is replaced; opening it (a migration) is no entry. A ledger
    whose newest operation is the copy's gets the kept one even when that has no newer operation either: devices
    and developer sessions leave none. A ledger somebody has used since stays, and the returned sentence says
    where the other one is kept, also when no operation tells the two apart."""
    record = _set_aside_state()["applying"].get("homecare_set_aside")
    if not record:
        return ""
    if not isinstance(record, dict) or not all(isinstance(record.get(key), str) for key in ("path", "sha256")) \
            or "restored_last" not in record:
        raise UpdateError("homecare_set_aside_invalid")
    path, kept = str(_ledger()), ""
    try:
        with closing(_static(record["path"])) as aside, closing(homecare_store.connect_readonly(path)) as current:
            for candidate in (aside, current):
                mcs_tenant.verify_database(Path(DATA).parent, candidate, "homecare")
        alike = local_backup.last_homecare_entry(record["path"], finished=True) == record["restored_last"]
        if local_backup.last_homecare_entry(path) == record["restored_last"]:
            replace(record["path"], record["sha256"], lambda: None, database=path)
        elif alike or not local_backup.holds_homecare_entries(path, record["path"]):
            kept = f"中断した巻戻しの直前の在宅の記録は data/backups/{os.path.basename(record['path'])} に残っています"
    except mcs_tenant.TenantError:
        raise UpdateError("restore_tenant_unverified") from None
    except (sqlite3.Error, OSError, ValueError) as error:
        where = "に残っています" if os.path.isfile(record["path"]) else "にありません（消えたか移動されています）"
        detail = "台帳の内容を確認できません" if isinstance(error, ValueError) else str(error)
        raise UpdateError(f"homecare_put_back_failed: 戻す直前の台帳は data/backups/"
                          f"{os.path.basename(record['path'])} {where}: {detail}") from error
    _journal_set_aside(None)
    return kept
