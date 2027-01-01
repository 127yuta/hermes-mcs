"""訪問の録音を消す（#1421）: 同意の取消し・訪問での断り・保存期限。消した事実（日時と理由の符号）は行に残す。

消すのは2段で行う。まず書込みの取引の中で行を ``deleted`` にし、その時点でどの読取り・受け口からも見えなくする
（監査 ``audio.delete``）。ファイルはその取引を閉じた後に消し、消し終えたら ``purged_at`` を入れて監査
``audio.purged`` を1回だけ残す。消せなかったファイルは「削除待ち」のまま、定期の処理（まちそいの service の pass と、
run_check の保全処理）が次に消す。期限は録音から30日、記録を確定したら確定から30日。
文字にした会話はここでは扱わず、取消しでも消さない（所有者 2026-12-24）。
定期の処理は、台帳が前の状態に戻されたこと（homecare_audio.restored）を見つけると録音の設定を無効に戻す。
"""
from __future__ import annotations

from contextlib import nullcontext
import os
import re
import sqlite3
import time

import homecare_audio as audio
import homecare_audio_diarization_store as diarization
import homecare_transcript_curation as curation
from homecare_store import audit, system_audit, transaction

SYSTEM = "core.audio_retention"
_KEY = re.compile(r"[0-9a-f]{32}")


