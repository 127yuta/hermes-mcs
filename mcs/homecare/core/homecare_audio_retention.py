"""訪問の録音を消す（#1421）: 同意の取消し・訪問での断り・保存期限。消した事実（日時と理由の符号）は行に残す。

消すのは2段で行う。まず書込みの取引の中で行を ``deleted`` にし、その時点でどの読取り・受け口からも見えなくする。
ファイルはその取引を閉じた後に消し、消せたら ``purged_at`` を入れる。消せなかったファイルは定期の処理
（ケアボードの service の pass と、run_check の保全処理）が次に消す。期限は録音から30日、記録を確定したら確定から30日。
文字にした会話（後の単位）はここでは扱わず、取消しでも消さない（所有者 2026-12-24）。
"""
from __future__ import annotations

import os
import re
import sqlite3
import time

import homecare_audio as audio
from homecare_store import audit, system_audit, transaction

SYSTEM = "core.audio_retention"
_KEY = re.compile(r"[0-9a-f]{32}")


def discard_tx(db, *, reason, patient_id=None, visit_id=None, actor=None, registry=None, now=None):
    """Mark the patient's or the visit's segments deleted inside the caller's transaction; the ids to purge.

    A person's action (``actor``) is audited as theirs; the keeping period is audited as the retention job."""
    if not db.in_transaction:
        raise RuntimeError("audio deletion outside transaction")
    now = time.time() if now is None else now
    if reason == "expired":
        where, args = "delete_after<=?", (now,)
    elif visit_id is not None:
        where, args = "visit_id=?", (visit_id,)
    else:
        where, args = "patient_id=?", (patient_id,)
    rows = db.execute(f"SELECT audio_id,visit_id FROM visit_audio WHERE state<>'deleted' AND {where}", args).fetchall()
    for row in rows:
        db.execute("UPDATE visit_audio SET state='deleted',deleted_at=?,deleted_reason=?,version=version+1,updated_at=? "
                   "WHERE audio_id=?", (now, reason, now, row["audio_id"]))
        after = {"visit_id": row["visit_id"], "reason": reason}
        if actor is None:
            system_audit(db, registry or _core_registry(), SYSTEM, "audio.delete", row["audio_id"], None, after)
        else:
            audit(db, actor, "audio.delete", row["audio_id"], None, after)
    return [row["audio_id"] for row in rows]


def mark_confirmed_tx(db, visit_id, confirmed_at):
    """The visit's record was confirmed: its sound is kept for the period from now on. A segment already past its
    period is not revived, and a later correction does not extend it again."""
    if not db.in_transaction:
        raise RuntimeError("audio retention outside transaction")
    return db.execute(
        "UPDATE visit_audio SET record_confirmed_at=?,delete_after=?,version=version+1,updated_at=? "
        "WHERE visit_id=? AND state<>'deleted' AND record_confirmed_at IS NULL AND delete_after>?",
        (confirmed_at, confirmed_at + audio.KEEP_DAYS * 86400, confirmed_at, visit_id, confirmed_at)).rowcount


def _core_registry():
    import homecare_modules  # the declarations of the core only; no module's screens or routes are loaded
    return homecare_modules.Registry([])


def _unlink(dir_fd, key):
    """Remove one file; a missing one counts as removed. Links are not followed: a planted one removes itself."""
    if not _KEY.fullmatch(key):
        return False
    try:
        os.unlink(key, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    return True


def purge(db, *, registry=None, now=None):
    """Expire what passed its period, close recordings left silent, remove the files of deleted segments, and
    sweep files no row names. Counts only; runs under the write lock so no piece or start is half-done meanwhile."""
    now = time.time() if now is None else now
    counts = {"expired": 0, "removed": 0, "failed": 0, "orphans": 0}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='visit_audio'").fetchone() is None:
        return counts
    with transaction(db):
        counts["expired"] = len(discard_tx(db, reason="expired", registry=registry, now=now))
        db.execute("UPDATE visit_audio SET state='interrupted',has_gap=1,version=version+1,updated_at=? "
                   "WHERE state='recording' AND updated_at<?", (now, now - audio.IDLE_SECONDS))
        pending = db.execute("SELECT audio_id,storage_key FROM visit_audio "
                             "WHERE deleted_at IS NOT NULL AND purged_at IS NULL").fetchall()
        try:
            dir_fd = audio.open_root(db)
        except FileNotFoundError:
            # No directory: nothing was ever stored, so every pending deletion is already complete.
            db.executemany("UPDATE visit_audio SET purged_at=? WHERE audio_id=?",
                           [(now, row["audio_id"]) for row in pending])
            counts["removed"] = len(pending)
            return counts
        try:
            for row in pending:
                try:
                    _unlink(dir_fd, row["storage_key"])
                except OSError:
                    counts["failed"] += 1
                    continue
                db.execute("UPDATE visit_audio SET purged_at=? WHERE audio_id=?", (now, row["audio_id"]))
                counts["removed"] += 1
            known = {row[0] for row in db.execute("SELECT storage_key FROM visit_audio WHERE purged_at IS NULL")}
            for name in os.listdir(dir_fd):
                # A start whose transaction rolled back leaves a file no row names; the lock keeps live starts out.
                if name not in known and _KEY.fullmatch(name):
                    try:
                        _unlink(dir_fd, name)
                        counts["orphans"] += 1
                    except OSError:
                        counts["failed"] += 1
        finally:
            os.close(dir_fd)
    return counts


def purge_ids(db, ids, *, now=None):
    """Remove the files of segments just marked deleted, right after the caller's transaction closed.
    A failure is left for the periodic purge, which retries until the file is gone."""
    if not ids:
        return 0
    try:
        return purge(db, now=now)["removed"]
    except (OSError, sqlite3.Error):
        return 0