def legacy_rollback_blocker(data_dir):
    """Why an older program without audio retention cannot take over. Check orphaned segments too.

    No ledger, file contents or permission changes: even the developer page can ask while work continues.
    """
    try:
        directory = os.open(os.path.join(data_dir, "homecare_audio"), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        return "rollback_audio_unverified"
    try:
        with os.scandir(directory) as entries:
            if any(_KEY.fullmatch(entry.name) for entry in entries):
                return "rollback_audio_retained"
    except OSError:
        return "rollback_audio_unverified"
    finally:
        os.close(directory)
    return None


def _has_meeting_column(db):
    return any(col["name"] == "meeting_id" for col in db.execute("PRAGMA table_info(visit_audio)"))


def _row_context(row):
    if row["visit_id"] is not None:
        return {"visit_id": row["visit_id"]}
    if "meeting_id" in row.keys() and row["meeting_id"] is not None:
        return {"meeting_id": row["meeting_id"]}
    return {"visit_id": None}


def discard_tx(
    db, *, reason, patient_id=None, visit_id=None, meeting_id=None, actor=None, registry=None, now=None,
    allow_inactive_actor=False,
):
    """Mark the patient's, visit's, or meeting's segments deleted inside the caller's transaction; the ids to purge.

    A person's action (``actor``) is audited as theirs; the keeping period is audited as the retention job."""
    if not db.in_transaction:
        raise RuntimeError("audio deletion outside transaction")
    now = time.time() if now is None else now
    has_meeting = _has_meeting_column(db)
    if reason == "expired":
        where, args = "delete_after<=?", (now,)
    elif visit_id is not None:
        where, args = "visit_id=?", (visit_id,)
    elif meeting_id is not None:
        if not has_meeting:
            return []
        where, args = "meeting_id=?", (meeting_id,)
    else:
        where, args = "patient_id=?", (patient_id,)
    cols = "audio_id,visit_id,meeting_id" if has_meeting else "audio_id,visit_id"
    rows = db.execute(f"SELECT {cols} FROM visit_audio WHERE state<>'deleted' AND {where}", args).fetchall()
    for row in rows:
        db.execute("UPDATE visit_audio SET state='deleted',deleted_at=?,deleted_reason=?,version=version+1,updated_at=? "
                   "WHERE audio_id=?", (now, reason, now, row["audio_id"]))
        after = {**_row_context(row), "reason": reason}
        if actor is None:
            system_audit(db, registry or _core_registry(), SYSTEM, "audio.delete", row["audio_id"], None, after)
        else:
            audit(db, actor, "audio.delete", row["audio_id"], None, after)
    if meeting_id is not None and visit_id is None and patient_id is None:
        for row in rows:
            diarization.discard_diarization_tx(
                db, reason=reason, audio_id=row["audio_id"],
                actor=actor, registry=registry, now=now,
                allow_inactive_actor=allow_inactive_actor,
            )
            curation.purge_expired_roles_tx(
                db, reason=reason, audio_id=row["audio_id"],
                actor=actor, registry=registry, now=now,
                allow_inactive_actor=allow_inactive_actor,
            )
    else:
        diarization.discard_diarization_tx(
            db, reason=reason, patient_id=patient_id, visit_id=visit_id,
            actor=actor, registry=registry, now=now,
            allow_inactive_actor=allow_inactive_actor,
        )
        curation.purge_expired_roles_tx(
            db, reason=reason, patient_id=patient_id, visit_id=visit_id,
            actor=actor, registry=registry, now=now,
            allow_inactive_actor=allow_inactive_actor,
        )
    return [row["audio_id"] for row in rows]


def mark_confirmed_tx(db, visit_id, confirmed_at):
    """The visit's record was confirmed: its sound is kept for the period from now on. A segment already past its
    period is not revived, and a later correction does not extend it again."""
    if not db.in_transaction:
        raise RuntimeError("audio retention outside transaction")
    return db.execute(
        "UPDATE visit_audio SET record_confirmed_at=?,delete_after=? "
        "WHERE visit_id=? AND state<>'deleted' AND record_confirmed_at IS NULL AND delete_after>?",
        (confirmed_at, confirmed_at + audio.KEEP_DAYS * 86400, visit_id, confirmed_at)).rowcount


def _core_registry():
    import homecare_modules  # the declarations of the core only; no module's screens or routes are loaded
    return homecare_modules.Registry([])


def _unlink(dir_fd, key):
    """Remove one file; a missing one counts as removed. Links are not followed: a planted one removes itself.
    A name that is not a sound file's (32 hexadecimal digits) is never removed and never counts as removed."""
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        return False
    try:
        os.unlink(key, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    return True


def _purged(db, registry, row, now):
    db.execute("UPDATE visit_audio SET purged_at=? WHERE audio_id=? AND purged_at IS NULL", (now, row["audio_id"]))
    system_audit(db, registry, SYSTEM, "audio.purged", row["audio_id"], None,
                 {**_row_context(row), "reason": row["deleted_reason"], "deleted_at": row["deleted_at"]})


def _trim(db, row):
    """Cut a tail no piece was counted for (a write cut short before its transaction rolled back), so the file
    holds exactly the samples the ledger confirmed. Only a file the intake itself would write to (its name, not a
    link, one name, this user's, 0600) is touched; anything else is left as it is."""
    try:
        fd, info = audio._open_private(db, row["storage_key"], os.O_WRONLY, "file_missing")
    except ValueError:
        return
    try:
        size = row["samples"] * audio.SAMPLE_BYTES
        if info.st_size > size:
            os.ftruncate(fd, size)
            os.fsync(fd)
    finally:
        os.close(fd)


def purge(db, *, registry=None, now=None):
    """Expire what passed its period, close recordings left silent, remove the files of deleted segments, trim
    tails no piece was counted for, and sweep files no row names. Turns recording off when the ledger was put back.
    Counts only; runs under the write lock so no piece or start is half-done meanwhile."""
    now = time.time() if now is None else now
    registry = registry or _core_registry()
    counts = {"expired": 0, "removed": 0, "failed": 0, "orphans": 0, "restored": False}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='visit_audio'").fetchone() is None:
        return counts
    # 通信が途切れた録音のある回だけ、文字起こしのモデルを台帳の書込み前に照合する。
    # 照合中に更新された録音は close_idle が同じ基準時刻で再確認する。
    idle = db.execute("SELECT 1 FROM visit_audio WHERE state='recording' AND updated_at<? LIMIT 1",
                      (now - audio.IDLE_SECONDS,)).fetchone() is not None
    preparation = nullcontext()
    if idle:
        import homecare_audio_pipeline
        preparation = homecare_audio_pipeline.prepare_intake(db)
    with preparation, transaction(db):
        # A person turned recording on after a hold: the count is written back first (tried again here when the
        # settings' own try failed); otherwise a ledger that went back is held.
        audio.release(db)
        counts["restored"] = audio.check_tx(db, registry)
        if counts["restored"]:
            diarization.reevaluate_after_restore_tx(db, registry=registry, now=now)
        counts["expired"] = len(discard_tx(db, reason="expired", registry=registry, now=now))
        diarization.discard_diarization_tx(db, reason="expired", registry=registry, now=now)
        diarization.purge_diarization_spans_tx(db, registry=registry, now=now)
        curation.purge_expired_roles_tx(db, reason="expired", registry=registry, now=now)
        if idle:
            audio.close_idle(db, None, now)
        pending_cols = ("audio_id,visit_id,meeting_id,storage_key,deleted_at,deleted_reason"
                        if _has_meeting_column(db)
                        else "audio_id,visit_id,storage_key,deleted_at,deleted_reason")
        pending = db.execute(f"SELECT {pending_cols} FROM visit_audio "
                             "WHERE deleted_at IS NOT NULL AND purged_at IS NULL").fetchall()
        try:
            dir_fd = audio.open_root(db)
        except FileNotFoundError:
            # No directory: nothing was ever stored, so every pending deletion is already complete.
            for row in pending:
                _purged(db, registry, row, now)
            counts["removed"] = len(pending)
            dir_fd = None
        if dir_fd is not None:
            try:
                _sweep(db, registry, dir_fd, pending, counts, now)
            finally:
                os.close(dir_fd)
    audio.save_mark(db)  # after the commit: the folder learns this ledger only once recording is off when it must be
    return counts


def _sweep(db, registry, dir_fd, pending, counts, now):
    for row in pending:
        try:
            removed = _unlink(dir_fd, row["storage_key"])
        except OSError:
            removed = False
        if not removed:
            counts["failed"] += 1  # still waiting to be deleted; never reported as gone
            continue
        _purged(db, registry, row, now)
        counts["removed"] += 1
    for row in db.execute("SELECT storage_key,samples FROM visit_audio WHERE state IN ('sealed','interrupted')"):
        try:
            _trim(db, row)
        except OSError:
            counts["failed"] += 1
    known = {row[0] for row in db.execute("SELECT storage_key FROM visit_audio WHERE purged_at IS NULL")}
    for name in os.listdir(dir_fd):
        # A start whose transaction rolled back leaves a file no row names; the lock keeps live starts out.
        if name not in known and _KEY.fullmatch(name):
            try:
                _unlink(dir_fd, name)
                counts["orphans"] += 1
            except OSError:
                counts["failed"] += 1


def after_rollback(db, newer, *, staged=False):
    """An update's rollback put an older copy of the ledger back (``db``); ``newer`` is the ledger it replaced.
    Consents taken back and visits refused since are carried, their sound deleted, and recording turned off until a
    person has looked at the consents. Return whether the ledger supports recording. For a staged copy, the
    updater must hold the audio folder immediately before the swap, once all checks on the copy have passed."""
    import homecare_audio_consent as consent  # the consent rules import this module's neighbours; kept apart here

    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    newer_tables = {row[0] for row in newer.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    with transaction(db):
        # 会議は録音機能の導入前から存在する。旧版でも会議ごとの拒否を失わないか先に確認する。
        meeting_refused = consent.carry_meeting_refusals(db, newer)
        if not {"audio_consents", "visit_audio_refusals", "visit_audio"} <= tables & newer_tables:
            return False
        registry = _core_registry()
        patients, refused = consent.carry_withdrawals(db, newer)
        for patient_id, actor in patients:
            discard_tx(db, reason="revoked", patient_id=patient_id, actor=actor, allow_inactive_actor=True)
        for visit_id, actor in refused:
            discard_tx(db, reason="refused", visit_id=visit_id, actor=actor, allow_inactive_actor=True)
        for meeting_id, actor in meeting_refused:
            discard_tx(db, reason="refused", meeting_id=meeting_id, actor=actor, allow_inactive_actor=True)
        diar_patients = diarization.carry_withdrawals(db, newer)
        for patient_id, actor in diar_patients:
            diarization.discard_diarization_tx(
                db, reason="diarization_revoked", patient_id=patient_id, actor=actor, allow_inactive_actor=True,
            )
            curation.purge_expired_roles_tx(
                db, reason="diarization_revoked", patient_id=patient_id, actor=actor, allow_inactive_actor=True,
            )
        diarization.disable_tx(
            db, registry,
            reason="更新を戻して台帳が前の状態になったため。話者分離の同意の記録を確かめてから有効にしてください",
        )
        diarization.reevaluate_after_restore_tx(db, registry=registry, restored_state=True)
        stop = audio.disable_tx if staged else audio.hold
        stop(db, registry, reason="更新を戻して台帳が前の状態になったため。同意の記録を確かめてから有効にしてください")
    return True


def purge_ids(db, ids, *, now=None):
    """Remove the files of segments just marked deleted, right after the caller's transaction closed; how many of
    ``ids`` still wait to be deleted. A failure is left for the periodic purge, which retries until the file is gone."""
    if not ids:
        return 0
    try:
        purge(db, now=now)
    except (OSError, sqlite3.Error):
        pass
    marks = ",".join("?" * len(ids))
    return db.execute(f"SELECT count(*) FROM visit_audio WHERE audio_id IN ({marks}) AND purged_at IS NULL",
                      tuple(ids)).fetchone()[0]
